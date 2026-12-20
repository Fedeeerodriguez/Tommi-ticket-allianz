"""Lectura de Notion desde el espejo (Postgres, esquema `notion_espejo`, proyecto Supabase aparte).

El espejo (lo mantiene el worker de Tommy: webhook + incremental cada 2 min + carga completa nocturna) tiene
las mismas bases de Notion ya aplanadas. Leer de ahí es más rápido y no gasta la cuota de Notion (3 pedidos
por segundo), que es lo que frena a Emisiones y Cobranzas.

`LECTURA_ESPEJO`:
  notion  (default) Notion directo, como siempre.
  sombra  responde Notion y, en segundo plano, repite lo mismo con el espejo y compara el resultado final
          (los datos que usa Tickets). Las diferencias se loguean solo con nombres de campos, sin valores.
  espejo  responde el espejo; si no puede (sin conexión, base atrasada, filtro que no sabe traducir) usa Notion.

Nunca levanta excepciones: ante cualquier problema devuelve None y el riel usa Notion.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from app import config

log = logging.getLogger(__name__)

_local = threading.local()
_lock = threading.Lock()
_pool = None
_caido_hasta = 0.0
_bases: dict = {"t": 0.0, "por_db": {}}
_stats = {"espejo_ok": 0, "respaldo": 0, "comparadas": 0, "iguales": 0, "distintas": 0,
          "no_soportadas": 0, "errores": 0}


class NoSoportado(Exception):
    """El filtro usa algo que no se sabe traducir: se cae a Notion."""


def modo() -> str:
    forzado = getattr(_local, "modo", None)
    if forzado:
        return forzado
    v = (getattr(config, "LECTURA_ESPEJO", "notion") or "notion").strip().lower()
    return v if v in ("notion", "sombra", "espejo") else "notion"


@contextmanager
def forzar(m: str):
    previo = getattr(_local, "modo", None)
    _local.modo = m
    try:
        yield
    finally:
        _local.modo = previo


def stats() -> dict:
    return {"modo": modo(), **_stats}


def _sumar(k: str, n: int = 1) -> None:
    with _lock:
        _stats[k] += n


# ------------------------------------------------------------------ filtros de Notion → SQL
def _like(texto: str) -> str:
    return "%" + texto.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def traducir(filt: Optional[dict]) -> tuple[str, list]:
    """Filtro de Notion → (condición SQL sobre `paginas`, parámetros). NoSoportado si no sabe."""
    if not filt:
        return "true", []
    if "and" in filt or "or" in filt:
        clave = "and" if "and" in filt else "or"
        partes = [traducir(f) for f in filt[clave] or []]
        if not partes:
            return "true", []
        return f" {clave} ".join(f"({p[0]})" for p in partes), [a for p in partes for a in p[1]]
    if filt.get("timestamp") in ("last_edited_time", "created_time"):
        col = filt["timestamp"]
        (op, v), = (filt.get(col) or {}).items()
        ops = {"before": "<", "after": ">", "on_or_before": "<=", "on_or_after": ">="}
        if op not in ops or v is None:
            raise NoSoportado(f"timestamp.{op}")
        return f"{col} {ops[op]} %s::timestamptz", [str(v)]
    prop = filt.get("property")
    tipos = [k for k in filt if k != "property"]
    if not prop or len(tipos) != 1:
        raise NoSoportado("filtro")
    tipo = tipos[0]
    (op, v), = (filt[tipo] or {}).items()
    if tipo in ("rich_text", "title", "email", "phone_number", "select", "status"):
        txt = "coalesce(props->>%s, '')"
        if op == "contains" and v is not None:
            return f"{txt} ilike %s", [prop, _like(str(v))]
        if op == "equals" and v is not None:
            return f"{txt} = %s", [prop, str(v)]
        if op in ("is_empty", "is_not_empty"):
            return (f"{txt} = ''" if op == "is_empty" else f"{txt} <> ''"), [prop]
    if tipo == "number" and op == "equals" and v is not None:
        n = "case when jsonb_typeof(props->%s) = 'number' then (props->>%s)::numeric end"
        return f"({n}) = %s", [prop, prop, float(v)]
    raise NoSoportado(f"{tipo}.{op}")


# ------------------------------------------------------------------ conexión
def _get_pool():
    global _pool
    if _pool is None:
        with _lock:
            if _pool is None:
                from psycopg_pool import ConnectionPool
                url = getattr(config, "ESPEJO_DATABASE_URL", "")
                if not url:
                    raise RuntimeError("ESPEJO_DATABASE_URL no configurado")
                # autocommit + sin prepared statements: el pooler de Supabase corre en modo transacción.
                _pool = ConnectionPool(url.replace("postgresql+psycopg2", "postgresql"), min_size=1, max_size=2,
                                       kwargs={"autocommit": True, "prepare_threshold": None, "connect_timeout": 5},
                                       open=True, timeout=5)
    return _pool


def _ejecutar(sql: str, args: Optional[list] = None, timeout_ms: int = 8000) -> list[dict]:
    from psycopg.rows import dict_row
    with _get_pool().connection() as conn:
        with conn.transaction():
            cur = conn.cursor(row_factory=dict_row)
            cur.execute("set transaction read only")
            cur.execute(f"set local statement_timeout = {int(timeout_ms)}")
            cur.execute(sql, args)
            return cur.fetchall()


def _norm_db(db_id: str) -> str:
    return (db_id or "").replace("-", "").lower()


def _info_base(db_id: str) -> Optional[dict]:
    """La base en el espejo, solo si está sincronizada y al día (caché de 30 s)."""
    if time.time() - _bases["t"] > 30 or not _bases["por_db"]:
        filas = _ejecutar("select slug, db_id, estado, ultimo_sync, esquema from notion_espejo.bases")
        _bases["por_db"] = {_norm_db(f["db_id"]): f for f in filas}
        _bases["t"] = time.time()
    b = _bases["por_db"].get(_norm_db(db_id))
    if not b or b["estado"] == "pendiente" or not b["ultimo_sync"]:
        return None
    atraso = (datetime.now(timezone.utc) - b["ultimo_sync"]).total_seconds()
    return b if atraso <= float(getattr(config, "ESPEJO_MAX_ATRASO_SEG", 900)) else None


def _seguro(fn: Callable[[], Any]) -> Any:
    """Corre fn; ante cualquier falla devuelve None y no insiste por 20 s."""
    global _caido_hasta
    if not getattr(config, "ESPEJO_DATABASE_URL", "") or time.time() < _caido_hasta:
        return None
    try:
        return fn()
    except NoSoportado as e:
        log.info("espejo: filtro no soportado (%s); se usa Notion", e)
        _sumar("no_soportadas")
    except Exception as e:  # noqa: BLE001
        log.warning("espejo: falló (%s: %s); se usa Notion", type(e).__name__, str(e)[:120])
        _sumar("errores")
        _caido_hasta = time.time() + 20
    return None


# ------------------------------------------------------------------ lo que usa rieles/notion.py
def _pagina(r: dict, tipos: dict) -> dict:
    """Una fila del espejo con la forma mínima de una página de Notion: `valor()` sabe leer el tipo `plano`."""
    props = r["props"] if isinstance(r["props"], dict) else json.loads(r["props"])
    return {"id": str(r["page_id"]), "url": r.get("url"),
            "properties": {k: {"type": "plano", "plano": v, "tipo": tipos.get(k)} for k, v in props.items()},
            "last_edited_time": r["last_edited_time"].isoformat() if r.get("last_edited_time") else None}


def consultar(db_id: str, filt: Optional[dict], limite: int = 1, mas_nuevas_primero: bool = True
              ) -> Optional[tuple[list[dict], bool]]:
    """(páginas, hay_más) o None si el espejo no puede contestar."""
    def _go():
        base = _info_base(db_id)
        if not base:
            _sumar("respaldo")
            return None
        cond, args = traducir(filt)
        orden = "created_time desc nulls last, page_id" if mas_nuevas_primero else "page_id"
        filas = _ejecutar("select page_id, url, props, last_edited_time from notion_espejo.paginas "
                          f"where base_slug = %s and not archivada and ({cond}) order by {orden} limit %s",
                          [base["slug"], *args, int(limite) + 1])
        _sumar("espejo_ok")
        tipos = base["esquema"] if isinstance(base["esquema"], dict) else json.loads(base["esquema"] or "{}")
        pags = [_pagina(r, tipos) for r in filas]
        return pags[:limite], len(pags) > limite
    return _seguro(_go)


def esquema(db_id: str) -> Optional[dict]:
    """{propiedad: {"type": tipo}} desde el espejo (lo mismo que `databases.retrieve` aporta a `mapear_campos`)."""
    def _go():
        base = _info_base(db_id)
        if not base:
            return None
        esq = base["esquema"] if isinstance(base["esquema"], dict) else json.loads(base["esquema"] or "{}")
        return {n: {"type": t} for n, t in esq.items()} or None
    return _seguro(_go)


def valor_plano(prop: dict) -> Any:
    """Lo mismo que `rieles.notion.valor` pero sobre un valor ya aplanado del espejo."""
    v, t = prop.get("plano"), prop.get("tipo")
    if v in (None, "", []):
        return None
    if t in ("date", "relation", "files"):
        return None  # `valor` tampoco los entrega
    if t == "multi_select":
        return ", ".join(map(str, v)) or None
    if isinstance(v, list):  # people, rollup/fórmula con varios: el primero con dato
        for x in v:
            x = x.get("name") if isinstance(x, dict) else x
            if x not in (None, ""):
                return x
        return None
    if isinstance(v, dict):
        return v.get("name")
    return v


# ------------------------------------------------------------------ modo sombra
def _canon(v: Any) -> str:
    return json.dumps(v, sort_keys=True, default=str, ensure_ascii=False)


def sombra(consulta: str, rehacer: Callable[[], Any], resultado_notion: Any) -> None:
    """Repite `rehacer` con el espejo en segundo plano y compara. Solo loguea nombres de campos."""
    def _trabajo():
        try:
            with forzar("espejo"):
                otro = rehacer()
            _sumar("comparadas")
            if _canon(otro) == _canon(resultado_notion):
                _sumar("iguales")
                return
            _sumar("distintas")
            claves = sorted({k for d in (otro, resultado_notion) if isinstance(d, dict) for k in d
                             if (otro or {}).get(k) != (resultado_notion or {}).get(k)}
                            if isinstance(otro, dict) and isinstance(resultado_notion, dict) else [])
            log.warning("espejo sombra: %s difiere de Notion en %s", consulta, claves or "el resultado")
        except Exception as e:  # noqa: BLE001
            log.debug("espejo sombra falló: %s", e)
    threading.Thread(target=_trabajo, daemon=True, name="espejo-sombra").start()
