"""Correos de Allianz que se descartaban: observador, cancelación de pólizas y respuestas en un hilo de cobranza."""
import pytest

from app import config
from app.acciones import avisos_allianz as AV, cobranza
from app.clasificador import clasificar_l1
from app.db.repo import RepositorioSQLite
from app.enriquecimiento import identificar as ident_mod
from app.grafo import construir_grafo
from app.models import Correo, TipoCorreo

from test_motor_etapas import notion

OBS = "Allianz México lo agregó como observador a la solicitud 2690001"
CANC = "Notificacion Proceso de CANCELACION. Agente 018000 : AGENTE PRUEBA / Fecha Proceso: 01/12/2026"
HTML = ("<HTML><B>Las pólizas enumeradas a continuación fueron anuladas por el proceso de Cancelación Automática</B>"
        "<TABLE><TR><TD>FECHA CANCELACIÓN</TD><TD>NO.PÓLIZA</TD><TD>CONTRATANTE</TD></TR>{}</TABLE></HTML>")
FILA = ("<TR><TD><FONT>01/12/2026</TD><TD><FONT>VIPP - {}-0 (ANU)</TD><TD><FONT>{}</TD>"
        "<TD><FONT>31/08/2026 al 31/08/2027</TD><TD>CUENTA DE CHEQUE</TD></TR>")
UNA = HTML.format(FILA.format("143000", "MARIA PRUEBA SOTO"))


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for k, v in (("MOTOR_ETAPAS", True), ("MOTOR_ETAPAS_ROLES", ["ceci", "asesor", "cliente"]), ("COBRANZA_AVISOS", True),
                 ("TELEGRAM_APROBACIONES", False), ("NOTION_TOKEN", ""), ("OPENAI_API_KEY", ""), ("DRY_RUN", True),
                 ("PANEL_URL", ""), ("COBRANZA_MODO", "resumen")):
        monkeypatch.setattr(config, k, v)
    fila = {"cliente_nombre": "MARIA PRUEBA SOTO", "poliza": "VIPP-143000", "telefono_cliente": "5533334444",
            "asesor_correo": "asesor1@babilonia.ai", "asesor_nombre": "Asesor Uno", "telefono_asesor": "5598765432"}
    monkeypatch.setattr(ident_mod, "_buscador_notion", lambda: notion(fila))
    return RepositorioSQLite(str(tmp_path / "t.sqlite"))


def mail(asunto, cuerpo="", mid="m1", remitente="aviso.electronico@allianz.com.mx"):
    return Correo(mid, remitente, remitente.split("@")[-1], ["integraciones@babilonia.ai"], [], asunto, cuerpo,
                  headers={"list-unsubscribe": "<x>"})


def correr(repo, *a, despachar=False, **k):
    return construir_grafo(repo).invoke({"correo": mail(*a, **k), "despachar": despachar})


# ------------------------------------------------------------------ observador
def test_observador_deja_un_ticket_con_el_numero_y_no_avisa(repo):
    out = correr(repo, OBS)
    t = repo.obtener_ticket(out["ticket_id"])
    assert (t["nro_ticket"], t["estado"], t["vence_en"]) == ("2690001", "esperando_allianz", None)
    assert repo.listar_acciones() == []


def test_el_correo_siguiente_entra_al_ticket_del_observador(repo):
    tid = correr(repo, OBS)["ticket_id"]
    out = correr(repo, "[Allianz México Ticket-2690001] Sistema escribió un mensaje", "Estimado cliente", mid="m2",
                 remitente="allianz.mexico@allianz.com.mx")
    assert out["ticket_id"] == tid
    assert "Ticket-2690001" in repo.obtener_ticket(tid)["asunto_hilo"]


def test_observador_de_un_ticket_que_ya_tenemos_solo_se_anota(repo):
    tid = repo.crear_ticket({"nro_ticket": "2690001", "estado": "resuelto", "asunto_hilo": "algo"})
    assert correr(repo, OBS)["ticket_id"] == tid
    assert repo.obtener_ticket(tid)["estado"] == "resuelto"
    assert len(repo.listar_tickets()) == 1


def test_el_tramite_del_panel_recupera_su_numero(repo, monkeypatch):
    from app.grafo import nodos
    prov = correr(repo, OBS)["ticket_id"]
    tramite = repo.crear_ticket({"estado": "esperando_allianz", "proceso": "tramite", "abierto_por": "panel",
                                 "asunto_hilo": "Mi trámite"})
    monkeypatch.setattr(nodos, "enlazar_tramite", lambda r, e: r.obtener_ticket(tramite))
    out = correr(repo, "[Allianz México Ticket-2690001] Sistema escribió un mensaje", "x", mid="m2",
                 remitente="allianz.mexico@allianz.com.mx")
    assert out["ticket_id"] == tramite
    assert repo.obtener_ticket(tramite)["nro_ticket"] == "2690001"
    assert (repo.obtener_ticket(prov)["nro_ticket"], repo.obtener_ticket(prov)["estado"]) == (None, "resuelto")


# ------------------------------------------------------------------ cancelación
def test_poliza_cancelada_avisa_a_ceci_y_al_asesor_nunca_al_cliente(repo):
    out = correr(repo, CANC, UNA, despachar=True)
    msgs = {a["rol"]: a for a in out["acciones"]}
    assert sorted(msgs) == ["asesor", "ceci"]
    assert msgs["asesor"]["numero"] == "5598765432"
    assert "VIPP-143000" in msgs["asesor"]["mensaje"] and "01/12/2026" in msgs["asesor"]["mensaje"]
    t = repo.obtener_ticket(out["ticket_id"])
    assert t["estado"] == "escalado_ceci" and t["delicado"] and t["poliza"] == "VIPP-143000"
    assert {a["estado"] for a in repo.listar_acciones()} <= {"simulada", "pendiente_wati"}


def test_varias_polizas_un_ticket_cada_una_y_sin_repetir(repo):
    cuerpo = HTML.format(FILA.format("143000", "MARIA PRUEBA SOTO") + FILA.format("999111", "OTRA PERSONA"))
    out = correr(repo, CANC, cuerpo)
    assert sorted(t["poliza"] for t in repo.listar_tickets()) == ["VIPP-143000", "VIPP-999111"]
    # La que no está en Notion va solo a Ceci, con el agente de Allianz.
    otra = [a for a in out["acciones"] if "999111" in a["mensaje"]]
    assert [a["rol"] for a in otra] == ["ceci"] and "Agente Prueba" in otra[0]["mensaje"]
    assert correr(repo, CANC, cuerpo, mid="m2")["acciones"] == []
    assert len(repo.listar_tickets()) == 2


def test_cancelacion_ilegible_igual_llega_a_ceci(repo):
    out = correr(repo, CANC, "otro formato")
    assert [a["rol"] for a in out["acciones"]] == ["ceci"]


def test_solo_de_allianz_y_no_las_respuestas():
    assert AV.detectar(mail(OBS, remitente="x@gmail.com")) is None
    assert AV.detectar(mail("RE: " + CANC, UNA)) is None
    assert AV.detectar(mail("Notificacion Proceso de COBRANZAS. Agente 1 : X / Fecha Proceso: 01/12/2026")) is None


def test_la_publicidad_sigue_siendo_publicidad():
    assert clasificar_l1(mail("Capacitación: conoce Elite")).tipo == TipoCorreo.H_PUBLICIDAD


# ------------------------------------------------------------------ respuesta en un hilo de cobranza
RE_COB = "RE: Fwd: Allianz México - Notificación de Cobranza (PLU3 / 438000)"


def test_respuesta_de_allianz_en_hilo_de_cobranza_es_un_ticket(repo):
    cob = repo.crear_ticket({"estado": "resuelto", "proceso": "cobranza", "poliza": "PLU3-438000"})
    assert cobranza.detectar(RE_COB, "") is None
    c = mail(RE_COB, "Hola, se solicita apoyo. De: Integraciones. Me ayudas con la cancelación de la solicitud",
             remitente="ejecutiva@allianz.com.mx")
    c.headers = {}
    out = construir_grafo(repo).invoke({"correo": c, "despachar": False})
    assert out["ticket_id"] not in (None, cob)
    t = repo.obtener_ticket(out["ticket_id"])
    assert (t["proceso"] or "") != "cobranza" and t["estado"] == "escalado_ceci"
    assert "cliente" not in {a["rol"] for a in out["acciones"]}


def test_el_aviso_automatico_de_cobranza_sigue_igual():
    assert cobranza.detectar(RE_COB.removeprefix("RE: Fwd: "), "")["poliza"] == "PLU3-438000"


def test_un_ticket_con_numero_no_recibe_los_reintentos_de_cobranza(repo):
    from datetime import datetime, timedelta, timezone
    repo.crear_ticket({"nro_ticket": "2600001", "estado": "esperando_allianz", "proceso": "cobranza", "poliza": "PLU3-1234"})
    assert repo.buscar_cobranza("PLU3-1234", datetime.now(timezone.utc) - timedelta(days=5)) is None
