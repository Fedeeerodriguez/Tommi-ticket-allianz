"""Cruce con Notion (M6): dada la póliza (o el correo del cliente) de un ticket, resuelve
asesor, DAF, cliente y producto contra la base EMISIONES real de Tommy.

Cliente HTTP mínimo con urllib (stdlib) → sin dependencias nuevas. Reusa NOTION_TOKEN y
los NOTION_DB_* del backend principal. Reglas de negocio confirmadas:
  - `Correo Asesor` = el asesor ante el CLIENTE.
  - `Asesor DAF`    = el asesor ante ALLIANZ (el DAF).
"""
from __future__ import annotations

import json
import logging
import urllib.request

from app import config

log = logging.getLogger(__name__)

_API = "https://api.notion.com/v1"


def _headers() -> dict:
    return {
        "Authorization": f"Bearer {config.NOTION_TOKEN}",
        "Content-Type": "application/json",
        "Notion-Version": "2022-06-28",
    }


def _query(db_id: str, filt: dict, page_size: int = 1) -> list[dict]:
    if not (config.NOTION_TOKEN and db_id):
        return []
    payload = {"page_size": page_size}
    if filt:
        payload["filter"] = filt
    req = urllib.request.Request(f"{_API}/databases/{db_id}/query",
                                 data=json.dumps(payload).encode(), method="POST", headers=_headers())
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r).get("results", [])
    except Exception as ex:  # noqa: BLE001
        log.warning("Notion query falló (db=%s): %s", db_id[:8], ex)
        return []


# ---------- lectura de propiedades ----------
def _texto(prop: dict | None) -> str | None:
    if not prop:
        return None
    t = prop.get("type")
    v = prop.get(t)
    if t in ("title", "rich_text"):
        return "".join(x.get("plain_text", "") for x in (v or [])) or None
    if t in ("select", "status"):
        return v.get("name") if v else None
    if t == "email":
        return v
    if t == "number":
        return v
    return None


def _persona(prop: dict | None) -> tuple[str | None, str | None]:
    """Devuelve (nombre, email) del primer 'people' de una prop people o rollup-people."""
    if not prop:
        return None, None
    t = prop.get("type")
    gente = []
    if t == "people":
        gente = prop.get("people") or []
    elif t == "rollup":
        for item in (prop.get("rollup", {}).get("array") or []):
            if item.get("type") == "people":
                gente = item.get("people") or []
                break
    if not gente:
        return None, None
    p0 = gente[0]
    email = (p0.get("person") or {}).get("email")
    return p0.get("name"), email


def _extraer_emision(page: dict) -> dict:
    props = page.get("properties", {})
    asesor_nombre, asesor_email_people = _persona(props.get("Asesor"))
    daf_nombre, _ = _persona(props.get("Asesor DAF"))
    lider_nombre, _ = _persona(props.get("Líder"))
    return {
        "found": True,
        "fuente": "emisiones",
        "emision_id": page.get("id"),
        "poliza": _texto(props.get("Número de Póliza")),
        "cliente_nombre": _texto(props.get("Nombre Cliente")),
        "cliente_correo": _texto(props.get("Correo Cliente")),
        "telefono_cliente": _texto(props.get("Teléfono Cliente")),
        "asesor_correo": _texto(props.get("Correo Asesor")) or asesor_email_people,
        "asesor_nombre": asesor_nombre,
        "daf_nombre": daf_nombre,          # `Asesor DAF` = asesor ante Allianz
        "lider_nombre": lider_nombre,
        "producto": _texto(props.get("Producto (nombre)")),
        "estado_poliza": _texto(props.get("Estado")),
    }


def _misma_solicitud(a, b) -> bool:
    da, db = ("".join(ch for ch in str(x or "") if ch.isdigit()) for x in (a, b))
    return bool(da) and da == db


def enriquecer(entidades: dict) -> dict:
    """Cruce con Notion, pero la PÓLIZA sale solo del correo (Fede, 01/12).

    Buscando por correo, Notion devuelve *una* póliza de esa persona, no la de este correo: un Gmail que
    recibe los correos de Allianz de otros casos y además tiene su propia póliza (VIPP-96269) se la ponía a
    todos. Solo se acepta la póliza de Notion si es la misma que trae el correo (Notion la deja con su
    formato) o si el cruce fue por el mismo n° de solicitud del correo (los avisos de emisión)."""
    datos = _buscar(entidades)
    if datos.get("poliza"):
        de_poliza = entidades.get("poliza") and _misma_poliza(entidades["poliza"], datos["poliza"])
        de_solicitud = (entidades.get("nro_solicitud") not in (None, "")
                        and _misma_solicitud(entidades["nro_solicitud"], datos.get("nro_solicitud")))
        if not (de_poliza or de_solicitud):
            log.info("Notion: descarto la póliza %s (el cruce fue por correo, no es la de este correo)",
                     datos["poliza"])
            datos = {**datos, "poliza": None}
    return datos


def _misma_poliza(a, b) -> bool:
    from app.rieles.notion import misma_poliza
    return misma_poliza(a, b)


def _buscar(entidades: dict) -> dict:
    """Cruza la base Emisiones por póliza (preferido) → nº de solicitud → correo del cliente.

    Usa los **rieles de Notion** (Fase F): autodescubren la base y mapean los campos por nombre
    aproximado, así que sobrevive a renombres de columnas. Devuelve los datos de contacto de
    cliente y asesor —incluye **teléfonos** para el ruteo por WATI—. {} si no hay Notion o no
    encuentra. Ante cualquier problema del riel, cae al cruce literal histórico (defensivo)."""
    if not config.hay_notion():
        return {}
    try:
        from app.rieles import resolver_emision
        datos = resolver_emision(poliza=entidades.get("poliza"),
                                 nro_solicitud=entidades.get("nro_solicitud"),
                                 cliente_correo=entidades.get("cliente_correo"))
        if datos:
            return datos
    except Exception as ex:  # noqa: BLE001
        log.warning("rieles Notion fallaron, uso cruce literal: %s", ex)

    # Fallback literal (por si los rieles no mapearon algo): nombres fijos históricos.
    poliza = entidades.get("poliza")
    cliente_correo = entidades.get("cliente_correo")
    if poliza:
        res = _query(config.NOTION_DB_EMISIONES,
                     {"property": "Número de Póliza", "rich_text": {"contains": poliza}})
        if res:
            return _extraer_emision(res[0])
    if cliente_correo:
        res = _query(config.NOTION_DB_EMISIONES,
                     {"property": "Correo Cliente", "rich_text": {"contains": cliente_correo}})
        if res:
            return _extraer_emision(res[0])
    return {}
