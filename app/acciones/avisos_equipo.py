"""Correos de Allianz que NO son un trámite de un cliente y van al equipo administrativo (pedido de Ceci,
revisión de las calificaciones de diciembre).

  - capacitación / presentación / webinar → Anayansi, Yanelli, Jimena, José y Ceci. Sin recordatorios ni
    seguimiento: no hay cliente ni asesor a quien avisar (antes salía "Allianz necesita un dato/documento"
    a un cliente que no existe, más un recordatorio).
  - curso / acceso a RPG → Jimena.
  - "te agregamos como observador" → solo Ceci (es para ella; no hay nada que pedirle al cliente).
  - prórroga (en el asunto) y alta de asesor → Yanelli.
  - cambio de agente y DAF → Ceci y José; devolución / aclaración de pagos → Ceci. Un solo aviso con lo que dice el
    correo, sin recordatorios: una vez confirmado no hay seguimiento (Ceci, 04-06/12).
  - prórroga mencionada en el cuerpo de un ticket de Allianz → además del asesor y el cliente, Yanelli.

Los números salen de EQUIPO_ADMIN_WHATSAPP (JSON) y CECI_WHATSAPP. A quien le falta el número se le encola igual
el aviso sin número: el despacho lo deja 'pendiente_wati' y se ve en el panel (nunca se manda a un número inventado).
"""
from __future__ import annotations

import json
import re
import unicodedata
from typing import Optional

from app import config
from app.agentes import guardarrailes

CAPACITACION = "capacitacion"
CURSO = "curso"
OBSERVADOR = "observador"
PRORROGA = "prorroga"
CAMBIO_AGENTE = "cambio_agente"
ALTA_ASESOR = "alta_asesor"
DAF = "daf"
PAGOS = "pagos"

EQUIPO_CAPACITACION = ("anayansi", "yanelli", "jimena", "jose")

_PREFIJOS = r"^(?:(?:re|rv|fw|fwd|tr)\s*:\s*|\[ext\]\s*)*"
_RE_CAPACITACION = re.compile(
    _PREFIJOS + r"(?:capacitaci[oó]n|presentaci[oó]n|webinar|sesi[oó]n\s+de\s+capacitaci[oó]n|"
    r"invitaci[oó]n\s+(?:a|al)\s+(?:la\s+|el\s+)?(?:sesi[oó]n|capacitaci[oó]n|webinar))", re.I)
_RE_CURSO = re.compile(r"acceso\s+a\s+rpg|\bcursos?\b", re.I)
_RE_OBSERVADOR = re.compile(r"como\s+observador|observador\s+en\s+la\s+solicitud", re.I)
_RE_PRORROGA = re.compile(r"pr[oó]rroga", re.I)
_RE_CAMBIO_AGENTE = re.compile(r"cambio\s+(?:de\s+)?agente|endoso\s+cambio", re.I)
_RE_ALTA_ASESOR = re.compile(r"alta\s+(?:de\s+)?(?:asesor|agente)", re.I)
_RE_DAF = re.compile(r"\bdaf\b|actualizaci[oó]n\s+rc\b", re.I)
_RE_PAGOS = re.compile(r"devoluci[oó]n\s+de\s+pago|aclaraci[oó]n\s+de\s+pagos?", re.I)

# tipo → (a quién, cómo se llama en el aviso). Ceci va por CECI_WHATSAPP; el resto por EQUIPO_ADMIN_WHATSAPP.
DESTINOS = {
    CAPACITACION: ((*EQUIPO_CAPACITACION, "ceci"), "información de capacitación"),
    CURSO: (("jimena",), "cursos"),
    OBSERVADOR: (("ceci",), "observador"),
    CAMBIO_AGENTE: (("ceci", "jose"), "cambio de agente"),
    PRORROGA: (("yanelli",), "prórroga"),
    ALTA_ASESOR: (("yanelli",), "alta de asesor"),
    DAF: (("ceci", "jose"), "DAF / actualización de agente"),
    PAGOS: (("ceci",), "pagos"),
}


def clasificar(asunto: Optional[str], cuerpo: Optional[str] = None) -> Optional[str]:
    """Tipo de correo del equipo (ver DESTINOS) o None. Solo por el asunto (y el cuerpo para observador):
    un trámite de cliente que mencione 'curso' en el cuerpo no se desvía."""
    a = (asunto or "").strip()
    if _RE_CAPACITACION.search(a):
        return CAPACITACION
    if _RE_CURSO.search(a):
        return CURSO
    if _RE_OBSERVADOR.search(a) or _RE_OBSERVADOR.search((cuerpo or "")[:600]):
        return OBSERVADOR
    # Correos administrativos directos (no son el trámite de un cliente): solo por el asunto.
    if _RE_CAMBIO_AGENTE.search(a):
        return CAMBIO_AGENTE
    if _RE_PRORROGA.search(a):
        return PRORROGA
    if _RE_ALTA_ASESOR.search(a):
        return ALTA_ASESOR
    if _RE_DAF.search(a):
        return DAF
    if _RE_PAGOS.search(a):
        return PAGOS
    return None


def hay_prorroga(asunto: Optional[str], cuerpo: Optional[str] = None) -> bool:
    return bool(_RE_PRORROGA.search(asunto or "") or _RE_PRORROGA.search((cuerpo or "")[:1500]))


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower().strip()


def numeros_equipo() -> dict[str, str]:
    """{'yanelli': '+52…', …} desde EQUIPO_ADMIN_WHATSAPP. JSON roto o vacío → {}."""
    try:
        d = json.loads(config.EQUIPO_ADMIN_WHATSAPP) if config.EQUIPO_ADMIN_WHATSAPP else {}
    except ValueError:
        return {}
    return {_norm(k): str(v).strip() for k, v in d.items() if isinstance(d, dict) and str(v).strip()}


def _aviso(para: str, mensaje: str, tipo_accion: str = "avisar_equipo") -> dict:
    if para == "ceci":
        return {"tipo_accion": "avisar_ceci", "canal": "wati", "rol": "ceci", "destinatario": None,
                "para": "Ceci", "mensaje": mensaje}
    return {"tipo_accion": tipo_accion, "canal": "wati", "rol": "equipo", "destinatario": None,
            "numero": numeros_equipo().get(para), "para": para.capitalize(), "mensaje": mensaje}


def _asunto_limpio(asunto: Optional[str]) -> str:
    return re.sub(_PREFIJOS, "", asunto or "", flags=re.I).strip()[:200]


def aviso_equipo(tipo: str, asunto: Optional[str], cuerpo: Optional[str], nro_ticket=None) -> list[dict]:
    """Las acciones a encolar para un correo del equipo (capacitación, curso u observador)."""
    asu = _asunto_limpio(asunto)
    detalle = guardarrailes.limpiar_mensaje_allianz(cuerpo, limite=400)
    if tipo == CAPACITACION:
        msg = f"Allianz envió información de capacitación: «{asu}»." + (f" {detalle}" if detalle else "")
        return [_aviso(p, msg) for p in (*EQUIPO_CAPACITACION, "ceci")]
    if tipo == CURSO:
        msg = f"Allianz escribió sobre cursos: «{asu}»." + (f" {detalle}" if detalle else "")
        return [_aviso("jimena", msg)]
    if tipo == OBSERVADOR:
        sol = f" {nro_ticket}" if nro_ticket else ""
        return [_aviso("ceci", f"Allianz te agregó como observador en la solicitud{sol}: «{asu}».")]
    if tipo in DESTINOS:
        paras, nombre = DESTINOS[tipo]
        sol = f"Ticket {nro_ticket}: " if nro_ticket else ""
        msg = f"{sol}Correo de {nombre}: «{asu}»." + (f" Se menciona que: {detalle}" if detalle else "")
        return [_aviso(p, msg) for p in paras]
    return []


def aviso_prorroga(asunto: Optional[str], nro_ticket=None) -> list[dict]:
    """Prórroga: Yanelli se entera (el asesor y el cliente los avisa el motor de siempre)."""
    return [_aviso("yanelli", f"Ticket {nro_ticket or '—'}: Allianz habla de una prórroga: «{_asunto_limpio(asunto)}». "
                              f"Revisa el detalle en el panel.")]
