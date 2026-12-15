"""Las notas para el equipo no le llegan al cliente ni al asesor: se ven en el panel, una por período sin novedades."""
import json

import pytest

from app import api, config
from app.acciones import despacho
from app.acciones.motor import decidir_y_encolar, escanear_inactividad
from app.db.repo import RepositorioSQLite
from app.models import Clasificacion, Correo, TipoCorreo


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for k, v in (("DRY_RUN", True), ("OPENAI_API_KEY", ""), ("API_TOKEN", "")):
        monkeypatch.setattr(config, k, v)
    r = RepositorioSQLite(str(tmp_path / "t.sqlite"))
    monkeypatch.setattr(api, "_repo", r)
    return r


def quieto(repo, dias, estado="esperando_cliente"):
    tk = repo.crear_ticket({"nro_ticket": "1", "estado": estado, "telefono_cliente": "5511", "telefono_asesor": "5522"})
    envejecer(repo, tk, dias)
    return tk


def envejecer(repo, tk, dias):
    repo.conn.execute("update tickets set ultima_actividad=datetime('now', ?) where id=?", (f"-{dias} days", tk))
    repo.conn.commit()


def en_panel(repo):
    from fastapi.testclient import TestClient
    item, = TestClient(api.app).get("/api/tickets-allianz").json()["items"]
    return [a["borrador"] for a in item["acciones"]]


@pytest.mark.parametrize("estado", ["esperando_cliente", "esperando_asesor", "abierto"])
def test_la_reactivacion_es_interna_y_una_sola_por_periodo(repo, estado):
    tk = quieto(repo, 5, estado)
    for _ in range(3):   # tres días seguidos
        escanear_inactividad(repo, dias=3)
        despacho.despachar_pendientes(repo)
    a, = repo.listar_acciones(tk)
    assert (a["canal"], a["estado"]) == ("interno", "omitida") and not json.loads(a["payload"]).get("numero")
    nota, = en_panel(repo)
    assert nota.startswith("Ticket 1: sin novedades hace 3+ días") and nota.endswith("Hay que reactivarlo.")


def test_con_una_novedad_la_nota_caduca_y_si_vuelve_a_callarse_hay_otra(repo):
    tk = quieto(repo, 9)
    escanear_inactividad(repo, dias=3)
    despacho.despachar_pendientes(repo)
    # La nota es de hace 6 días; después hubo una novedad, hace 4.
    repo.conn.execute("update acciones set created_at=datetime('now','-6 days')")
    envejecer(repo, tk, 4)
    assert en_panel(repo) == []
    assert len(escanear_inactividad(repo, dias=3)) == 1 and escanear_inactividad(repo, dias=3) == []


def test_cuando_allianz_pide_algo_el_recordatorio_no_va_al_cliente(repo):
    tk = quieto(repo, 0)
    c = Correo("m1", "x@allianz.com.mx", "allianz.com.mx", [], [], "Ticket", "Favor de enviar la identificación.")
    decidir_y_encolar(repo, tk, repo.obtener_ticket(tk), Clasificacion(TipoCorreo.C_ALLIANZ_PIDE, 1.0, "x"), {}, c)
    rec, = [a for a in repo.listar_acciones(tk) if a["tipo_accion"] == "recordatorio"]
    assert rec["canal"] == "interno" and rec["programada_para"]


@pytest.mark.parametrize("tipo", ["recordatorio", "reactivacion"])
def test_las_que_ya_estaban_en_cola_para_el_cliente_tampoco_salen(repo, tipo):
    repo.crear_accion(quieto(repo, 0), tipo, "wati", {"rol": "cliente", "numero": "5511", "mensaje": "nota"})
    assert despacho.despachar_pendientes(repo)["conteo"] == {"omitida": 1}


def test_las_repetidas_de_antes_se_ven_una_sola_vez(repo):
    tk = quieto(repo, 5)
    for _ in range(4):
        repo.crear_accion(tk, "reactivacion", "interno", {"mensaje": "nota"}, estado="omitida")
    assert en_panel(repo) == ["nota"] and escanear_inactividad(repo, dias=3) == []
