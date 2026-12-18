"""Motor de acciones: decide QUÉ haría Tommy por cada ticket y lo encola (estado 'sugerida').

Reglas (modo sugerencia, no envía nada):
  - DELICADO → SOLO escalar a Ceci (no se auto-notifica al cliente).           [M5]
  - A_respuesta_ticket → avisar al cliente + al asesor (WhatsApp coloquial).    [M4]
  - B_acuse_ticket     → avisar al asesor (se abrió el ticket).
  - C_allianz_pide     → avisar al cliente + recordatorio interno a +2 días.    [M7]
  - E_cc_cliente       → recordatorio a +2 días (esperamos respuesta de Allianz).
  - D_reenvio_asesor   → sugerir envío a Allianz (Fase 4) + avisar al asesor.

Canales: 'wati' (WhatsApp), 'email' (Allianz), 'interno' (Ceci/panel).
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Optional

from app import config
from app.agentes import guardarrailes
from app.db import Repositorio
from app.models import Clasificacion, Correo, TipoCorreo
from app.tramites import Ruta, identificar_tramite, instrucciones_cliente
from . import avisos_equipo, resumen

_DIAS_RECORDATORIO = 2

# Notas para el equipo ("Reactivar ticket sin novedades…", "Recordatorio: verificar si…"): se ven en el panel y
# no salen a nadie (Fede, 02/12). El despacho las frena aunque vengan con otro canal (las encoladas antes).
NOTAS_INTERNAS = ("recordatorio", "reactivacion")

# Estados en los que una acción sigue "viva" (aún no despachada/descartada). Sirve para no
# apilar duplicados: mientras haya una acción viva del mismo tipo, no se crea otra.
_ACC_VIVA = ("sugerida", "pendiente_ceci", "pendiente_wati", "simulada")

# Señales fuertes de que Allianz confirmó que el trámite quedó resuelto → cerrar el ticket
# (conservador: solo frases claras de cierre, para no cerrar algo que sigue abierto).
# `_G` = hueco corto (<=20 chars) que NO contiene "no" → tolera "póliza fue emitida",
# "trámite quedó concluido", sin cerrar por una negación ("la póliza no fue emitida").
_G = r"(?:(?!\bno\b).){0,20}?"
_RESUELTO_RE = re.compile(
    r"(?:pago|dep[oó]sito)" + _G + r"aplicad|"
    r"aplicad[oa]\s+correctamente|"
    r"tr[aá]mite" + _G + r"(?:concluid|finalizad|complet|resuelt)|"
    r"p[oó]liza" + _G + r"(?:emitid|generad|expedid)|"
    r"solicitud" + _G + r"(?:aprobad|concluid|complet)|"
    r"proceso" + _G + r"(?:concluid|finalizad|complet)",
    re.IGNORECASE)


def _ya_hay_accion(repo: Repositorio, ticket_id: int, tipo: str) -> bool:
    """True si el ticket ya tiene una acción viva de ese tipo (evita apilar duplicados por ciclo)."""
    try:
        acc = repo.listar_acciones(ticket_id=ticket_id) or []
    except Exception:  # noqa: BLE001
        return False
    return any(a.get("tipo_accion") == tipo and a.get("estado") in _ACC_VIVA for a in acc)


# "ATENDIDA OP3D-14798": así cierra Allianz las solicitudes en su sistema de tickets.
# Se descarta si en los 25 caracteres previos hay una negación ("no ha sido atendida").
_ATENDIDA_RE = re.compile(r"\batendid[ao]s?\b", re.IGNORECASE)
_NEGACION_RE = re.compile(r"\b(?:no|aun|aún|todav[ií]a|sin|pendiente)\b", re.IGNORECASE)


def _allianz_resuelto(texto: str) -> bool:
    """True si el correo de Allianz confirma que el trámite quedó resuelto/cerrado."""
    texto = texto or ""
    if _RESUELTO_RE.search(texto):
        return True
    for m in _ATENDIDA_RE.finditer(texto):
        if not _NEGACION_RE.search(texto[max(0, m.start() - 25):m.start()]):
            return True
    return False


def _mas_dias(dias: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=dias)).isoformat()


def decidir_y_encolar(repo: Repositorio, ticket_id: int, ticket: dict,
                      clf: Clasificacion, notion: dict, correo: Correo) -> list[dict]:
    """Devuelve la lista de acciones sugeridas (y las persiste en la tabla `acciones`)."""
    ctx = {
        "tipo": clf.tipo.value,
        "subtipo": getattr(clf, "subtipo", None),
        "nro_ticket": ticket.get("nro_ticket"),
        "poliza": ticket.get("poliza"),
        "cliente_nombre": ticket.get("cliente_nombre") or notion.get("cliente_nombre"),
        "producto": notion.get("producto"),
        "asunto": correo.asunto,
        # Lo que Allianz escribió en ESTE correo (sin avisos del sistema ni hilo citado): la IA
        # solo puede contar hechos que estén acá. Y quién lo escribió (empleado de Allianz,
        # NUNCA el cliente: era la causa de los "Hola Silvia" en tickets de otra persona).
        "novedad_allianz": guardarrailes.limpiar_mensaje_allianz(correo.cuerpo_texto),
        "autor_mensaje_allianz": guardarrailes.autor_del_asunto(correo.asunto),
        # v2: historial del hilo (bitácora) para que el orquestador tenga contexto de qué pasó.
        "historial": _historial_ticket(repo, ticket_id),
    }
    cliente_dest = ticket.get("cliente_correo") or notion.get("cliente_correo")
    asesor_dest = ticket.get("asesor_correo") or notion.get("asesor_correo")
    # Fase F: teléfonos (Notion Emisiones o ya persistidos en el ticket) para el ruteo por WATI.
    tel_cliente = ticket.get("telefono_cliente") or notion.get("telefono_cliente")
    tel_asesor = ticket.get("telefono_asesor") or notion.get("telefono_asesor")

    plan: list[dict] = []

    # M5: delicado → SOLO Ceci (los mensajes a Ceci van por WATI). Fase E: los temas realmente
    # sensibles (fallecimiento, siniestro, cancelación, rescate, fraude…) no se auto-responden;
    # Ceci interviene a mano. Los críticos NO delicados (período de descanso, suspensión de
    # aportaciones) sí se autoarman como trámite y el guardarraíl del despacho retiene el borrador.
    if ticket.get("delicado"):
        plan.append({"tipo_accion": "escalar_ceci", "canal": "wati", "rol": "ceci",
                     "destinatario": None,
                     "mensaje": f"Ticket DELICADO ({clf.tipo.value}) requiere intervención de Ceci. "
                                f"Cliente: {ctx['cliente_nombre'] or '—'} · asunto: {correo.asunto}"})
        from app.tickets.engine import delicado_avisa_asesor
        if delicado_avisa_asesor(repo, {**ticket, "id": ticket_id}):
            plan.append({"tipo_accion": "avisar_asesor", "canal": "wati", "rol": "asesor",
                         "destinatario": asesor_dest, "numero": tel_asesor,
                         "mensaje": f"Cancelación · Ticket {ctx.get('nro_ticket') or '—'}"
                                    + (f" · {ctx['cliente_nombre']}" if ctx.get("cliente_nombre") else "")
                                    + f": «{correo.asunto}». Contacta al cliente para revisar el caso "
                                      f"(no se le escribió al cliente)."})
        return _persistir(repo, ticket_id, plan)

    # Capacitaciones, cursos y "te agregamos como observador": no son un trámite de un cliente. Van al equipo
    # administrativo (o solo a Ceci), sin recordatorios ni seguimiento (Ceci, 02-12/12).
    especial = None if avisos_equipo.abierto_por_nosotros(ticket) else avisos_equipo.clasificar(correo.asunto, correo.cuerpo_texto)
    if especial:
        plan = avisos_equipo.aviso_equipo(especial, correo.asunto, correo.cuerpo_texto, ticket.get("nro_ticket"))
        _persistir(repo, ticket_id, plan)
        try:
            repo.actualizar_ticket(ticket_id, estado="resuelto")
            repo.agregar_evento(ticket_id, None, "aviso_equipo",
                                f"Correo de {especial}: se avisó al equipo administrativo, sin seguimiento.")
        except Exception:  # noqa: BLE001
            pass
        return plan

    # Consulta de trámite (F): instruir al cliente (portal) o gestionar nosotros por mail.
    if clf.tipo == TipoCorreo.F_CONSULTA_PRODUCTO:
        return _plan_tramite(repo, ticket_id, ctx, correo, cliente_dest, asesor_dest)

    tipo = clf.tipo
    if tipo == TipoCorreo.A_RESPUESTA_TICKET:
        # Cierre (bug fix): si Allianz confirma que el trámite quedó resuelto, cerramos el ticket
        # (avisamos que se resolvió) y NO re-exigimos ni seguimos con recordatorios de SLA.
        if _allianz_resuelto(correo.cuerpo_texto or ""):
            plan.append({"tipo_accion": "avisar_cliente", "canal": "wati", "rol": "cliente",
                         "destinatario": cliente_dest, "numero": tel_cliente,
                         "mensaje": _cierre_cliente(ctx)})
            plan.append({"tipo_accion": "avisar_asesor", "canal": "wati", "rol": "asesor",
                         "destinatario": asesor_dest, "numero": tel_asesor,
                         "mensaje": _cierre_asesor(ctx)})
            _persistir(repo, ticket_id, plan)
            try:
                repo.actualizar_ticket(ticket_id, estado="resuelto")
                for a in repo.listar_acciones(ticket_id=ticket_id, estado="pendiente_ceci"):
                    if a.get("tipo_accion") == "enviar_a_allianz":   # ya no hace falta que Ceci lo apruebe
                        repo.actualizar_accion(a["id"], "omitida", {"motivo": "Allianz ya resolvió el ticket"})
                repo.agregar_evento(ticket_id, None, "cierre_auto",
                                    "Allianz confirmó la resolución → ticket cerrado automáticamente.")
            except Exception:  # noqa: BLE001
                pass
            return plan
        plan.append(_msg("avisar_cliente", "wati", "cliente", cliente_dest, ctx, numero=tel_cliente))
        plan.append(_msg("avisar_asesor", "wati", "asesor", asesor_dest, ctx, numero=tel_asesor))
        # Asertividad (v2): si el orquestador detecta que Allianz respondió FUERA DE TEMA,
        # el bot re-exige en el hilo (no lo da por bueno). Ese correo saliente pasa igual por
        # el guardarraíl de Fase E (si es crítico → visto bueno de Ceci). Dedup para no apilar.
        orq = _orquestar_allianz(ctx, correo)
        if orq.get("descartado"):
            repo.agregar_evento(ticket_id, None, "borrador_descartado",
                                f"Correo a Allianz de la IA descartado: {orq['descartado']}")
        # Solo con cuerpo VALIDADO (los guardarraíles lo anulan si inventa) y si el trámite no
        # quedó resuelto según la IA. Sin cuerpo válido no se re-exige: mejor nada que inventar.
        if (config.REEXIGIR_FUERA_DE_TEMA and orq.get("fuera_de_tema") and orq.get("cuerpo_allianz")
                and not orq.get("tramite_resuelto") and not _ya_pendiente_allianz(repo, ticket_id)):
            plan.append({"tipo_accion": "enviar_a_allianz", "canal": "email", "rol": "allianz",
                         "destinatario": None,
                         "mensaje": "Re-exigencia: Allianz respondió fuera de tema.",
                         "cuerpo": orq["cuerpo_allianz"], "nota_asertividad": orq.get("nota_asertividad")})
    elif tipo == TipoCorreo.B_ACUSE_TICKET:
        plan.append(_msg("avisar_asesor", "wati", "asesor", asesor_dest, ctx, numero=tel_asesor))
    elif tipo == TipoCorreo.C_ALLIANZ_PIDE:
        plan.append(_msg("avisar_cliente", "wati", "cliente", cliente_dest, ctx, numero=tel_cliente))
        plan.append({"tipo_accion": "recordatorio", "canal": "interno", "rol": "seguimiento",
                     "destinatario": None,
                     "programada_para": _mas_dias(_DIAS_RECORDATORIO),
                     "mensaje": f"Recordatorio{_ref(ctx, correo)}: verificar si el cliente envió lo que pidió Allianz."})
    elif tipo == TipoCorreo.E_CC_CLIENTE:
        plan.append({"tipo_accion": "recordatorio", "canal": "interno", "rol": "seguimiento",
                     "destinatario": None, "programada_para": _mas_dias(_DIAS_RECORDATORIO),
                     "mensaje": f"Recordatorio{_ref(ctx, correo)}: chequear si Allianz respondió la solicitud del cliente."})
    elif tipo == TipoCorreo.D_REENVIO_ASESOR:
        orq = _orquestar_allianz(ctx, correo)   # el cerebro redacta el cuerpo (asertivo) si hay LLM
        nota = orq.get("nota_asertividad")
        if orq.get("descartado"):
            nota = f"Borrador de la IA descartado ({orq['descartado']}); se usa la plantilla."
        plan.append({"tipo_accion": "enviar_a_allianz", "canal": "email", "rol": "allianz",
                     "destinatario": None,
                     "mensaje": "Levantar el ticket ante Allianz (requiere Directorio + autorización).",
                     "cuerpo": orq.get("cuerpo_allianz"),
                     "nota_asertividad": nota})
        plan.append(_msg("avisar_asesor", "wati", "asesor", asesor_dest, ctx, numero=tel_asesor))

    # Prórroga: además del asesor y el cliente, se entera Yanelli (Ceci, ticket 1156).
    if avisos_equipo.hay_prorroga(correo.asunto, correo.cuerpo_texto):
        plan += avisos_equipo.aviso_prorroga(correo.asunto, ticket.get("nro_ticket"))

    return _persistir(repo, ticket_id, plan)


def _ref(ctx: dict, correo: Correo) -> str:
    """' · ticket 123 · Cliente · asunto' para que la nota diga de qué ticket habla."""
    partes = [f"ticket {ctx['nro_ticket']}" if ctx.get("nro_ticket") else None, ctx.get("cliente_nombre"),
              (correo.asunto or "")[:100] or None]
    return "".join(f" · {p}" for p in partes if p)


def _historial_ticket(repo: Repositorio, ticket_id: int, limite: int = 8) -> list[dict]:
    """Bitácora reciente del ticket (para dar contexto al orquestador). Defensivo."""
    try:
        evs = repo.listar_eventos(ticket_id) or []
    except Exception:  # noqa: BLE001
        return []
    return [{"evento": e.get("tipo_evento"), "detalle": e.get("resumen"), "fecha": str(e.get("created_at"))}
            for e in evs[-limite:]]


def _ya_pendiente_allianz(repo: Repositorio, ticket_id: int) -> bool:
    """True si ya hay un correo a Allianz sin despachar (evita apilar re-exigencias)."""
    try:
        acc = repo.listar_acciones(ticket_id=ticket_id) or []
    except Exception:  # noqa: BLE001
        return False
    return any(a.get("tipo_accion") in ("enviar_a_allianz", "gestionar_tramite")
               and a.get("estado") in ("sugerida", "pendiente_ceci") for a in acc)


def _orquestar_allianz(ctx: dict, correo: Correo) -> dict:
    """Pide al orquestador (LLM) el cuerpo asertivo para el correo a Allianz. {} si no hay LLM.
    Defensivo: cualquier problema → {} y el despacho usa el cuerpo de plantilla."""
    try:
        from app.agentes import redactar_allianz
        return redactar_allianz(ctx, mensaje_allianz=(correo.cuerpo_texto or "")) or {}
    except Exception:  # noqa: BLE001
        return {}


def _msg(tipo_accion: str, canal: str, rol: str, destinatario, ctx: dict, numero=None) -> Optional[dict]:
    # `numero` = teléfono para WATI (Fase F). Si viene, el despacho rutea al WhatsApp real;
    # si no, cae a `destinatario` (y si es un email → pendiente_wati).
    # None = no hay nada concreto que decirle (cliente): no se encola ningún mensaje de relleno.
    texto = resumen.generar(rol, ctx)
    if not texto:
        return None
    return {"tipo_accion": tipo_accion, "canal": canal, "rol": rol, "destinatario": destinatario,
            "numero": numero, "mensaje": texto}


def _cierre_cliente(ctx: dict) -> str:
    nombre = (ctx.get("cliente_nombre") or "").split()[0] if ctx.get("cliente_nombre") else None
    hola = f"Hola {nombre}! " if nombre else "Hola! "
    return (f"{hola}Buenas noticias: Allianz confirmó que tu trámite quedó resuelto, así que "
            f"cerramos el ticket. Cualquier cosa, quedamos a tu disposición. 💛")


def _cierre_asesor(ctx: dict) -> str:
    return (f"Ticket {ctx.get('nro_ticket') or '—'} resuelto: Allianz confirmó la gestión, "
            f"lo cerramos.")


def _plan_tramite(repo: Repositorio, ticket_id: int, ctx: dict, correo: Correo,
                  cliente_dest, asesor_dest) -> list[dict]:
    """Rutea una consulta de trámite según el catálogo de Ceci:
      - CLIENTE_PORTAL → le mandamos las instrucciones a quien preguntó (email_cliente).
      - NOSOTROS_MAIL  → lo gestionamos por mail (canal email → Allianz) + aviso al cliente.
    Si no se reconoce el trámite, queda para revisión de Ceci (canal interno)."""
    tramite = identificar_tramite(correo)
    # A quién le respondemos: quien escribió; si no, el cliente/asesor del ticket.
    destino = correo.remitente or cliente_dest or asesor_dest
    nombre = (ctx.get("cliente_nombre") or "").split()[0] if ctx.get("cliente_nombre") else None

    if tramite is None:
        return _persistir(repo, ticket_id, [{
            "tipo_accion": "consulta_general", "canal": "wati", "rol": "ceci", "destinatario": None,
            "mensaje": f"Consulta de proceso sin trámite reconocido → revisar. Asunto: {correo.asunto}"}])

    if tramite.ruta != Ruta.NOSOTROS_MAIL:  # portal, o lo pide el cliente por correo: instrucciones
        return _persistir(repo, ticket_id, [{
            "tipo_accion": "instruir_tramite", "canal": "email_cliente", "rol": "cliente",
            "destinatario": destino, "asunto": f"Cómo hacer: {tramite.nombre}",
            "mensaje": instrucciones_cliente(tramite, nombre, ctx.get("poliza"), ctx.get("cliente_nombre"),
                                             "".join(ch for ch in str(ctx.get("poliza") or "").upper()
                                                     if ch.isalnum())[:4])}])

    # NOSOTROS_MAIL: lo hacemos nosotros por correo (a Allianz) + le avisamos al cliente.
    hola = f"Hola {nombre}! " if nombre else "Hola! "
    orq = _orquestar_allianz({**ctx, "tramite": tramite.nombre}, correo)  # cuerpo asertivo si hay LLM
    plan = [
        {"tipo_accion": "gestionar_tramite", "canal": "email", "rol": "allianz", "destinatario": None,
         "mensaje": f"Solicitud de trámite: {tramite.nombre}"
                    + (f" · póliza {ctx.get('poliza')}" if ctx.get("poliza") else "")
                    + (f" · cliente {ctx.get('cliente_nombre')}" if ctx.get("cliente_nombre") else ""),
         "cuerpo": orq.get("cuerpo_allianz"), "nota_asertividad": orq.get("nota_asertividad")},
        {"tipo_accion": "avisar_cliente", "canal": "email_cliente", "rol": "cliente",
         "destinatario": destino, "asunto": f"Estamos gestionando: {tramite.nombre}",
         "mensaje": f"{hola}Recibimos tu solicitud de «{tramite.nombre}». Este trámite lo "
                    f"gestionamos nosotros directamente con Allianz y te mantenemos al tanto. 💛"},
    ]
    return _persistir(repo, ticket_id, plan)


def _persistir(repo: Repositorio, ticket_id: int, plan: list[Optional[dict]]) -> list[dict]:
    plan = [a for a in plan if a]
    for a in plan:
        repo.crear_accion(ticket_id, a["tipo_accion"], a["canal"],
                          {"rol": a.get("rol"), "destinatario": a.get("destinatario"),
                           "numero": a.get("numero"), "para": a.get("para"), "mensaje": a.get("mensaje"),
                           "asunto": a.get("asunto"), "cuerpo": a.get("cuerpo"),
                           "nota_asertividad": a.get("nota_asertividad")},
                          a.get("programada_para"))
    return plan


def _lo_maneja_motor_etapas(t: dict) -> bool:
    """Con MOTOR_ETAPAS, los tickets que ya tienen etapa los recuerda/escala `recordatorios.py`:
    la reactivación diaria y el SLA viejo no los tocan (ensuciaban el panel con duplicados)."""
    return bool(config.MOTOR_ETAPAS and t.get("etapa"))


def _fecha(v) -> Optional[datetime]:
    """Fecha de la base (datetime en PG, texto en SQLite) con zona, o None."""
    try:
        ts = v if isinstance(v, datetime) else datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def es_nota_vigente(accion: dict, ticket: dict) -> bool:
    """Una nota interna creada desde la última novedad del ticket: sigue valiendo (el panel la muestra y no se
    crea otra igual). Con una novedad nueva, caduca."""
    if accion.get("tipo_accion") not in NOTAS_INTERNAS:
        return False
    creada, ultima = _fecha(accion.get("created_at")), _fecha(ticket.get("ultima_actividad"))
    return creada is None or ultima is None or creada >= ultima


# Etapas en las que el ticket ya terminó (aunque el estado viejo no se haya movido): no se reactiva.
_ETAPAS_TERMINADAS = ("atendida", "poliza_emitida", "rechazado", "declinado", "cerrado_inactividad")


def _ya_terminado(t: dict) -> bool:
    if (t.get("etapa") or "") in _ETAPAS_TERMINADAS:
        return True
    # Capacitaciones y avisos al equipo: no tienen nada que reactivar.
    return avisos_equipo.clasificar(t.get("asunto_hilo") or t.get("titulo_hilo")) is not None


def texto_reactivacion(repo: Repositorio, t: dict, dias: int) -> str:
    """La nota de seguimiento dice DE QUÉ se trata (Ceci: antes decía solo "sin novedades hace 3+ días"):
    n° de ticket, cliente, asunto, póliza, a quién se espera y lo último que pasó en el hilo."""
    from .mensajes_etapa import _asunto

    asunto = _asunto(t.get("asunto_hilo") or t.get("titulo_hilo")) or ""
    partes = [f"Ticket {t.get('nro_ticket') or '—'}"]
    if t.get("cliente_nombre"):
        partes.append(str(t["cliente_nombre"]))
    if asunto:
        partes.append(f"asunto: {asunto}")
    if t.get("poliza"):
        partes.append(f"póliza {t['poliza']}")
    espera = {"esperando_allianz": "esperamos respuesta de Allianz", "esperando_cliente": "esperamos al cliente"}.get(
        t.get("estado") or "", "")
    cabeza = " · ".join(partes) + f": sin novedades hace {dias}+ días" + (f"; {espera}" if espera else "") + "."
    try:
        ultimo = [e for e in (repo.listar_eventos(t["id"]) or []) if e.get("resumen")][-1]["resumen"]
        cabeza += f" Lo último: {str(ultimo)[:160]}"
    except Exception:  # noqa: BLE001
        pass
    return cabeza + " Hay que reactivarlo."


def escanear_inactividad(repo: Repositorio, dias: int = 3) -> list[dict]:
    """M7: tickets sin actividad hace > `dias` y no resueltos → una nota interna para el panel, UNA por cada
    período sin novedades. Devuelve las acciones encoladas. (No envía nada.)"""
    encoladas = []
    umbral = datetime.now(timezone.utc) - timedelta(days=dias)
    for t in repo.listar_tickets(limite=500, cobranza=False):
        estado = (t.get("estado") or "")
        if estado in ("resuelto",) or _lo_maneja_motor_etapas(t) or _ya_terminado(t):
            continue
        ts = _fecha(t.get("ultima_actividad"))
        if ts and ts < umbral:
            # Cuenta también la ya despachada ('omitida'): sin eso se creaba una por día (342 en 22 tickets).
            if any(a.get("tipo_accion") == "reactivacion" and es_nota_vigente(a, t)
                   for a in repo.listar_acciones(ticket_id=t["id"])):
                continue
            aid = repo.crear_accion(t["id"], "reactivacion", "interno",
                                    {"rol": "seguimiento",
                                     "mensaje": texto_reactivacion(repo, t, dias)})
            encoladas.append({"ticket_id": t["id"], "accion_id": aid, "rol": "seguimiento"})
    return encoladas


def escanear_vencimientos(repo: Repositorio, ahora: datetime | None = None,
                          umbral_horas: int | None = None) -> list[dict]:
    """SLA (Fase C): tickets con `vence_en` próximo o vencido → encola un recordatorio (una vez)
    al asesor y, si ya venció, marca el ticket `por_cerrar`. No envía nada (lo hace el despacho)."""
    ahora = ahora or datetime.now(timezone.utc)
    umbral = timedelta(hours=umbral_horas if umbral_horas is not None else config.SLA_AVISO_HORAS)
    encoladas = []
    for t in repo.listar_tickets(limite=500, cobranza=False):
        if (t.get("estado") or "") in ("resuelto",) or _lo_maneja_motor_etapas(t):
            continue
        v = t.get("vence_en")
        if not v:
            continue
        try:
            vd = v if isinstance(v, datetime) else datetime.fromisoformat(str(v).replace("Z", "+00:00"))
            if vd.tzinfo is None:
                vd = vd.replace(tzinfo=timezone.utc)
        except Exception:  # noqa: BLE001
            continue
        falta = vd - ahora
        if falta > umbral:
            continue  # todavía lejos del vencimiento
        vencido = falta.total_seconds() <= 0
        # Aunque ya hayamos mandado el aviso previo (-24h), al vencer el ticket sí debe pasar a `por_cerrar`.
        if vencido and t.get("estado") != "por_cerrar":
            repo.actualizar_ticket(t["id"], estado="por_cerrar")
        # Dedup (bug fix): antes solo miraba estado='sugerida', pero la acción pasa a
        # 'pendiente_wati' tras el despacho → se apilaba uno por ciclo. Ahora dedup por
        # cualquier recordatorio_sla del ticket, también el ya enviado, fallido o descartado: sin eso, con el
        # envío real prendido salía uno en cada ciclo.
        if any(a.get("tipo_accion") == "recordatorio_sla" and a.get("estado") != "omitida"
               for a in repo.listar_acciones(ticket_id=t["id"])):
            continue
        etiqueta = "VENCIÓ" if vencido else f"vence en ~{int(falta.total_seconds() // 3600)}h"
        aid = repo.crear_accion(
            t["id"], "recordatorio_sla", "wati",
            {"rol": "asesor", "numero": t.get("telefono_asesor"),
             "mensaje": f"Ticket {t.get('nro_ticket') or '—'} {etiqueta}: responder en el hilo "
                        f"antes de que Allianz lo cierre por inactividad."})
        encoladas.append({"ticket_id": t["id"], "accion_id": aid, "vencido": vencido})
    return encoladas
