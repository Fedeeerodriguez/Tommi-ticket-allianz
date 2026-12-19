"""Fallas que encontró Ceci en la revisión de diciembre: capacitaciones, notas de reactivación sin contexto,
avisos genéricos, firma del celular en el mensaje, y el pago confirmado tomado como pedido."""
import json

import pytest

from app import config
from app.acciones import avisos_equipo, resumen
from app.acciones.motor import decidir_y_encolar, escanear_inactividad, texto_reactivacion
from app.agentes import guardarrailes
from app.clasificador.etapas import Etapa, _etapa_persona
from app.db.repo import RepositorioSQLite
from app.models import Clasificacion, Correo, TipoCorreo


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for k, v in (("DRY_RUN", True), ("OPENAI_API_KEY", ""), ("API_TOKEN", "")):
        monkeypatch.setattr(config, k, v)
    monkeypatch.setattr(config, "EQUIPO_ADMIN_WHATSAPP", json.dumps({"Yanelli": "5511", "Jimena": "5522"}))
    return RepositorioSQLite(str(tmp_path / "t.sqlite"))


def correo(asunto, cuerpo="Hola, comparto la liga https://events.example/abc"):
    return Correo(message_id="m1", remitente="integraciones@allianz.com.mx", remitente_dominio="allianz.com.mx", para=[], cc=[], asunto=asunto, cuerpo_texto=cuerpo)


def encolar(repo, asunto, cuerpo="x", tipo=TipoCorreo.C_ALLIANZ_PIDE, **ticket):
    tk = repo.crear_ticket({"nro_ticket": "99", "estado": "esperando_cliente", **ticket})
    plan = decidir_y_encolar(repo, tk, repo.obtener_ticket(tk), Clasificacion(tipo=tipo, confianza=1.0, motivo="t"),
                             {}, correo(asunto, cuerpo))
    return tk, plan


@pytest.mark.parametrize("asunto", ["Capacitación. Perfilador Patrimonial", "RE: Capacitación | Conoce OptiMaxx elite",
                                    'Presentación "Casos reales OptiMaxx patrimonial"', "[EXT] Webinar de producto"])
def test_capacitacion_va_al_equipo_y_a_ceci_sin_recordatorio(repo, asunto):
    tk, plan = encolar(repo, asunto)
    assert {a["tipo_accion"] for a in plan} == {"avisar_equipo", "avisar_ceci"}
    assert sorted(a["para"] for a in plan) == ["Anayansi", "Ceci", "Jimena", "José".replace("é", "e"), "Yanelli"]
    assert not any(a["rol"] in ("cliente", "asesor") or a["tipo_accion"] == "recordatorio" for a in plan)
    # solo sale a quien tiene número; al resto no se le inventa uno
    assert {a["para"]: a.get("numero") for a in plan if a["rol"] == "equipo"} == {
        "Anayansi": None, "Yanelli": "5511", "Jimena": "5522", "Jose": None}
    assert repo.obtener_ticket(tk)["estado"] == "resuelto"


def test_acceso_a_rpg_va_solo_a_jimena(repo):
    _, plan = encolar(repo, "ACCESO a RPG")
    assert [(a["para"], a["numero"]) for a in plan] == [("Jimena", "5522")]


def test_observador_va_solo_a_ceci(repo):
    _, plan = encolar(repo, "[Allianz México Ticket-2701816] Sistema escribió un mensaje",
                      "Se agregó como observador en la solicitud: 2701816")
    assert [a["tipo_accion"] for a in plan] == ["avisar_ceci"] and "observador" in plan[0]["mensaje"]


def test_un_tramite_normal_no_se_desvia(repo):
    _, plan = encolar(repo, "[Allianz México Ticket-1] Allianz escribió un mensaje", "Necesitamos el curso de vida",
                      tipo=TipoCorreo.A_RESPUESTA_TICKET)
    assert avisos_equipo.clasificar("[Allianz México Ticket-1] Allianz escribió un mensaje") is None
    assert not any(a["tipo_accion"] in ("avisar_equipo",) for a in plan)


def test_prorroga_avisa_tambien_a_yanelli(repo):
    _, plan = encolar(repo, "Solicitud de prórroga PLU3-380660", "Se concede prórroga", tipo=TipoCorreo.A_RESPUESTA_TICKET)
    assert ("Yanelli", "5511") in [(a.get("para"), a.get("numero")) for a in plan]


def test_la_nota_de_reactivacion_dice_de_que_se_trata(repo):
    tk = repo.crear_ticket({"nro_ticket": "2701", "estado": "esperando_allianz", "cliente_nombre": "Ana Pérez",
                            "poliza": "PLU3-123", "asunto_hilo": "[EXT] Cambio de beneficiario"})
    repo.agregar_evento(tk, None, "correo", "Allianz pidió la carta firmada")
    nota = texto_reactivacion(repo, repo.obtener_ticket(tk), 3)
    for dato in ("2701", "Ana Pérez", "Cambio de beneficiario", "PLU3-123", "esperamos respuesta de Allianz",
                 "Allianz pidió la carta firmada"):
        assert dato in nota


def test_no_se_reactiva_lo_terminado_ni_las_capacitaciones(repo):
    repo.crear_ticket({"nro_ticket": "1", "estado": "esperando_cliente", "etapa": "atendida"})
    repo.crear_ticket({"nro_ticket": "2", "estado": "esperando_cliente", "asunto_hilo": "Capacitación. Perfilador"})
    repo.conn.execute("update tickets set ultima_actividad=datetime('now','-9 days')")
    repo.conn.commit()
    assert escanear_inactividad(repo, dias=3) == []


def test_sin_pedido_concreto_al_cliente_no_se_le_escribe_relleno():
    assert resumen.generar("cliente", {"tipo": "C_allianz_pide"}) is None


def test_el_aviso_al_asesor_sin_n_de_ticket_no_dice_ticket_raya():
    t = resumen._plantilla("asesor", {"cliente_nombre": "Ana Pérez", "asunto": "Cambio de beneficiario"})
    assert "—" not in t and "Ana Pérez" in t and "Cambio de beneficiario" in t


def test_la_firma_del_celular_no_es_la_novedad():
    limpio = guardarrailes.limpiar_mensaje_allianz("Adjunto las cartas.\nObtener Outlook para iOS")
    assert "Outlook" not in limpio and "cartas" in limpio


def test_pago_acreditado_no_es_un_requerimiento():
    msg = "Estimado cliente, Se le confirma que su pago por $ 15,000.00 pesos del día 25/11/2026 se encuentra acreditado a su póliza"
    assert _etapa_persona(msg, "allianz")[0] == Etapa.ATENDIDA
    # con un pedido explícito en el mismo correo sigue siendo requerimiento
    assert _etapa_persona(msg + ". Favor de enviar su estado de cuenta", "allianz")[0] == Etapa.REQUERIMIENTO


def test_sin_novedades_llega_al_resumen_de_ceci(repo):
    from app.api import motivos_para_ceci
    from app.resumen_equipo import construir_digest
    tk = repo.crear_ticket({"nro_ticket": "7", "estado": "esperando_allianz", "cliente_nombre": "Ana Pérez"})
    assert "sin_novedades" not in motivos_para_ceci(repo, repo.obtener_ticket(tk))
    repo.conn.execute("update tickets set ultima_actividad=datetime('now','-9 days')")
    repo.conn.commit()
    escanear_inactividad(repo, dias=3)
    assert "sin_novedades" in motivos_para_ceci(repo, repo.obtener_ticket(tk))
    asunto, cuerpo, _ = construir_digest(repo)
    assert "Ticket 7" in cuerpo and "sin novedades" in cuerpo
    repo.actualizar_ticket(tk, estado="resuelto")
    assert "sin_novedades" not in motivos_para_ceci(repo, repo.obtener_ticket(tk))


# --- Ruteo de correos administrativos (Ceci, 04-12/12) ---------------------------------------------------------

@pytest.mark.parametrize("asunto,esperado", [
    ("Confirmación Cambio de Agente póliza 123", {"Ceci", "Jose"}),
    ("RE: Endoso cambio agente PLU3-1", {"Ceci", "Jose"}),
    ("Solicitud de prórroga PLU3-380660", {"Yanelli"}),
    ("Alta de asesor Juan Pérez", {"Yanelli"}),
    ("Actualización RC agentes", {"Ceci", "Jose"}),
    ("DAF 2026", {"Ceci", "Jose"}),
    ("Devolución de pago póliza 55", {"Ceci"}),
    ("Aclaración de pagos", {"Ceci"}),
])
def test_correo_administrativo_va_solo_a_quien_corresponde(repo, asunto, esperado):
    tk, plan = encolar(repo, asunto, "Se confirma el movimiento solicitado.", tipo=TipoCorreo.A_RESPUESTA_TICKET)
    assert {a["para"] for a in plan} == esperado
    assert not any(a["rol"] in ("cliente", "asesor", "allianz") or a["tipo_accion"] in ("recordatorio", "enviar_a_allianz")
                   for a in plan)
    assert all("Se menciona que" in a["mensaje"] for a in plan)
    assert repo.obtener_ticket(tk)["estado"] == "resuelto"


def test_un_pago_generico_no_se_desvia():
    assert avisos_equipo.clasificar("Pago de póliza 123 acreditado") is None
    assert avisos_equipo.clasificar("Cambio de Cuenta agente") is None


def test_reexigencia_fuera_de_tema_apagada_por_defecto(repo, monkeypatch):
    from app.acciones import motor
    orq = {"fuera_de_tema": True, "cuerpo_allianz": "Estimados, favor de atender lo solicitado.", "tramite_resuelto": False}
    monkeypatch.setattr(motor, "_orquestar_allianz", lambda ctx, c: orq)
    assert config.REEXIGIR_FUERA_DE_TEMA is False
    _, plan = encolar(repo, "[Allianz México Ticket-5] Allianz escribió un mensaje", "Gracias por su correo",
                      tipo=TipoCorreo.A_RESPUESTA_TICKET)
    assert not any(a["tipo_accion"] == "enviar_a_allianz" for a in plan)
    monkeypatch.setattr(config, "REEXIGIR_FUERA_DE_TEMA", True)
    _, plan = encolar(repo, "[Allianz México Ticket-6] Allianz escribió un mensaje", "Gracias por su correo",
                      tipo=TipoCorreo.A_RESPUESTA_TICKET, nro_ticket="98")
    assert any(a["tipo_accion"] == "enviar_a_allianz" for a in plan)


def test_sin_novedades_espera_los_dias_y_el_resumen_lo_topa(repo, monkeypatch):
    from app.api import motivos_para_ceci
    from app.resumen_equipo import construir_digest
    monkeypatch.setattr(config, "RESUMEN_MAX_SIN_NOVEDADES", 2)
    ids = [repo.crear_ticket({"nro_ticket": str(700 + i), "estado": "esperando_allianz", "cliente_nombre": f"Cli {i}"})
           for i in range(4)]
    repo.conn.execute("update tickets set ultima_actividad=datetime('now','-5 days')")
    repo.conn.commit()
    escanear_inactividad(repo, dias=3)
    assert "sin_novedades" not in motivos_para_ceci(repo, repo.obtener_ticket(ids[0]))   # 5 < 7 días
    repo.conn.execute("update tickets set ultima_actividad=datetime('now','-9 days')")
    repo.conn.commit()
    escanear_inactividad(repo, dias=3)
    assert all("sin_novedades" in motivos_para_ceci(repo, repo.obtener_ticket(i)) for i in ids)
    _, cuerpo, _ = construir_digest(repo)
    assert cuerpo.count("• Ticket") == 2 and "y 2 tickets más sin novedades" in cuerpo


# --- Conducto de cobro y aplicación de pago (Ceci, 17/12) ------------------------------------------------------

@pytest.mark.parametrize("asunto,cuerpo", [
    ("CAMBIO CONDUCTO DE COBRO póliza 123", "x"),
    ("RE: Cambio de conducto de cobro", "x"),
    ("Solicitud", "Por favor tramitar el cambio conducto de cobro de la póliza"),
])
def test_cambio_de_conducto_de_cobro_solo_a_yanelli(repo, asunto, cuerpo):
    tk, plan = encolar(repo, asunto, cuerpo, tipo=TipoCorreo.A_RESPUESTA_TICKET)
    assert [a["para"] for a in plan] == ["Yanelli"] and plan[0]["numero"] == "5511"
    assert repo.obtener_ticket(tk)["estado"] == "resuelto"


def test_aplicacion_de_pago_solo_se_valida_con_administrativos(repo):
    tk, plan = encolar(repo, "Recordatorio aplicación de pago póliza 55", "Favor de aplicar el pago",
                       tipo=TipoCorreo.A_RESPUESTA_TICKET)
    assert {a["para"] for a in plan} == {"Yanelli", "Ceci"}
    assert all("validar con Administrativos" in a["mensaje"] for a in plan)
    assert not any(a["rol"] in ("cliente", "asesor", "allianz") or a["tipo_accion"] == "recordatorio" for a in plan)
    assert repo.obtener_ticket(tk)["estado"] == "resuelto"


def test_el_tramite_aplicacion_de_pago_que_abrimos_no_se_desvia():
    assert avisos_equipo.clasificar("Aplicación de pago - Póliza 123", "Adjuntamos: formato.pdf.") is None
