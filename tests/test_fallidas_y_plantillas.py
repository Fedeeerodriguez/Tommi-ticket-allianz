"""Avisos del motor viejo con las plantillas aprobadas, y envíos fallidos visibles y reintentables desde el panel."""
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import api, config
from app.acciones import despacho
from app.acciones.motor import escanear_vencimientos
from app.db.repo import RepositorioSQLite


class Wati:
    modo = "wati"

    def __init__(self, *respuestas):
        self.respuestas, self.enviados = list(respuestas), []

    def enviar_plantilla(self, numero, plantilla, params=None):
        self.enviados.append((numero, plantilla, params))
        return self.respuestas.pop(0) if self.respuestas else {"ok": True}


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for k, v in (("DRY_RUN", True), ("API_TOKEN", ""), ("CECI_WHATSAPP", "5599")):
        monkeypatch.setattr(config, k, v)
    r = RepositorioSQLite(str(tmp_path / "t.sqlite"))
    monkeypatch.setattr(api, "_repo", r)
    return r


def con_wati(monkeypatch, *respuestas):
    w = Wati(*respuestas)
    monkeypatch.setattr("app.wati.wati_desde_config", lambda: w)
    return w


def ticket(repo, **k):
    return repo.crear_ticket({"nro_ticket": "123", "estado": "abierto", "cliente_nombre": "ANA PÉREZ",
                              "asunto_hilo": "Cambio de domicilio", **k})


def test_al_cliente_va_la_plantilla_aprobada_sin_repetir_el_saludo(repo, monkeypatch):
    w = con_wati(monkeypatch)
    repo.crear_accion(ticket(repo), "avisar_cliente", "wati",
                      {"rol": "cliente", "numero": "5511", "mensaje": "Hola Ana! Buenas noticias: quedó\nresuelto."})
    despacho.despachar_pendientes(repo)
    assert w.enviados == [("5511", config.WATI_PLANTILLA_AVISO_CLIENTE,
                           {"nombre": "Ana", "mensaje": "Buenas noticias: quedó · resuelto."})]


@pytest.mark.parametrize("rol,numero", [("asesor", "5522"), ("ceci", "5599")])
def test_al_equipo_va_con_los_datos_del_ticket_y_el_mensaje_entero(repo, monkeypatch, rol, numero):
    w = con_wati(monkeypatch)
    repo.crear_accion(ticket(repo), "x", "wati",
                      {"rol": rol, "numero": "5522", "mensaje": "Ticket 123 VENCIÓ: responder en el hilo."})
    despacho.despachar_pendientes(repo)
    assert w.enviados == [(numero, config.WATI_PLANTILLA_AVISO_EQUIPO, {
        "ticket": "123", "cliente": "Ana Pérez", "tramite": "Cambio de domicilio",
        "mensaje": "Ticket 123 VENCIÓ: responder en el hilo."})]


def test_la_fallida_se_ve_aunque_el_ticket_este_resuelto_y_se_reintenta_a_mano(repo, monkeypatch):
    w = con_wati(monkeypatch, {"ok": False, "error": "Invalid WhatsApp number"})
    aid = repo.crear_accion(ticket(repo, estado="resuelto"), "avisar_cliente", "wati",
                            {"rol": "cliente", "numero": "5511", "mensaje": "resuelto"})
    despacho.despachar_pendientes(repo)
    despacho.despachar_pendientes(repo)
    assert len(w.enviados) == 1   # no se reintenta sola
    c = TestClient(api.app)
    item, = c.get("/api/tickets-allianz", params={"filtro": "para_ceci"}).json()["items"]
    assert "envio_fallido" in item["para_ceci"]
    assert [(a["estado"], a["error"]) for a in item["acciones"]] == [("fallida", "Invalid WhatsApp number")]
    url = f"/api/tickets-allianz/accion/{aid}/fallida"
    assert c.post(url, json={"decision": "otra"}).status_code == 400
    assert c.post(url, json={"decision": "reintentar", "usuario": "Ceci"}).json()["estado"] == "sugerida"
    assert c.post(url, json={"decision": "reintentar"}).status_code == 404   # doble clic: no se encola dos veces
    despacho.despachar_pendientes(repo)
    assert len(w.enviados) == 2 and repo.listar_acciones()[0]["estado"] == "enviada"
    assert "envio_fallido" not in api.motivos_para_ceci(repo, repo.obtener_ticket(item["id"]))


def test_descartar_una_fallida_no_la_manda(repo, monkeypatch):
    w = con_wati(monkeypatch)
    aid = repo.crear_accion(ticket(repo), "avisar_cliente", "wati", {"rol": "cliente", "numero": "1"}, estado="fallida")
    r = TestClient(api.app).post(f"/api/tickets-allianz/accion/{aid}/fallida", json={"decision": "descartar"})
    despacho.despachar_pendientes(repo)
    a, = repo.listar_acciones()
    assert r.status_code == 200 and a["estado"] == "rechazada" and w.enviados == []
    assert json.loads(a["resultado"])["rechazado_por"] == "panel:ceci"


@pytest.mark.parametrize("respuesta", [{"ok": True}, {"ok": False, "error": "x"}])
def test_el_aviso_de_vencimiento_no_se_repite_en_cada_ciclo(repo, monkeypatch, respuesta):
    w = con_wati(monkeypatch, respuesta)
    ticket(repo, telefono_asesor="5522", vence_en=(datetime.now(timezone.utc) + timedelta(hours=3)).isoformat())
    for _ in range(3):
        escanear_vencimientos(repo)
        despacho.despachar_pendientes(repo)
    assert len(w.enviados) == 1
