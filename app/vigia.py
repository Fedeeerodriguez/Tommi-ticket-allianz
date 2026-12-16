"""Vigía del intake: avisa por Telegram si la casilla deja de leerse.

Si el job de lectura no completa ciclos, el worker puede seguir vivo (los otros jobs corren) y nadie se entera. Por eso:

  - cada ciclo de intake que pudo mirar la casilla deja su hora en `valores` (`intake:ultimo_ok`);
  - un job aparte (`revisar`) mira esa hora cada pocos minutos. Si pasaron más de INTAKE_ALERTA_MIN, manda UN
    aviso a TELEGRAM_ALERTAS_CHAT_ID y, cuando vuelve a leer, otro de "volvió". Sin chat configurado solo deja
    un log de error.

No depende de DRY_RUN: es un aviso interno, igual que las aprobaciones de Telegram.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Callable, Optional

from app import config

log = logging.getLogger("vigia")

CLAVE_OK = "intake:ultimo_ok"
CLAVE_ALERTA = "intake:alerta"   # hora del aviso de caída vigente ("" = no hay caída avisada)
_COOLDOWN_ERROR_DB_MIN = 30
_ultimo_aviso_error_db: Optional[datetime] = None

Transporte = Callable[[str, dict], dict]


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


def _leer_fecha(repo, clave) -> Optional[datetime]:
    v = repo.leer_valor(clave)
    if not v:
        return None
    try:
        return datetime.fromisoformat(v)
    except ValueError:
        return None


def marcar_ok(repo, cuando: Optional[datetime] = None) -> None:
    """El intake pudo mirar la casilla en este ciclo."""
    repo.guardar_valor(CLAVE_OK, (cuando or _ahora()).isoformat())


def avisar(texto: str, transporte: Optional[Transporte] = None) -> bool:
    chats = config.telegram_alertas_chats()
    if not (chats and config.TELEGRAM_BOT_TOKEN) and transporte is None:
        log.error("vigía: %s (sin TELEGRAM_ALERTAS_CHAT_ID: solo queda en el log)", texto)
        return False
    if transporte is None:
        from app.rieles.telegram import _http as transporte
    ok = False
    for chat in chats:
        try:
            transporte("sendMessage", {"chat_id": chat, "text": texto})
            ok = True
        except Exception as ex:  # noqa: BLE001
            log.warning("vigía: no se pudo avisar a %s: %s", chat, ex)
    return ok


def _hace(minutos: float) -> str:
    m = int(minutos)
    return f"{m // 60} h {m % 60} min" if m >= 60 else f"{m} min"


def avisar_error_db(error: str, transporte: Optional[Transporte] = None,
                    ahora: Optional[datetime] = None) -> bool:
    """Avisa por Telegram si el vigía ni siquiera pudo leer la base (con cooldown en memoria
    para no spamear cada 5 min mientras Supabase/Postgres esté caído)."""
    global _ultimo_aviso_error_db
    ahora = ahora or _ahora()
    if _ultimo_aviso_error_db is not None:
        if (ahora - _ultimo_aviso_error_db).total_seconds() < _COOLDOWN_ERROR_DB_MIN * 60:
            return False
    texto = (f"⚠️ El vigía de Tommy no pudo consultar la base de datos ({str(error)[:160]}). "
             f"Revisa Supabase y los logs del worker en EasyPanel.")
    avisar(texto, transporte)
    _ultimo_aviso_error_db = ahora
    return True


def revisar(repo, arranque: datetime, transporte: Optional[Transporte] = None,
            ahora: Optional[datetime] = None) -> dict:
    """Compara la última lectura OK con el umbral. `arranque` evita una falsa alarma recién desplegado."""
    global _ultimo_aviso_error_db
    ahora = ahora or _ahora()
    umbral = config.INTAKE_ALERTA_MIN
    ultimo = _leer_fecha(repo, CLAVE_OK)
    desde = max(ultimo, arranque) if ultimo else arranque
    minutos = (ahora - desde).total_seconds() / 60
    alerta = _leer_fecha(repo, CLAVE_ALERTA)
    buzon = config.GMAIL_LECTURA_BUZON or config.BUZON or "la casilla"
    _ultimo_aviso_error_db = None

    if minutos > umbral and not alerta:
        ult = ultimo.strftime("%d/%m %H:%M UTC") if ultimo else "desde que arrancó"
        texto = (f"⚠️ Tommy no está leyendo {buzon}: hace {_hace(minutos)} que no completa una lectura "
                 f"(última: {ult}). Los correos nuevos no están entrando. Revisa los logs del worker en "
                 f"EasyPanel y, si no hay nada claro, reinícialo.")
        avisar(texto, transporte)
        repo.guardar_valor(CLAVE_ALERTA, ahora.isoformat())
        return {"estado": "caido", "minutos": round(minutos), "avisado": True}
    if minutos <= umbral and alerta:
        texto = f"✅ Tommy volvió a leer {buzon} (estuvo {_hace((ahora - alerta).total_seconds() / 60 + umbral)} sin leer)."
        avisar(texto, transporte)
        repo.guardar_valor(CLAVE_ALERTA, "")
        return {"estado": "recuperado", "minutos": round(minutos), "avisado": True}
    return {"estado": "caido" if alerta else "ok", "minutos": round(minutos), "avisado": False}
