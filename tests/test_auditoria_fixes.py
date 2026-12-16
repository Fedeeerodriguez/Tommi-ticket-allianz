"""Tests de regresión para los fixes de la auditoría del 15/12/2026."""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import api, config, scheduler, vigia
from app.acciones import avisos_equipo, motor
from app.clasificador import clasificar_l1
from app.db.repo import RepositorioSQLite
from app.enriquecimiento import identificar as ident_mod
from app.envio import interruptor
from app.grafo import construir_grafo, nodos
from app.models import Clasificacion, Correo, TipoCorreo
from app.resumen_equipo import construir_digest, pendientes_ceci
from app.rieles import telegram
from app.tickets.engine import clave_cancelacion

from test_motor_etapa2 import C2_CORTO, aislado, correr, repo as repo_etapa2  # noqa: F401
from test_motor_etapas import C1, fila, notion
from test_telegram import CECI, BotFalso, boton


# 1. Variables críticas cableadas en docker-compose.yml
def test_compose_expone_variables_operativas():
    compose = (Path(__file__).resolve().parent.parent / "docker-compose.yml").read_text(encoding="utf-8")
    for var in ("EQUIPO_ADMIN_WHATSAPP:", "COBRANZA_PAGO_DIAS:", "BUZON:", "BABILONIA_ADDRESSES:"):
        assert var in compose


# 2. avisos_equipo y prórroga funcionan también con MOTOR_ETAPAS=True
def test_motor_etapas_rutea_capacitacion_y_prorroga(tmp_path, monkeypatch):
    for k, v in (
        ("MOTOR_ETAPAS", True), ("MOTOR_ETAPAS_PROCESOS", ["largo", "corto", "tramite"]),
        ("MOTOR_ETAPAS_ROLES", ["ceci", "asesor", "cliente"]), ("NOTION_TOKEN", ""),
        ("OPENAI_API_KEY", ""), ("DRY_RUN", True), ("PANEL_URL", ""),
        ("EQUIPO_ADMIN_WHATSAPP", json.dumps({"Yanelli": "5511", "Jimena": "5522"})),
    ):
        monkeypatch.setattr(config, k, v)
    monkeypatch.setattr(ident_mod, "_buscador_notion", lambda: notion(fila()))
    r = RepositorioSQLite(str(tmp_path / "t.sqlite"))
    g = construir_grafo(r)

    # Capacitación con [EXT] (podría haber caído en trámite) va al equipo y cierra sin etapas de cliente.
    cap = Correo("cap-1", "allianz.mexico@allianz.com.mx", "allianz.com.mx",
                 ["integraciones@babilonia.ai"], [], "[EXT] Capacitación OptiMaxx Patrimonial",
                 "Compartimos liga de capacitación.")
    out_cap = g.invoke({"correo": cap, "despachar": False})
    assert "decidir_equipo" in out_cap["ruta"]
    assert r.obtener_ticket(out_cap["ticket_id"])["estado"] == "resuelto"
    assert not any(a["rol"] in ("cliente", "asesor") for a in out_cap["acciones"])

    # Ticket en motor por etapa que menciona prórroga → además de los avisos de etapa, avisa a Yanelli.
    c_prorr = Correo("prorr-1", "allianz.mexico@allianz.com.mx", "allianz.com.mx",
                     ["integraciones@babilonia.ai"], [], C1[0], C1[1] + "\nSe autoriza prórroga de 5 días.")
    out_p = g.invoke({"correo": c_prorr, "despachar": False})
    assert "decidir_etapa" in out_p["ruta"]
    assert ("Yanelli", "5511") in [(a.get("para"), a.get("numero")) for a in out_p["acciones"]]


# 3. Concurrencia multi-hilo en RepositorioSQLite
def test_sqlite_soporta_concurrencia_de_hilos(tmp_path):
    r = RepositorioSQLite(str(tmp_path / "t.sqlite"))
    errores = []

    def worker(idx: int):
        try:
            for j in range(10):
                tk = r.crear_ticket({"nro_ticket": f"T-{idx}-{j}", "estado": "abierto"})
                r.agregar_evento(tk, None, "test", f"ev {idx}-{j}")
                r.listar_tickets(limite=50)
        except Exception as ex:  # noqa: BLE001
            errores.append(ex)

    hilos = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    assert errores == []
    assert len(r.listar_tickets(limite=100)) == 60


# 4. Telegram multi-chat: fallo parcial no spamea al chat 1 + leyenda modo simulación
def test_telegram_fallo_en_segundo_chat_no_spamea_al_primero(repo_etapa2, monkeypatch):
    JIME = "888"
    monkeypatch.setattr(config, "TELEGRAM_APROBACIONES", True)
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "x")
    monkeypatch.setattr(config, "TELEGRAM_CECI_CHAT_ID", f"{CECI},{JIME}")
    monkeypatch.setattr(config, "DRY_RUN", True)

    class BotParcial(BotFalso):
        def __call__(self, metodo, payload):
            if metodo == "sendMessage" and payload.get("chat_id") == JIME:
                raise RuntimeError("Forbidden: bot was blocked by the user")
            return super().__call__(metodo, payload)

    bot = BotParcial()
    tk = repo_etapa2.crear_ticket({"nro_ticket": "2567479", "estado": "abierto"})
    correr(repo_etapa2, tk, C2_CORTO, 1)

    assert telegram.enviar_pendientes(repo_etapa2, bot) == 1
    assert [m["chat_id"] for m in bot.de("sendMessage")] == [CECI]
    # Segundo ciclo: Ceci ya lo recibió → no se vuelve a mandar.
    assert telegram.enviar_pendientes(repo_etapa2, bot) == 0
    assert [m["chat_id"] for m in bot.de("sendMessage")] == [CECI]

    # Al autorizar en DRY_RUN, la leyenda aclara modo simulación (no "ya salió").
    ap = repo_etapa2.listar_aprobaciones(tk)[0]
    repo_etapa2.actualizar_aprobacion(ap["id"], datos={**ap["datos"], "monto": "$50,000 MXN"})
    bot.updates = [boton(1, f"ap:{ap['id']}:1")]
    telegram.procesar_updates(repo_etapa2, bot)
    leyenda = bot.de("sendMessage")[-1]["text"]
    assert leyenda.startswith("✅ Autorizada") and "modo simulación" in leyenda


def test_telegram_leyenda_real_cuando_envio_esta_prendido(repo_etapa2, monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_APROBACIONES", True)
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "x")
    monkeypatch.setattr(config, "TELEGRAM_CECI_CHAT_ID", CECI)
    monkeypatch.setattr(config, "DRY_RUN", False)
    interruptor.cambiar(repo_etapa2, "tickets", True, "test")
    bot = BotFalso()
    tk = repo_etapa2.crear_ticket({"nro_ticket": "2567480", "estado": "abierto"})
    correr(repo_etapa2, tk, C2_CORTO, 1)
    telegram.enviar_pendientes(repo_etapa2, bot)
    ap = repo_etapa2.listar_aprobaciones(tk)[0]
    repo_etapa2.actualizar_aprobacion(ap["id"], datos={**ap["datos"], "monto": "$50,000 MXN"})
    bot.updates = [boton(1, f"ap:{ap['id']}:1")]
    telegram.procesar_updates(repo_etapa2, bot)
    leyenda = bot.de("sendMessage")[-1]["text"]
    assert leyenda.startswith("✅ Autorizada") and "modo simulación" not in leyenda


# 5. Reintento seguro si el grafo falla después de n_persistir
def test_correo_que_falla_despues_de_persistir_se_reintenta(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MOTOR_ETAPAS", False)
    monkeypatch.setattr(config, "NOTION_TOKEN", "")
    monkeypatch.setattr(config, "OPENAI_API_KEY", "")
    monkeypatch.setattr(config, "DRY_RUN", True)
    r = RepositorioSQLite(str(tmp_path / "t.sqlite"))

    fallos = {"n": 0}
    orig_enriquecer = nodos.enriquecer

    def enriquecer_flaky(ent):
        if fallos["n"] == 0:
            fallos["n"] += 1
            raise RuntimeError("Notion timeout")
        return orig_enriquecer(ent)

    monkeypatch.setattr(nodos, "enriquecer", enriquecer_flaky)
    g = construir_grafo(r)
    c = Correo("mid-flaky", "allianz.mexico@allianz.com.mx", "allianz.com.mx",
               ["integraciones@babilonia.ai"], [], C1[0], C1[1], origen="gmail:flaky1")

    with pytest.raises(RuntimeError, match="Notion timeout"):
        g.invoke({"correo": c, "despachar": False})
    # Como no terminó, no cuenta como conocido ni como duplicado.
    assert r.origenes_conocidos(["gmail:flaky1"]) == set()

    # Reintento exitoso → crea ticket y marca procesado.
    out = g.invoke({"correo": c, "despachar": False})
    assert out.get("ticket_id") is not None and out.get("fin") is None
    assert r.origenes_conocidos(["gmail:flaky1"]) == {"gmail:flaky1"}

    # Tercera vez → sí es duplicado.
    assert g.invoke({"correo": c, "despachar": False})["fin"] == "duplicado"


# 6. Eliminación de N+1 en GET /api/tickets-allianz y pendientes_ceci
def test_panel_y_resumen_usan_consultas_en_lote_sin_n_mas_1(tmp_path, monkeypatch):
    r = RepositorioSQLite(str(tmp_path / "t.sqlite"))
    for i in range(5):
        tk = r.crear_ticket({"nro_ticket": f"N-{i}", "estado": "esperando_allianz",
                             "cliente_nombre": f"Cliente {i}", "etapa": "apertura"})
        r.crear_accion(tk, "avisar_ceci", "wati", {"rol": "ceci", "mensaje": "hola"},
                       estado="fallida" if i == 0 else "sugerida")
        r.agregar_evento(tk, None, "etapa", "apertura")

    llamadas_individuales = []
    for nombre in ("listar_acciones", "listar_eventos", "listar_avisos",
                   "listar_recordatorios", "listar_aprobaciones", "listar_correos"):
        orig = getattr(r, nombre)

        def _wrap(fn=orig, n=nombre):
            def inner(*a, **kw):
                llamadas_individuales.append(n)
                return fn(*a, **kw)
            return inner

        monkeypatch.setattr(r, nombre, _wrap())

    monkeypatch.setattr(api, "_repo", r)
    monkeypatch.setattr(config, "API_SIN_AUTH", True)
    monkeypatch.setattr(config, "TOMI_JWT_SECRET", "")
    monkeypatch.setattr(config, "API_TOKEN", "")
    cli = TestClient(api.app)

    resp = cli.get("/api/tickets-allianz")
    assert resp.status_code == 200
    assert len(resp.json()["items"]) == 5
    assert llamadas_individuales == []

    pends = pendientes_ceci(r)
    assert len(pends) == 5
    assert llamadas_individuales == []


# 7. Ticket vencido pasa a por_cerrar aunque ya tuviera recordatorio_sla previo
def test_escanear_vencimientos_pasa_a_por_cerrar_tras_aviso_previo(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MOTOR_ETAPAS", False)
    r = RepositorioSQLite(str(tmp_path / "t.sqlite"))
    ahora = datetime(2026, 12, 15, 18, 0, tzinfo=timezone.utc)
    tk = r.crear_ticket({"nro_ticket": "8801", "estado": "esperando_allianz",
                         "vence_en": (ahora + timedelta(hours=12)).isoformat()})

    # 12h antes: crea el recordatorio SLA, pero todavía no venció.
    enc1 = motor.escanear_vencimientos(r, ahora=ahora, umbral_horas=24)
    assert len(enc1) == 1 and not enc1[0]["vencido"]
    assert r.obtener_ticket(tk)["estado"] == "esperando_allianz"

    # 1h después del vencimiento: no duplica el recordatorio, pero SÍ pasa el ticket a por_cerrar.
    enc2 = motor.escanear_vencimientos(r, ahora=ahora + timedelta(hours=13), umbral_horas=24)
    assert enc2 == []
    assert r.obtener_ticket(tk)["estado"] == "por_cerrar"
    assert len(r.listar_acciones(ticket_id=tk)) == 1


# 8. Aviso de Siniestro no cae como publicidad + envío fallido formateado en digest
def test_aviso_de_siniestro_con_list_unsubscribe_va_a_ceci(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MOTOR_ETAPAS", True)
    monkeypatch.setattr(config, "NOTION_TOKEN", "")
    monkeypatch.setattr(config, "OPENAI_API_KEY", "")
    monkeypatch.setattr(config, "DRY_RUN", True)
    r = RepositorioSQLite(str(tmp_path / "t.sqlite"))
    c = Correo("sin-1", "aviso.electronico@allianz.com.mx", "allianz.com.mx",
               ["integraciones@babilonia.ai"], [], "Aviso de Siniestro póliza VIPP-12345",
               "Se reporta siniestro en póliza VIPP-12345.", headers={"list-unsubscribe": "<x>"})
    clf = clasificar_l1(c)
    assert clf.tipo == TipoCorreo.A_RESPUESTA_TICKET
    out = construir_grafo(r).invoke({"correo": c, "despachar": False})
    t = r.obtener_ticket(out["ticket_id"])
    assert t["delicado"] and t["estado"] == "escalado_ceci"
    assert [a["rol"] for a in out["acciones"]] == ["ceci"]


def test_digest_formatea_envio_fallido(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PANEL_URL", "")
    r = RepositorioSQLite(str(tmp_path / "t.sqlite"))
    tk = r.crear_ticket({"nro_ticket": "901", "estado": "abierto", "cliente_nombre": "Ana Pérez"})
    r.crear_accion(tk, "avisar_cliente", "wati", {"rol": "cliente", "mensaje": "hola"}, estado="fallida")
    _, cuerpo, _ = construir_digest(r)
    assert "envío fallido" in cuerpo and "envio_fallido" not in cuerpo


# 9. Vigía avisa error de DB con cooldown + /api/health/listo + Swagger oculto
def test_vigia_avisa_error_db_con_cooldown(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_ALERTAS_CHAT_ID", "42")
    monkeypatch.setattr(vigia, "_ultimo_aviso_error_db", None)
    enviados = []
    monkeypatch.setattr(vigia, "avisar", lambda txt, tr=None: enviados.append(txt) or True)

    class RepoRoto:
        def leer_valor(self, k):
            raise RuntimeError("connection refused")

    r1 = scheduler.job_vigia(RepoRoto(), datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc))
    r2 = scheduler.job_vigia(RepoRoto(), datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc))
    assert r1 == {"estado": "error"} and r2 == {"estado": "error"}
    assert len(enviados) == 1 and "base de datos" in enviados[0]


def test_health_listo_y_swagger_oculto(tmp_path, monkeypatch):
    r = RepositorioSQLite(str(tmp_path / "t.sqlite"))
    monkeypatch.setattr(api, "_repo", r)
    cli = TestClient(api.app)

    # Sin datos de intake todavía → 200 (evita falsos 503 en primer arranque).
    assert cli.get("/api/health/listo").status_code == 200

    # Intake reciente → 200.
    vigia.marcar_ok(r, datetime.now(timezone.utc) - timedelta(minutes=5))
    ok = cli.get("/api/health/listo")
    assert ok.status_code == 200 and ok.json()["ok"] is True

    # Intake viejo → 503.
    vigia.marcar_ok(r, datetime.now(timezone.utc) - timedelta(hours=3))
    stale = cli.get("/api/health/listo")
    assert stale.status_code == 503 and stale.json()["intake_estado"] == "atrasado"

    # DB rota → 503.
    class RepoRoto:
        def leer_valor(self, k):
            raise RuntimeError("db down")

    monkeypatch.setattr(api, "_repo", RepoRoto())
    down = cli.get("/api/health/listo")
    assert down.status_code == 503 and down.json()["db_ok"] is False

    # Swagger desactivado por defecto en producción.
    assert cli.get("/docs").status_code == 404


# 10. Cancelación en motor viejo también avisa al asesor (nunca al cliente)
def test_cancelacion_en_motor_viejo_avisa_al_asesor(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DRY_RUN", True)
    monkeypatch.setattr(config, "OPENAI_API_KEY", "")
    r = RepositorioSQLite(str(tmp_path / "t.sqlite"))
    tk = r.crear_ticket({"nro_ticket": "777", "estado": "escalado_ceci", "delicado": True,
                         "cliente_nombre": "Luis Prueba", "telefono_asesor": "5599887766"})
    r.guardar_valor(clave_cancelacion(tk), "1")
    c = Correo("canc-old-1", "allianz.mexico@allianz.com.mx", "allianz.com.mx",
               ["integraciones@babilonia.ai"], [], "Solicitud de cancelación póliza PLU3-999",
               "El cliente solicita cancelación.")
    plan = motor.decidir_y_encolar(r, tk, r.obtener_ticket(tk),
                                   Clasificacion(TipoCorreo.A_RESPUESTA_TICKET, 0.9, "t"), {}, c)
    roles = [a["rol"] for a in plan]
    assert roles == ["ceci", "asesor"]
    assert plan[1]["numero"] == "5599887766"
