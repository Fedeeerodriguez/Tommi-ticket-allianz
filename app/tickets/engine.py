"""Motor de tickets (M2 + M8 + parte de M5).

A partir de un correo clasificado + entidades:
  1. Persiste el correo (idempotente).
  2. Si el tipo amerita ticket, busca/crea el ticket y ajusta su estado.
  3. Marca `delicado` si el tema es sensible → debe ir con Ceci (M5).
  4. Registra un evento en la bitácora (M8).

NO envía nada (eso es el motor de acciones, Fase 3/4). Solo estructura y registra.
"""
from __future__ import annotations

import re

from app.acciones import decidir_y_encolar
from app.db import Repositorio
from app.enriquecimiento import enriquecer
from app.models import Clasificacion, Correo, EstadoTicket, TipoCorreo
from app.registro import registrar_en_notion

# Tipos que representan un ticket con Allianz.
_TIPOS_TICKET = {
    TipoCorreo.A_RESPUESTA_TICKET,
    TipoCorreo.B_ACUSE_TICKET,
    TipoCorreo.C_ALLIANZ_PIDE,
    TipoCorreo.D_REENVIO_ASESOR,
    TipoCorreo.E_CC_CLIENTE,
}

# Estado sugerido según el tipo de correo (quién queda "en la pelota").
_ESTADO_POR_TIPO = {
    TipoCorreo.A_RESPUESTA_TICKET: EstadoTicket.ESPERANDO_CLIENTE,   # Allianz respondió → revisar/avisar
    TipoCorreo.B_ACUSE_TICKET: EstadoTicket.ESPERANDO_ALLIANZ,       # ticket abierto, Allianz procesa
    TipoCorreo.C_ALLIANZ_PIDE: EstadoTicket.ESPERANDO_CLIENTE,       # falta algo del cliente
    TipoCorreo.D_REENVIO_ASESOR: EstadoTicket.ABIERTO,               # hay que levantar el ticket
    TipoCorreo.E_CC_CLIENTE: EstadoTicket.ESPERANDO_ALLIANZ,         # cliente escribió, esperamos Allianz
}

_EVENTO_POR_TIPO = {
    TipoCorreo.A_RESPUESTA_TICKET: "respuesta_allianz",
    TipoCorreo.B_ACUSE_TICKET: "ticket_creado",
    TipoCorreo.C_ALLIANZ_PIDE: "pedido_a_cliente",
    TipoCorreo.D_REENVIO_ASESOR: "solicitud_asesor",
    TipoCorreo.E_CC_CLIENTE: "cliente_escribio_allianz",
    TipoCorreo.F_CONSULTA_PRODUCTO: "consulta_tramite",
}

# Estado del ticket según el SUBTIPO Allianz (más fino que por tipo; Fase B).
_ESTADO_POR_SUBTIPO = {
    "apertura_nuestra": EstadoTicket.ESPERANDO_ALLIANZ,    # abrimos el ticket, Allianz procesa
    "asignacion_ticket": EstadoTicket.ESPERANDO_ALLIANZ,   # nos asignaron nº, espera ejecutivo
    "recordatorio": EstadoTicket.POR_CERRAR,               # urgente: responder o se cierra
    "respuesta_participante": EstadoTicket.ESPERANDO_CLIENTE,  # alguien respondió → revisar/actuar
    "cierre": EstadoTicket.RESUELTO,                        # Allianz cerró la solicitud
    "ticket_otro": EstadoTicket.ABIERTO,
}


def estado_sugerido(clf: Clasificacion, delicado: bool) -> EstadoTicket:
    """Estado a asignar: delicado manda; si hay subtipo Allianz, lo usa; si no, por tipo."""
    if delicado:
        return EstadoTicket.ESCALADO_CECI
    sub = getattr(clf, "subtipo", None)
    if sub and sub in _ESTADO_POR_SUBTIPO:
        return _ESTADO_POR_SUBTIPO[sub]
    return _ESTADO_POR_TIPO.get(clf.tipo, EstadoTicket.ABIERTO)

# Temas sensibles → forzosamente Ceci (confirmado con Ceci).
# Sin \b final: son raíces/prefijos (reclamaci→reclamación, cancelaci→cancelación, etc.).
# NOTA: "cambio de beneficiario" NO es delicado — es self-service del portal (Ceci), por eso
# 'beneficiari' no está acá. Un fallecimiento/siniestro con beneficiario igual cae por sus
# otras raíces.
_RE_DELICADO = re.compile(
    r"\b(cancelaci|cancelar|rescate|retiro\s+total|fallecimiento|defunci|deceso|"
    r"siniestro|reclamaci|fraude|demanda|conducta|devoluci[oó]n\s+de\s+prima)",
    re.I,
)


# Pie fijo de los correos de tickets de Allianz: "…puede variar dependiendo del tipo de trámite, consulta y/o
# reclamación que solicite…". Marcaba como delicados 18 de cada 40 tickets (medido 17/11 en integraciones@) y
# así el asesor y el cliente se quedaban sin avisos.
# Lo mismo con el aviso de solicitud resuelta: "…no es posible realizar ningún cambio o cancelación después de…".
_RE_PIE_ALLIANZ = re.compile(r"tr[aá]mite,?\s*consulta\s+y/o\s+reclamaci[oó]n|"
                             r"no\s+es\s+posible\s+realizar\s+ning[uú]n\s+cambio\s+o\s+cancelaci[oó]n", re.I)


def es_delicado(correo: Correo) -> bool:
    texto = _RE_PIE_ALLIANZ.sub(" ", f"{correo.asunto}\n{correo.cuerpo_texto}")
    return bool(_RE_DELICADO.search(texto))


# Cancelación (la pide el cliente o Allianz avisa que se canceló): sigue siendo delicado —al cliente no se le
# escribe—, pero además del aviso a Ceci se le avisa al asesor para que lo contacte (Ceci, 17/11).
_RE_CANCELACION = re.compile(r"\b(cancelaci|cancelar|cancelad)", re.I)
# Pie fijo de Allianz que menciona "cancelación" en todos los avisos de solicitud resuelta (no es una).
_RE_PIE_CANCELACION = re.compile(r"no\s+es\s+posible\s+realizar\s+ning[uú]n\s+cambio\s+o\s+cancelaci[oó]n", re.I)


def es_cancelacion(correo: Correo) -> bool:
    texto = _RE_PIE_CANCELACION.sub(" ", f"{correo.asunto}\n{correo.cuerpo_texto}")
    return bool(_RE_CANCELACION.search(texto))


def clave_cancelacion(ticket_id) -> str:
    return f"delicado_cancelacion:{ticket_id}"


def delicado_avisa_asesor(repo: Repositorio, ticket: dict) -> bool:
    """¿Este ticket delicado es una cancelación? Entonces el asesor sí recibe el aviso (el cliente no)."""
    try:
        return bool(ticket.get("id") and repo.leer_valor(clave_cancelacion(ticket["id"])))
    except Exception:  # noqa: BLE001
        return False


def procesar_correo(repo: Repositorio, correo: Correo, clf: Clasificacion, entidades: dict) -> dict:
    """Devuelve un resumen de lo que se hizo (para logging/UI)."""
    correo_id, es_nuevo = repo.guardar_correo(correo, clf, entidades)
    resultado: dict = {"correo_id": correo_id, "es_nuevo": es_nuevo, "tipo": clf.tipo.value,
                       "ticket_id": None, "accion": None}

    if not es_nuevo:
        resultado["accion"] = "correo duplicado (idempotente), ignorado"
        return resultado

    if clf.tipo not in _TIPOS_TICKET:
        resultado["accion"] = "no genera ticket (consulta/sistema/publicidad)"
        return resultado

    delicado = es_delicado(correo)

    # Cruce con Notion (M6): resuelve asesor/DAF/cliente por póliza o correo del cliente.
    # Notion completa los datos del cliente; la póliza solo si es la del correo (ver enriquecer).
    notion = enriquecer(entidades)
    for k in ("poliza", "cliente_correo", "cliente_nombre"):
        if notion.get(k):
            entidades[k] = notion[k]
    if notion.get("found"):
        resultado["notion"] = {"asesor": notion.get("asesor_correo"), "daf": notion.get("daf_nombre"),
                               "cliente": notion.get("cliente_nombre"), "producto": notion.get("producto")}

    # Ticket existente SOLO por n° de Allianz (póliza/cliente no eligen ticket: ver nodos.n_upsert_ticket).
    ticket = repo.buscar_ticket(entidades.get("nro_ticket"), None, None) if entidades.get("nro_ticket") else None

    estado = EstadoTicket.ESCALADO_CECI if delicado else _ESTADO_POR_TIPO.get(clf.tipo, EstadoTicket.ABIERTO)

    # Datos resueltos (extracción + Notion) para persistir en el ticket.
    resueltos = {
        "nro_ticket": entidades.get("nro_ticket"),
        "poliza": entidades.get("poliza"),
        "cliente_nombre": entidades.get("cliente_nombre"),
        "cliente_correo": entidades.get("cliente_correo"),
        "asesor_correo": notion.get("asesor_correo"),
        "daf": notion.get("daf_nombre"),
    }

    if ticket:
        ticket_id = ticket["id"]
        campos = {"estado": estado.value}
        if delicado and not ticket.get("delicado"):
            campos["delicado"] = True
        for col, val in resueltos.items():  # completar lo que faltaba
            if val and not ticket.get(col):
                campos[col] = val
        repo.actualizar_ticket(ticket_id, **campos)
        resultado["accion"] = f"ticket actualizado → {estado.value}" + (" [DELICADO→Ceci]" if delicado else "")
    else:
        ticket_id = repo.crear_ticket({
            **resueltos,
            "estado": estado.value,
            "delicado": delicado,
            "abierto_por": _abierto_por(clf.tipo),
        })
        resultado["accion"] = f"ticket creado → {estado.value}" + (" [DELICADO→Ceci]" if delicado else "")

    repo.vincular_correo(correo_id, ticket_id)
    repo.agregar_evento(ticket_id, correo_id, _EVENTO_POR_TIPO.get(clf.tipo, "evento"),
                        (correo.asunto or "")[:200])
    resultado["ticket_id"] = ticket_id
    resultado["delicado"] = delicado

    # Registro en Notion (objetivo 3): UPSERT en la base Tickets Allianz + bitácora.
    # Respeta DRY_RUN (arma el payload, no escribe).
    ticket_repr = {**resueltos, "estado": estado.value, "delicado": delicado}
    resultado["registro_notion"] = registrar_en_notion(
        ticket_repr, notion, correo, clf.tipo.value,
        bitacora=f"{_EVENTO_POR_TIPO.get(clf.tipo, 'evento')}: {(correo.asunto or '')[:160]}",
    )

    # Motor de acciones (M3/M4/M7): decide y encola lo que Tommy HARÍA (estado 'sugerida').
    resultado["acciones"] = decidir_y_encolar(repo, ticket_id, ticket_repr, clf, notion, correo)
    return resultado


def _abierto_por(tipo: TipoCorreo) -> str:
    if tipo in (TipoCorreo.A_RESPUESTA_TICKET, TipoCorreo.B_ACUSE_TICKET, TipoCorreo.C_ALLIANZ_PIDE):
        return "allianz"
    if tipo == TipoCorreo.D_REENVIO_ASESOR:
        return "asesor"
    if tipo == TipoCorreo.E_CC_CLIENTE:
        return "cliente"
    return "tommy"
