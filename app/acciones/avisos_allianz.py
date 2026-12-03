"""Avisos automáticos de Allianz que se descartaban como publicidad (traen List-Unsubscribe) y hay que seguir.

  - "Allianz México lo agregó como observador a la solicitud N": hay una solicitud que no abrimos nosotros y cuyos
    avisos empiezan a llegar acá. Queda un ticket con ese número, sin avisarle a nadie; los correos siguientes de
    la solicitud entran a ese ticket y lo completan. Si ya lo teníamos, solo se anota.
  - "Notificacion Proceso de CANCELACION. Agente N : X": Allianz anuló pólizas en su proceso automático. Un ticket
    delicado por póliza, con aviso a Ceci y al asesor. Al cliente no se le escribe (Ceci, 17/11).
"""
from __future__ import annotations

import html
import re
from typing import Optional

from app import config
from app.acciones.mensajes_etapa import contexto, link_panel
from app.acciones.motor_etapas import _encolar
from app.clasificador.allianz import es_correo_allianz, nfc
from app.clasificador.etapas import PRODUCTOS
from app.db.repo import Repositorio
from app.enriquecimiento.identificar import Buscador, identificar
from app.models import Correo

OBSERVADOR = "observador"
CANCELACION = "cancelacion"
ETAPA_CANCELADA = "poliza_cancelada"

# Desde el principio del asunto: una respuesta o un reenvío ("RE: …") lo escribió una persona.
_RE_OBSERVADOR = re.compile(r"\s*Allianz\s+M[eé]xico\s+lo\s+agreg[oó]\s+como\s+observador\s+a\s+la\s+solicitud\s+(\d{4,})", re.I)
_RE_CANCELACION = re.compile(r"\s*Notificaci[oó]n\s+Proceso\s+de\s+CANCELACI[OÓ]N\b(?:.*?Agente\s+\d+\s*:\s*(.+?)\s*(?:/\s*Fecha|$))?", re.I | re.S)
_FECHA = r"\d{2}/\d{2}/\d{4}"
# Fila de la tabla: fecha | VIPP - 143753-0 (ANU) | CONTRATANTE | 31/08/2026 al 31/08/2027 | conducto
_RE_FILA = re.compile(rf"({_FECHA})[\s|]+([A-Z][A-Z0-9]{{2,4}})\s*-\s*(\d{{3,}})(?:-\d+)?\s*(?:\([A-Z]+\))?[\s|]+"
                      rf"([^|\d]+?)[\s|]+{_FECHA}\s+al\s+{_FECHA}")


def detectar(correo: Correo) -> Optional[dict]:
    """{'tipo': 'observador', 'nro_ticket'} | {'tipo': 'cancelacion', 'agente', 'polizas': [...]} | None."""
    if not es_correo_allianz(correo.remitente or ""):
        return None
    asunto = nfc(correo.asunto)
    m = _RE_OBSERVADOR.match(asunto)
    if m:
        return {"tipo": OBSERVADOR, "nro_ticket": m.group(1)}
    m = _RE_CANCELACION.match(asunto)
    if m:
        return {"tipo": CANCELACION, "agente": (m.group(1) or "").strip() or None,
                "polizas": _polizas(correo.cuerpo_texto)}
    return None


def _polizas(cuerpo: Optional[str]) -> list[dict]:
    texto = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "|", nfc(cuerpo))))
    vistas: dict[str, dict] = {}
    for fecha, pref, num, nombre in _RE_FILA.findall(texto):
        pol = f"{pref}-{num}"
        vistas.setdefault(pol, {"poliza": pol, "producto": pref, "fecha": fecha, "contratante": nombre.strip()})
    return list(vistas.values())


def activo() -> bool:
    return bool(config.MOTOR_ETAPAS)


def procesar(repo: Repositorio, correo_id: Optional[int], asunto: str, d: dict,
             buscar: Optional[Buscador] = None) -> dict:
    if d["tipo"] == OBSERVADOR:
        return _observador(repo, correo_id, asunto, d["nro_ticket"])
    filas = d["polizas"] or [{}]   # sin filas legibles igual se le avisa a Ceci: no se pierde
    res = [_cancelada(repo, correo_id, asunto, d.get("agente"), f, buscar) for f in filas]
    hechas = [r for r in res if r]
    return {"ticket_id": hechas[0]["ticket_id"] if hechas else None,
            "plan": [a for r in hechas for a in r["plan"]], "tickets": [r["ticket_id"] for r in hechas]}


# ─────────────────────────── observador ───────────────────────────
def clave_observador(ticket_id) -> str:
    return f"observador:{ticket_id}"


def _observador(repo: Repositorio, correo_id: Optional[int], asunto: str, nro: str) -> dict:
    ticket = repo.buscar_ticket(nro, None, None)
    if ticket:
        tid = ticket["id"]
    else:
        # Sin hilo, título ni vencimiento: los pone el primer correo de la solicitud.
        tid = repo.crear_ticket({"nro_ticket": nro, "estado": "esperando_allianz", "abierto_por": "allianz"})
        repo.guardar_valor(clave_observador(tid), "1")
    if correo_id:
        repo.vincular_correo(correo_id, tid)
    repo.agregar_evento(tid, correo_id, "observador", asunto[:200])
    return {"ticket_id": tid, "plan": []}


def liberar_numero(repo: Repositorio, ticket: dict) -> bool:
    """¿El ticket es solo el que dejó el aviso de observador? Entonces el acuse de un trámite que abrimos desde el
    panel puede quedarse con su número (si no, ese trámite nunca lo recibiría)."""
    return not ticket.get("etapa") and not ticket.get("asunto_hilo") and bool(repo.leer_valor(clave_observador(ticket["id"])))


def cerrar_provisorio(repo: Repositorio, ticket: dict, tramite_id: int) -> None:
    repo.actualizar_ticket(ticket["id"], nro_ticket=None, estado="resuelto")
    repo.agregar_evento(ticket["id"], None, "observador", f"La solicitud es del ticket {tramite_id}: sigue ahí.")


# ─────────────────────────── póliza cancelada ───────────────────────────
def _cancelada(repo: Repositorio, correo_id: Optional[int], asunto: str, agente: Optional[str], f: dict,
               buscar: Optional[Buscador]) -> Optional[dict]:
    from app.tickets.engine import clave_cancelacion
    poliza = f.get("poliza")
    clave = f"poliza_cancelada:{poliza}:{f.get('fecha')}"
    if poliza and repo.leer_valor(clave):   # el mismo aviso, repetido
        return None
    ident = identificar(poliza=poliza, buscar=buscar) if poliza else None
    ok = bool(ident and ident.ok)
    datos = ident.datos if ok else {}
    campos = {"estado": "escalado_ceci", "delicado": True, "abierto_por": "allianz", "poliza": poliza,
              "producto": f.get("producto"), "cliente_nombre": datos.get("cliente_nombre") or f.get("contratante"),
              "titulo_hilo": f"Póliza cancelada por Allianz{' · ' + poliza if poliza else ''}"}
    if ok:
        campos.update({k: datos.get(k) for k in ("cliente_correo", "telefono_cliente", "asesor_correo", "telefono_asesor")},
                      identificado_por=ident.via)
    tid = repo.crear_ticket({k: v for k, v in campos.items() if v is not None})
    repo.guardar_valor(clave_cancelacion(tid), "1")
    if poliza:
        repo.guardar_valor(clave, str(tid))
    if correo_id:
        repo.vincular_correo(correo_id, tid)
    ctx = contexto({"poliza": poliza, "producto": f.get("producto"), "cliente_nombre": f.get("contratante")}, {}, datos)
    plan_nombre = PRODUCTOS.get(f.get("producto"), (None, f.get("producto") or "—"))[1]
    params = {"ticket": "Cancelación", "tramite": f"{plan_nombre} · Póliza cancelada", "cliente": ctx["cliente"],
              "etapa": "Póliza cancelada", "nombre": ctx["nombre"], "poliza": poliza or "—"}
    plan, omitidos = [], []
    if not poliza:
        texto = "Allianz avisó que canceló pólizas en su proceso automático, pero no pude leer cuáles: abre el correo."
    else:
        texto = (f"Póliza cancelada · {ctx['cliente']} · {plan_nombre} (póliza {poliza}): Allianz la anuló en su "
                 f"proceso de cancelación automática del {f['fecha']}.")
        if not ok:
            omitidos.append(f"No pude identificar la póliza en Notion ({ident.motivo}): no se le avisó al asesor.")
        elif not datos.get("telefono_asesor"):
            omitidos.append("Falta el teléfono del asesor en Notion: no se le avisó.")
        else:
            a = _encolar(repo, tid, "asesor", texto + " Contacta al cliente para ver si quiere recuperarla.",
                         ETAPA_CANCELADA, 1, str(datos["telefono_asesor"]), correo_id, params)
            if a:
                plan.append(a)
    if agente and not ok:
        texto += f" Agente en Allianz: {agente.title()}."
    lineas = [texto, *[f"⚠️ {o}" for o in omitidos]]
    if link_panel(tid):
        lineas.append(f"Panel: {link_panel(tid)}")
    a = _encolar(repo, tid, "ceci", "\n".join(lineas), ETAPA_CANCELADA, 1, None, correo_id, params)
    if a:
        plan.append(a)
    repo.agregar_evento(tid, correo_id, "cancelacion",
                        f"{asunto[:120]} · avisos: {', '.join(x['rol'] for x in plan) or 'ninguno'}"[:200])
    return {"ticket_id": tid, "plan": plan}
