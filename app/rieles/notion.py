"""Rieles de Notion (Fase F): autodescubren las bases y MAPEAN los campos necesarios por
nombre aproximado, para no hardcodear nombres de columnas ni IDs.

Motivación: la base **Emisiones** de Babilonia tiene ~100 columnas y las renombran seguido.
En vez de clavar `props["Correo Cliente"]`, el riel:
  1. Descubre el ID de la base (de `NOTION_DB_*`; si falta, la busca por título con /search).
  2. Lee el esquema y **mapea cada campo lógico** (poliza, cliente_correo, asesor_telefono…)
     al nombre real de la propiedad, comparando **sin acentos y case-insensitive** por una
     lista de alias. Si mañana renombran "Correo Cliente" → "Email del Cliente", el riel lo
     reencuentra por alias sin tocar código.
  3. Extrae el valor sin importar el tipo (rich_text, number, select, people, rollup con
     teléfono/persona, formula, email, phone_number).

Solo LECTURA. urllib de la stdlib (sin dependencias nuevas). Cachea esquema y mapeo en memoria.
"""
from __future__ import annotations

import json
import logging
import unicodedata
import urllib.request

from app import config
from app.rieles import espejo as _esp

log = logging.getLogger(__name__)

_API = "https://api.notion.com/v1"


# ───────────────────────── HTTP mínimo ─────────────────────────
def _headers() -> dict:
    return {
        "Authorization": f"Bearer {config.NOTION_TOKEN}",
        "Content-Type": "application/json",
        "Notion-Version": "2022-06-28",
    }


def _get(url: str) -> dict:
    try:
        req = urllib.request.Request(url, headers=_headers())
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except Exception as ex:  # noqa: BLE001
        log.warning("Notion GET falló (%s): %s", url[-24:], ex)
        return {}


def _post(url: str, body: dict) -> dict:
    try:
        req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                     method="POST", headers=_headers())
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except Exception as ex:  # noqa: BLE001
        log.warning("Notion POST falló (%s): %s", url[-24:], ex)
        return {}


def _norm(s: str) -> str:
    """minúsculas, sin acentos, espacios colapsados → para comparar nombres de columnas."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(s.lower().split())


# ───────────────────── descubrimiento de la base ─────────────────────
# Alias de título por base lógica (para /search cuando no hay ID en config).
_DB_ALIASES = {
    "emisiones": ("emisiones", "emision"),
    "asesores": ("asesores", "asesor"),
    "clientes": ("clientes", "cliente"),
    "tickets_allianz": ("tickets allianz", "tickets"),
    "daf": ("daf",),
    "cobranzas": ("cobranzas", "cobranza"),
}
_CONFIG_ATTR = {
    "emisiones": "NOTION_DB_EMISIONES", "asesores": "NOTION_DB_ASESORES",
    "clientes": "NOTION_DB_CLIENTES", "tickets_allianz": "NOTION_DB_TICKETS_ALLIANZ",
    "daf": "NOTION_DB_DAF", "cobranzas": "NOTION_DB_COBRANZAS",
}
_cache_db: dict[str, str] = {}


def _buscar_db_por_titulo(aliases: tuple[str, ...]) -> str:
    data = _post(f"{_API}/search", {"filter": {"value": "database", "property": "object"},
                                    "page_size": 100})
    for r in data.get("results", []):
        if r.get("object") != "database":
            continue
        titulo = _norm("".join(t.get("plain_text", "") for t in r.get("title", [])))
        if any(_norm(a) in titulo for a in aliases):
            return r.get("id", "")
    return ""


def descubrir_db(clave: str) -> str:
    """ID de una base lógica: primero de config (NOTION_DB_*), si no está la busca por título."""
    if clave in _cache_db:
        return _cache_db[clave]
    dbid = getattr(config, _CONFIG_ATTR.get(clave, ""), "") or ""
    if not dbid and config.NOTION_TOKEN:
        dbid = _buscar_db_por_titulo(_DB_ALIASES.get(clave, (clave,)))
    _cache_db[clave] = dbid
    return dbid


# ───────────────────── esquema + mapeo de campos ─────────────────────
_cache_schema: dict[str, dict] = {}
_cache_map: dict[tuple, dict] = {}


def esquema(db_id: str) -> dict:
    if not db_id:
        return {}
    if db_id not in _cache_schema:
        # Con el espejo no hace falta preguntarle a Notion cómo se llaman y de qué tipo son las columnas.
        desde_espejo = _esp.esquema(db_id) if _esp.modo() == "espejo" else None
        _cache_schema[db_id] = desde_espejo or _get(f"{_API}/databases/{db_id}").get("properties", {}) or {}
    return _cache_schema[db_id]


def mapear_campos(db_id: str, deseados: dict[str, list[str]]) -> dict[str, str | None]:
    """{campo_logico: [alias...]} → {campo_logico: nombre_real | None}.

    Primero busca coincidencia exacta normalizada; si no, coincidencia por 'contiene' (el
    nombre más corto, para evitar arrastrar columnas largas)."""
    key = (db_id, tuple(sorted(deseados)))
    if key in _cache_map:
        return _cache_map[key]
    props = esquema(db_id)
    norm_a_real = {_norm(name): name for name in props}
    out: dict[str, str | None] = {}
    for logico, aliases in deseados.items():
        real = None
        for a in aliases:                                   # 1) exacto normalizado
            if _norm(a) in norm_a_real:
                real = norm_a_real[_norm(a)]
                break
        if real is None:                                    # 2) todos los tokens del alias ⊆ columna
            for a in aliases:                               #    (tolera palabras intercaladas: "del", etc.)
                at = set(_norm(a).split())
                cand = [orig for n, orig in norm_a_real.items() if at and at.issubset(set(n.split()))]
                if cand:
                    real = sorted(cand, key=len)[0]
                    break
        out[logico] = real
    _cache_map[key] = out
    return out


# ───────────────────── extracción de valores ─────────────────────
def valor(prop: dict | None):
    """Devuelve el valor 'plano' de una propiedad de Notion, sea del tipo que sea."""
    if not prop:
        return None
    t = prop.get("type")
    if t == "plano":  # fila que viene del espejo (ya aplanada)
        return _esp.valor_plano(prop)
    v = prop.get(t)
    if t in ("title", "rich_text"):
        return "".join(x.get("plain_text", "") for x in (v or [])) or None
    if t in ("select", "status"):
        return v.get("name") if v else None
    if t == "multi_select":
        return ", ".join(x.get("name", "") for x in (v or [])) or None
    if t in ("number", "email", "phone_number", "url", "checkbox"):
        return v
    if t == "people":
        return (v[0].get("name") if v else None)
    if t == "formula":
        f = v or {}
        return f.get(f.get("type"))
    if t == "rollup":
        rt = (v or {}).get("type")
        if rt == "array":
            for item in ((v or {}).get("array") or []):     # primer item con dato útil
                iv = valor(item)
                if iv not in (None, ""):
                    return iv
            return None
        return (v or {}).get(rt)                             # rollup escalar (number/date/…)
    return None


# ───────────────────── API de alto nivel: Emisiones ─────────────────────
# Campo lógico → alias candidatos (sin acentos / mayúsc. da igual). Editar acá si cambia algo.
CAMPOS_EMISION = {
    "poliza": ["numero de poliza", "poliza", "no de poliza", "num poliza"],
    "nro_solicitud": ["numero de solicitud", "no de solicitud", "num solicitud"],
    "cliente_nombre": ["nombre cliente", "nombre del cliente", "cliente"],
    "cliente_correo": ["correo cliente", "correo del cliente", "email cliente", "mail cliente"],
    "cliente_telefono": ["telefono cliente", "telefono del cliente", "celular cliente",
                         "whatsapp cliente", "tel cliente"],
    "asesor_correo": ["correo asesor", "correo del asesor", "email asesor", "mail asesor"],
    "asesor_telefono": ["telefono del asesor", "telefono asesor", "celular asesor", "tel asesor"],
    "asesor_nombre": ["asesor 1", "asesor"],
    "daf_nombre": ["asesor daf", "daf"],
    "lider_nombre": ["lider 1", "lider", "líder"],
    "producto": ["producto (nombre)", "producto nombre", "producto"],
    "estado_poliza": ["estado"],
}


def _query_completo(db_id: str, filt: dict, page_size: int = 1) -> tuple[list[dict], bool]:
    """(resultados, hay_mas). Los más nuevos primero."""
    if not db_id:
        return [], False
    if _esp.modo() == "espejo":
        r = _esp.consultar(db_id, filt, page_size)
        if r is not None:
            return r
    if not config.NOTION_TOKEN:
        return [], False
    body: dict = {"page_size": page_size,
                  "sorts": [{"timestamp": "created_time", "direction": "descending"}]}
    if filt:
        body["filter"] = filt
    data = _post(f"{_API}/databases/{db_id}/query", body)
    return data.get("results", []) or [], bool(data.get("has_more"))


def _query(db_id: str, filt: dict, page_size: int = 1) -> list[dict]:
    return _query_completo(db_id, filt, page_size)[0]


def norm_poliza(p) -> str:
    """'PLU3/429083' · 'plu3-429083-0' · 'GMLI_1131_0' → 'PLU3429083' / 'GMLI1131' (para comparar exacto)."""
    import re
    s = re.sub(r"[^A-Z0-9]", " ", str(p or "").upper()).split()
    if len(s) >= 3 and len(s[-1]) == 1:  # sufijo de renovación "-0"
        s = s[:-1]
    return "".join(s)


def numero_poliza(p) -> str:
    """Solo el número (para buscar con 'contains' sin depender del separador: '/', '_' o '-')."""
    n = norm_poliza(p)
    return n if n.isdigit() else n[4:]


def misma_poliza(a, b) -> bool:
    """Igualdad exacta de póliza; si una viene solo con el número, compara contra el número de la otra."""
    na, nb = norm_poliza(a), norm_poliza(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    if na.isdigit() != nb.isdigit():
        con_pref = nb if na.isdigit() else na
        return con_pref[4:] == (na if na.isdigit() else nb)  # prefijos de 4 (PLU3, GMMI, OP3D…)
    return False


def buscar_emisiones(campo: str, op: str, valor_buscado, page_size: int = 20) -> tuple[list[dict], bool]:
    r = _buscar_emisiones(campo, op, valor_buscado, page_size)
    if _esp.modo() == "sombra":
        _esp.sombra("buscar_emisiones", lambda: _buscar_emisiones(campo, op, valor_buscado, page_size), r)
    return r


def _buscar_emisiones(campo: str, op: str, valor_buscado, page_size: int = 20) -> tuple[list[dict], bool]:
    """Filas de Emisiones (ya extraídas) donde `campo` (lógico) cumple `op`. → (filas, hay_mas).
    Solo lectura. Si el campo no mapea o no hay Notion → ([], False)."""
    db = descubrir_db("emisiones")
    if not db:
        return [], False
    mapa = mapear_campos(db, CAMPOS_EMISION)
    real = mapa.get(campo)
    if not real:
        return [], False
    tipo = esquema(db).get(real, {}).get("type", "rich_text")
    if tipo == "number":
        try:
            filt = {"property": real, "number": {"equals": int(str(valor_buscado).strip())}}
        except (TypeError, ValueError):
            return [], False
    else:
        clave = tipo if tipo in ("title", "rich_text") else "rich_text"
        filt = {"property": real, clave: {op: str(valor_buscado)}}
    res, mas = _query_completo(db, filt, page_size)
    return [_extraer(p, mapa) for p in res], mas


def _extraer(page: dict, mapa: dict) -> dict:
    props = page.get("properties", {})

    def g(logico):
        real = mapa.get(logico)
        return valor(props.get(real)) if real else None

    return {
        "found": True, "fuente": "emisiones", "emision_id": page.get("id"),
        "poliza": g("poliza"), "nro_solicitud": g("nro_solicitud"),
        "cliente_nombre": g("cliente_nombre"), "cliente_correo": g("cliente_correo"),
        "telefono_cliente": g("cliente_telefono"),
        "asesor_correo": g("asesor_correo"), "telefono_asesor": g("asesor_telefono"),
        "asesor_nombre": g("asesor_nombre"), "daf_nombre": g("daf_nombre"),
        "lider_nombre": g("lider_nombre"), "producto": g("producto"),
        "estado_poliza": g("estado_poliza"),
    }


def resolver_emision(poliza: str | None = None, nro_solicitud=None,
                     cliente_correo: str | None = None) -> dict:
    r = _resolver_emision(poliza, nro_solicitud, cliente_correo)
    if _esp.modo() == "sombra":
        _esp.sombra("resolver_emision", lambda: _resolver_emision(poliza, nro_solicitud, cliente_correo), r)
    return r


def _resolver_emision(poliza: str | None = None, nro_solicitud=None,
                      cliente_correo: str | None = None) -> dict:
    """Cruza la base Emisiones por póliza (preferido) → nº de solicitud → correo del cliente.
    Devuelve los datos de contacto de cliente y asesor (incluye teléfonos para WATI). {} si nada."""
    db = descubrir_db("emisiones")
    if not db:
        return {}
    mapa = mapear_campos(db, CAMPOS_EMISION)

    # Póliza: "contains" trae falsos positivos ('1131' → PLU3-421131), así que se verifica exacta.
    if poliza and mapa.get("poliza"):
        for p in _query(db, {"property": mapa["poliza"], "rich_text": {"contains": numero_poliza(poliza)}},
                        page_size=10):
            if misma_poliza(valor(p.get("properties", {}).get(mapa["poliza"])), poliza):
                return _extraer(p, mapa)

    intentos = []
    if nro_solicitud not in (None, "") and mapa.get("nro_solicitud"):
        try:
            intentos.append({"property": mapa["nro_solicitud"],
                             "number": {"equals": int(str(nro_solicitud).strip())}})
        except (ValueError, TypeError):
            pass
    if cliente_correo and mapa.get("cliente_correo"):
        intentos.append({"property": mapa["cliente_correo"],
                         "rich_text": {"contains": cliente_correo}})

    for filt in intentos:
        res = _query(db, filt)
        if res:
            return _extraer(res[0], mapa)
    return {}


# ───────────────────── Cobranzas: pagos ya aplicados ─────────────────────
CAMPOS_COBRANZA = {
    "poliza": ["numero de poliza", "poliza", "no de poliza", "num poliza"],
    "pago": [config.COBRANZA_PROP_PAGO, "pago hecho", "pago"],
}


def _query_todo(db_id: str, filt: dict, maximo: int = 2000) -> list[dict]:
    """Todas las páginas que cumplen el filtro (paginando), hasta `maximo`."""
    if _esp.modo() == "espejo":
        r = _esp.consultar(db_id, filt, maximo, mas_nuevas_primero=False)
        if r is not None:
            return r[0]
    out, cursor = [], None
    while len(out) < maximo:
        body: dict = {"page_size": 100, "filter": filt}
        if cursor:
            body["start_cursor"] = cursor
        data = _post(f"{_API}/databases/{db_id}/query", body)
        out += data.get("results", []) or []
        if not data.get("has_more"):
            break
        cursor = data.get("next_cursor")
    return out


def polizas_pagadas(polizas: list[str]) -> set[str]:
    r = _polizas_pagadas(polizas)
    if _esp.modo() == "sombra":
        _esp.sombra("polizas_pagadas", lambda: sorted(_polizas_pagadas(polizas)), sorted(r))
    return r


def _polizas_pagadas(polizas: list[str]) -> set[str]:
    """De `polizas`, las que en la tabla de Cobranzas tienen "Pago hecho" = aplicado (las marca Yans, 17/11).
    Mira solo filas editadas en los últimos COBRANZA_PAGO_DIAS. Sin Notion o sin la columna → set()."""
    db = descubrir_db("cobranzas")
    if not (polizas and db and (config.NOTION_TOKEN or _esp.modo() == "espejo")):
        return set()
    mapa = mapear_campos(db, CAMPOS_COBRANZA)
    if not (mapa.get("poliza") and mapa.get("pago")):
        log.warning("cobranzas: no encuentro las columnas de póliza / pago en la tabla de Notion: %s", mapa)
        return set()
    from datetime import datetime, timedelta, timezone
    desde = (datetime.now(timezone.utc) - timedelta(days=config.COBRANZA_PAGO_DIAS)).isoformat(timespec="seconds")
    buscadas = {norm_poliza(p): p for p in polizas if p}
    hechas = set()
    pagado = _norm(config.COBRANZA_VALOR_PAGADO)
    for page in _query_todo(db, {"timestamp": "last_edited_time", "last_edited_time": {"on_or_after": desde}}):
        props = page.get("properties", {})
        if pagado not in _norm(str(valor(props.get(mapa["pago"])) or "")):
            continue
        n = norm_poliza(valor(props.get(mapa["poliza"])))
        for clave, original in buscadas.items():
            if misma_poliza(n, clave):
                hechas.add(original)
    return hechas


def diagnostico() -> dict:
    """Reporte de los rieles: qué base se descubrió y a qué columnas reales mapeó cada campo.
    Sirve para verificar el mapeo contra Notion sin escribir nada."""
    db = descubrir_db("emisiones")
    mapa = mapear_campos(db, CAMPOS_EMISION) if db else {}
    faltantes = [k for k, v in mapa.items() if not v]
    return {"emisiones_db": db, "mapa": mapa, "faltantes": faltantes,
            "hay_notion": config.hay_notion()}
