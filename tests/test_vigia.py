"""Vigía del intake (01/12): aviso por Telegram si la casilla deja de leerse."""
from datetime import datetime, timedelta, timezone

import pytest

from app import config, scheduler, vigia


class RepoValores:
    def __init__(self):
        self.v = {}

    def leer_valor(self, k):
        return self.v.get(k)

    def guardar_valor(self, k, val):
        self.v[k] = val


class Tg:
    def __init__(self):
        self.msgs = []

    def __call__(self, metodo, payload):
        self.msgs.append(payload)
        return {}


T0 = datetime(2026, 12, 1, 19, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def chats(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_ALERTAS_CHAT_ID", "42")
    monkeypatch.setattr(config, "INTAKE_ALERTA_MIN", 30)


def test_sin_novedad_no_avisa():
    repo, tg = RepoValores(), Tg()
    vigia.marcar_ok(repo, T0)
    r = vigia.revisar(repo, T0 - timedelta(hours=1), tg, ahora=T0 + timedelta(minutes=20))
    assert r == {"estado": "ok", "minutos": 20, "avisado": False} and tg.msgs == []


def test_avisa_una_sola_vez_y_despues_que_volvio():
    repo, tg = RepoValores(), Tg()
    vigia.marcar_ok(repo, T0)
    arr = T0 - timedelta(hours=1)
    assert vigia.revisar(repo, arr, tg, ahora=T0 + timedelta(minutes=31))["avisado"]
    assert tg.msgs[0]["chat_id"] == "42" and "no está leyendo" in tg.msgs[0]["text"]
    assert not vigia.revisar(repo, arr, tg, ahora=T0 + timedelta(minutes=90))["avisado"]   # no repite
    assert len(tg.msgs) == 1
    vigia.marcar_ok(repo, T0 + timedelta(minutes=95))
    r = vigia.revisar(repo, arr, tg, ahora=T0 + timedelta(minutes=96))
    assert r["estado"] == "recuperado" and tg.msgs[-1]["text"].startswith("✅")
    assert vigia.revisar(repo, arr, tg, ahora=T0 + timedelta(minutes=100))["estado"] == "ok"


def test_recien_desplegado_no_es_falsa_alarma():
    repo, tg = RepoValores(), Tg()
    vigia.marcar_ok(repo, T0)                      # última lectura del worker anterior, hace horas
    r = vigia.revisar(repo, T0 + timedelta(hours=3), tg, ahora=T0 + timedelta(hours=3, minutes=5))
    assert r["estado"] == "ok" and tg.msgs == []


def test_sin_chat_de_alertas_solo_loguea(monkeypatch, caplog):
    monkeypatch.setattr(config, "TELEGRAM_ALERTAS_CHAT_ID", "")
    repo = RepoValores()
    r = vigia.revisar(repo, T0, None, ahora=T0 + timedelta(minutes=45))
    assert r["estado"] == "caido" and "no está leyendo" in caplog.text


class LectorFalso:
    def __init__(self, estado):
        self.estado = estado

    def leer(self):
        return iter(())


@pytest.mark.parametrize("estado,marca", [("ok", True), ("sin_credenciales", False), ("pausa_gmail", False)])
def test_el_intake_solo_marca_si_pudo_mirar_la_casilla(monkeypatch, estado, marca):
    monkeypatch.setattr(scheduler, "despachar_pendientes", lambda repo, emisor: {"conteo": {}})
    repo = RepoValores()
    r = scheduler.job_intake(repo, grafo=None, emisor=None, lector=LectorFalso(estado), fuente="test")
    assert r["lectura"] == estado
    assert (vigia.CLAVE_OK in repo.v) is marca


def test_gmail_se_construye_con_timeout():
    pytest.importorskip("google_auth_httplib2")
    from app import google_auth
    http = google_auth._http_con_timeout(object())
    assert http.http.timeout == google_auth.GMAIL_TIMEOUT_S
