"""Todo correo a Allianz espera el visto bueno de Ceci (Fede, 02/12), también los del motor viejo."""
import json

import pytest

from app import config
from app.acciones import despacho
from app.db.repo import RepositorioSQLite
from app.rieles import telegram

from test_telegram import CECI, BotFalso, boton


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for k, v in (("DRY_RUN", True), ("ALLIANZ_DEST", "allianz@prueba.mx"), ("TELEGRAM_APROBACIONES", True),
                 ("TELEGRAM_BOT_TOKEN", "x"), ("TELEGRAM_CECI_CHAT_ID", CECI)):
        monkeypatch.setattr(config, k, v)
    return RepositorioSQLite(str(tmp_path / "t.sqlite"))


def ticket(repo, **campos):
    return repo.crear_ticket({"nro_ticket": "2576612", "estado": "abierto", "poliza": "PLU3-412364", **campos})


def encolar(repo, tk, tipo="enviar_a_allianz", **pay):
    return repo.crear_accion(tk, tipo, "email", {"rol": "allianz", "mensaje": "Levantar el ticket ante Allianz (nota).",
                                                 **pay})


def accion(repo, aid):
    return next(a for a in repo.listar_acciones() if a["id"] == aid)


@pytest.mark.parametrize("tipo", ["enviar_a_allianz", "gestionar_tramite", "escalar_allianz"])
@pytest.mark.parametrize("autorizado", [False, True])
def test_ningun_correo_a_allianz_sale_solo(repo, tipo, autorizado):
    tk = ticket(repo)
    if autorizado:
        repo.actualizar_ticket(tk, autorizado=True)
    encolar(repo, tk, tipo, cuerpo="Estimados, ¿nos confirman el avance?")
    assert despacho.despachar_pendientes(repo)["conteo"] == {"pendiente_ceci": 1}
    assert despacho.despachar_pendientes(repo)["conteo"] == {}   # no se reprocesa ni le escribe a Ceci por WATI


def test_ceci_ve_el_correo_que_va_a_salir_y_no_la_nota_interna(repo):
    bot = BotFalso()
    aid = encolar(repo, ticket(repo))
    despacho.despachar_pendientes(repo)
    assert telegram.enviar_acciones(repo, bot) == 1
    txt = bot.de("sendMessage")[0]["text"]
    assert "Levantar el ticket" not in txt and "Solicitamos por favor su apoyo" in txt
    assert "Para: allianz@prueba.mx" in txt and "Asunto: Seguimiento ticket 2576612" in txt
    mostrado = json.loads(accion(repo, aid)["resultado"])["borrador"]["cuerpo"]
    bot.updates = [boton(1, f"aa:{aid}")]
    telegram.procesar_updates(repo, bot)
    assert despacho.despachar_pendientes(repo)["conteo"] == {"simulada": 1}   # DRY_RUN: no sale de verdad
    assert mostrado in txt and "Solicitamos por favor su apoyo" in accion(repo, aid)["resultado"]


def test_no_enviar_lo_frena(repo):
    bot = BotFalso()
    aid = encolar(repo, ticket(repo), cuerpo="Texto.")
    despacho.despachar_pendientes(repo)
    telegram.enviar_acciones(repo, bot)
    bot.updates = [boton(1, f"an:{aid}")]
    telegram.procesar_updates(repo, bot)
    assert accion(repo, aid)["estado"] == "rechazada" and despacho.despachar_pendientes(repo)["conteo"] == {}


def test_el_panel_muestra_el_correo_real(repo):
    from app.api import _borrador
    aid = encolar(repo, ticket(repo))
    despacho.despachar_pendientes(repo)
    assert "Solicitamos por favor su apoyo" in _borrador(accion(repo, aid))


def test_lo_que_ceci_abre_desde_el_panel_no_se_le_vuelve_a_preguntar(repo):
    encolar(repo, ticket(repo), "abrir_tramite", cuerpo="Solicitud.")
    assert despacho.despachar_pendientes(repo)["conteo"] == {"simulada": 1}


def test_sin_telegram_el_pedido_va_por_wati_como_antes(repo, monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_APROBACIONES", False)
    tk = ticket(repo)
    encolar(repo, tk, cuerpo="Texto.")
    despacho.despachar_pendientes(repo)
    assert [a["tipo_accion"] for a in repo.listar_acciones(tk, "sugerida")] == ["visto_bueno_ceci"]


def test_si_allianz_resuelve_el_borrador_pendiente_se_descarta(repo):
    from app.acciones.motor import decidir_y_encolar
    from app.models import Clasificacion, Correo, TipoCorreo
    tk = ticket(repo)
    aid = encolar(repo, tk, cuerpo="Texto.")
    tramite = encolar(repo, tk, "gestionar_tramite", cuerpo="Otro trámite.")
    despacho.despachar_pendientes(repo)
    c = Correo("m1", "x@allianz.com.mx", "allianz.com.mx", [], [], "Ticket", "El trámite quedó concluido.")
    decidir_y_encolar(repo, tk, repo.obtener_ticket(tk), Clasificacion(TipoCorreo.A_RESPUESTA_TICKET, 1.0, "x"), {}, c)
    assert accion(repo, aid)["estado"] == "omitida" and accion(repo, tramite)["estado"] == "pendiente_ceci"
