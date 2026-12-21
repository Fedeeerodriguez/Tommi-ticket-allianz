"""Configuración del sistema. Lee de variables de entorno / .env, con defaults seguros.

Nada de secretos hardcodeados: todo sale del entorno. En Fase 1 casi todo tiene default
para poder correr el dry-run sin credenciales.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except Exception:  # noqa: BLE001
    pass

RAIZ = Path(__file__).resolve().parent.parent


def _csv(nombre: str, default: str = "") -> list[str]:
    crudo = os.getenv(nombre, default)
    return [x.strip().lower() for x in crudo.split(",") if x.strip()]


def _bool(nombre: str, default: str = "false") -> bool:
    return os.getenv(nombre, default).strip().lower() in {"1", "true", "yes", "si", "sí"}


# --- Buzón único: hola@babilonia.ai (lee por IMAP, envía por SMTP en Fase 4) ---
BUZON = os.getenv("BUZON", "hola@babilonia.ai").strip().lower()
BABILONIA_ADDRESSES = _csv("BABILONIA_ADDRESSES", "hola@babilonia.ai")

# IMAP (lectura). Sin credenciales en Fase 1 → se usa el lector local de muestras.
IMAP_HOST = os.getenv("IMAP_HOST", "")
IMAP_PORT = int(os.getenv("IMAP_PORT", "993"))
IMAP_USER = os.getenv("IMAP_USER", "")
IMAP_PASSWORD = os.getenv("IMAP_PASSWORD", "")  # app password
IMAP_CARPETA = os.getenv("IMAP_CARPETA", "INBOX")

# SMTP (envío, Fase 4).
SMTP_HOST = os.getenv("SMTP_HOST", "")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
# Remitente de los correos que sale Tommy (default: el buzón único).
SMTP_REMITENTE = os.getenv("SMTP_REMITENTE", "") or BUZON
SMTP_NOMBRE = os.getenv("SMTP_NOMBRE", "Babilonia")
# Destino de los tickets que se levantan ante Allianz (Directorio Allianz, pendiente de confirmar).
# Sin esto, la acción 'enviar_a_allianz' queda BLOQUEADA (nunca adivina un destinatario).
ALLIANZ_DEST = os.getenv("ALLIANZ_DEST", "")

# Dominios/correos de Allianz para las reglas L1 (ajustar con los reales).
ALLIANZ_DOMINIOS = _csv("ALLIANZ_DOMINIOS", "allianz.com,allianz.com.mx")
# Ejecutivas comerciales de Allianz que trabajan de NUESTRO lado (reenvían tickets, suben documentos).
# Tal como aparecen en el asunto "<NOMBRE> escribió un mensaje" (se compara sin mayúsculas).
EJECUTIVAS_ALLIANZ = _csv("EJECUTIVAS_ALLIANZ", "PENNY YAMILI ORTIZ,BLANCA ISABEL XULUC,NELDA ROSA BAQUEIRO GOMEZ")
# Directorio Allianz por tipo de trámite (JSON: {"cambio_conducto_cobro": "cliente.optimax@..."}).
# Pendiente la página de Allianz "trámite-por-trámite". Si un trámite no está acá, cae a ALLIANZ_DEST.
ALLIANZ_DIRECTORIO = os.getenv("ALLIANZ_DIRECTORIO", "")

# --- WATI (WhatsApp) — Fase D. Real solo con credenciales y DRY_RUN=false; si no, laboratorio. ---
WATI_API_URL = os.getenv("WATI_API_URL", "").rstrip("/")
# Se acepta pegado con o sin "Bearer " (así viene en n8n como WATI_TOKEN); el cliente HTTP lo agrega.
WATI_API_TOKEN = re.sub(r"^\s*bearer\s+", "", os.getenv("WATI_API_TOKEN", ""), flags=re.I).strip()
CECI_WHATSAPP = os.getenv("CECI_WHATSAPP", "")                           # número fijo de Ceci (pendiente)
# Equipo administrativo (capacitaciones, cursos, prórrogas): JSON {"anayansi": "+52…", "yanelli": "+52…",
# "jimena": "+52…", "jose": "+52…"}. Ceci va por CECI_WHATSAPP. Sin el número de alguien, su aviso queda
# 'pendiente_wati' (se ve en el panel) y no se manda a un número inventado.
EQUIPO_ADMIN_WHATSAPP = os.getenv("EQUIPO_ADMIN_WHATSAPP", "")
# Avisos de los dos motores: una plantilla por destinatario, creadas en WATI el
# 20/10 (docs/TEXTOS_ETAPA2.md). Variables por NOMBRE (el despacho las arma):
#   equipo  (asesor y Ceci): {{ticket}} {{cliente}} {{tramite}} {{mensaje}}
#   cliente:                 {{nombre}} {{mensaje}}
#   guía de aportación:      {{nombre}} {{producto}} {{poliza}} {{monto}} {{datos_deposito}}
WATI_PLANTILLA_AVISO_EQUIPO = os.getenv("WATI_PLANTILLA_AVISO_EQUIPO", "tommy_aviso_equipo")
WATI_PLANTILLA_AVISO_CLIENTE = os.getenv("WATI_PLANTILLA_AVISO_CLIENTE", "tommy_actualizacion_cliente")
WATI_PLANTILLA_GUIA = os.getenv("WATI_PLANTILLA_GUIA", "tommy_guia_aportacion")
# Cobranza a Ceci (pólizas sin asesor): {{cantidad}} {{clientes}} {{indicacion}} — texto en docs/TEXTOS_COBRANZA.md
WATI_PLANTILLA_COBRANZA = os.getenv("WATI_PLANTILLA_COBRANZA", "tommy_cobranza")
# Cobranza al asesor (martes y jueves): {{nombre}} {{cantidad}} — el detalle le llega por correo.
WATI_PLANTILLA_COBRANZA_ASESOR = os.getenv("WATI_PLANTILLA_COBRANZA_ASESOR", "tommy_cobranza_asesor")
# Guías por producto (los pasos de Ceci): Patrimonial y Elite tienen la suya; el resto usa la general.
WATI_PLANTILLA_GUIA_PATRIMONIAL = os.getenv("WATI_PLANTILLA_GUIA_PATRIMONIAL", "tommy_guia_patrimonial")
WATI_PLANTILLA_GUIA_ELITE = os.getenv("WATI_PLANTILLA_GUIA_ELITE", "tommy_guia_elite")
WATI_PLANTILLA_GUIA_OPTIMAXX = os.getenv("WATI_PLANTILLA_GUIA_OPTIMAXX", "tommy_guia_optimaxx")

# Base de datos: misma Supabase de Tommy, esquema aislado.
DATABASE_URL = os.getenv("DATABASE_URL", "")
DB_SCHEMA = os.getenv("DB_SCHEMA", "tickets_allianz")

# Notion (reusado del backend principal de Tommy). Acepta NOTION_TOKEN o NOTION_API_KEY.
NOTION_TOKEN = os.getenv("NOTION_TOKEN", "") or os.getenv("NOTION_API_KEY", "")
NOTION_DB_TICKETS_ALLIANZ = os.getenv("NOTION_DB_TICKETS_ALLIANZ", "")
NOTION_DB_DAF = os.getenv("NOTION_DB_DAF", "")
NOTION_DB_ASESORES = os.getenv("NOTION_DB_ASESORES", "")
NOTION_DB_EMISIONES = os.getenv("NOTION_DB_EMISIONES", "")
NOTION_DB_COBRANZAS = os.getenv("NOTION_DB_COBRANZAS", "")
NOTION_DB_CLIENTES = os.getenv("NOTION_DB_CLIENTES", "")
# Lectura desde el espejo de Notion (Postgres de Tommy, esquema notion_espejo) en vez de Notion:
#   notion = como siempre · sombra = responde Notion y compara con el espejo · espejo = responde el espejo
# (si el espejo falla o la base está atrasada, cae a Notion). Solo LECTURA; las escrituras siguen yendo a Notion.
LECTURA_ESPEJO = os.getenv("LECTURA_ESPEJO", "notion").strip().lower()
ESPEJO_DATABASE_URL = os.getenv("ESPEJO_DATABASE_URL", "")
ESPEJO_MAX_ATRASO_SEG = int(os.getenv("ESPEJO_MAX_ATRASO_SEG", "900"))
# Base de REVISIÓN (sandbox): panel 'Ticket Allianz Seguimiento' donde el equipo evalúa las
# respuestas/acciones propuestas (Veredicto: Pendiente/Aprobado/Rechazado). Vacío = no sincroniza.
NOTION_DB_SEGUIMIENTO = os.getenv("NOTION_DB_SEGUIMIENTO", "")

# Supabase Storage para adjuntos (PDFs). En la DB solo va texto + referencia.
SUPABASE_URL = os.getenv("SUPABASE_URL", "")
SUPABASE_SERVICE_KEY = os.getenv("SUPABASE_SERVICE_KEY", "")
STORAGE_BUCKET = os.getenv("STORAGE_BUCKET", "tickets-allianz-adjuntos")

# LLM L2 (clasificación de lo ambiguo + resúmenes coloquiales).
# Decisión: reusar OpenAI del backend principal (gpt-4.1-mini). ANTHROPIC queda opcional.
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
MODELO_L2 = os.getenv("MODELO_L2", "") or os.getenv("OPENAI_CHAT_MODEL", "gpt-4.1-mini")
# Generar mensajes coloquiales con LLM (M4). Si false, usa plantillas fijas (sin costo).
USAR_LLM_RESUMEN = _bool("USAR_LLM_RESUMEN", "true")

# Carpetas locales (dry-run / dev).
MUESTRAS_DIR = Path(os.getenv("MUESTRAS_DIR", str(RAIZ / "docs" / "muestras")))
DATA_DIR = Path(os.getenv("DATA_DIR", str(RAIZ / "data")))

# Gmail API por OAuth (Plan B para Workspace: reemplaza IMAP+SMTP si hay token).
# El client OAuth se descarga de Google Cloud Console; el token lo genera
# `python -m app.google_oauth_setup` y queda en GOOGLE_TOKEN_JSON.
GOOGLE_CREDENTIALS_JSON = os.getenv("GOOGLE_CREDENTIALS_JSON", str(DATA_DIR / "google_credentials.json"))
GOOGLE_TOKEN_JSON = os.getenv("GOOGLE_TOKEN_JSON", str(DATA_DIR / "google_token.json"))
# En servidores headless (EasyPanel) no se puede abrir el navegador: se genera el token una
# vez en local y su CONTENIDO se pega en esta env var. Tiene prioridad sobre el archivo.
GOOGLE_TOKEN = os.getenv("GOOGLE_TOKEN", "")
# Qué correos busca en hola@: los de los últimos días, LEÍDOS O NO y en cualquier carpeta (29/10: los
# tickets de Allianz se abren a mano en hola@ y el filtro los reenvía a integraciones@; con "is:unread"
# en INBOX el sistema casi no los veía). Los que ya procesó se saltean por su id de Gmail.
GMAIL_QUERY = os.getenv("GMAIL_QUERY", "newer_than:2d -in:sent -in:drafts -in:chats")
if GMAIL_QUERY.strip() == "is:unread":  # valor viejo que quedó cargado en el servidor: se ignora
    GMAIL_QUERY = "newer_than:2d -in:sent -in:drafts -in:chats"
GMAIL_CARPETA = os.getenv("GMAIL_CARPETA", "")  # vacío = toda la casilla (sin spam ni papelera)
# Anti rate-limit de Gmail: cuántos correos baja por ciclo, pausa entre requests (ms), y si
# marca leídos los ya procesados (para drenar el backlog y NO re-bajarlos cada poll).
# Por seguridad, el default de marcar-leídos sigue a DRY_RUN: en DRY_RUN NO toca la casilla
# (así quien hoy maneja hola@ a mano sigue viendo los correos sin leer); en vivo sí los marca.
GMAIL_MAX_POR_CICLO = int(os.getenv("GMAIL_MAX_POR_CICLO", "40"))
GMAIL_PAUSA_MS = int(os.getenv("GMAIL_PAUSA_MS", "250"))
# Ya no hace falta marcar leídos (se saltean por id): por defecto no toca la casilla del equipo.
GMAIL_MARCAR_LEIDOS = _bool("GMAIL_MARCAR_LEIDOS", "false")
# Cuántas páginas de 100 ids pide por ciclo. En integraciones@ la cobranza llega en ráfagas (585 avisos el
# domingo 08/11, 170 el sábado 14/11): la ventana de 2 días puede pasar los 600. Con una sola página (como
# antes) se perdían correos. Cada página cuesta 5 unidades de cuota, lo mismo que bajar un correo.
GMAIL_MAX_PAGINAS = int(os.getenv("GMAIL_MAX_PAGINAS", "10"))

# Casilla de LECTURA aparte (12/11, José): los tickets y avisos de Allianz de todos los agentes llegan a
# integraciones@, no a hola@ (lo que llega a hola@ de Allianz también está en integraciones@, medido 17/11).
# Si hay token de esta casilla, el intake lee SOLO de acá; hola@ sigue para los envíos internos (resumen a
# Ceci). Mismo formato que GOOGLE_TOKEN: contenido JSON en env (EasyPanel) o archivo local.
GMAIL_LECTURA_BUZON = os.getenv("GMAIL_LECTURA_BUZON", "integraciones@babilonia.ai")
GMAIL_LECTURA_TOKEN = os.getenv("GMAIL_LECTURA_TOKEN", "")
# Lo que NO se baja de integraciones@: los códigos de acceso de Allianz (llegan ahí, ~4 por día) no tienen
# nada que ver con tickets y no deben quedar guardados en la base.
GMAIL_LECTURA_EXCLUIR = os.getenv("GMAIL_LECTURA_EXCLUIR", '-subject:"Codigo de Seguridad"')
GMAIL_LECTURA_TOKEN_JSON = os.getenv("GMAIL_LECTURA_TOKEN_JSON", str(DATA_DIR / "google_token_integraciones.json"))
# Los correos a Allianz salen desde la casilla de lectura: ahí está el hilo del ticket y es la dirección
# que Allianz tiene como solicitante (una respuesta desde hola@ no se suma al ticket).
ALLIANZ_DESDE_LECTURA = _bool("ALLIANZ_DESDE_LECTURA", "true")

# Modo copiloto (primera parte en vivo): correo interno del equipo al que se manda el resumen
# de tickets + borradores propuestos. Vacío = desactivado. Es interno (envía SOLO a esta
# dirección), por eso funciona aunque DRY_RUN=true.
RESUMEN_EQUIPO_EMAIL = os.getenv("RESUMEN_EQUIPO_EMAIL", "")
RESUMEN_HORA_MX = int(os.getenv("RESUMEN_HORA_MX", "9"))  # hora de México del resumen diario (lun-vie)
# "Sin novedades": un ticket solo entra a la lista de Ceci si lleva al menos estos días sin actividad, y el correo
# diario muestra como máximo RESUMEN_MAX_SIN_NOVEDADES de ellos (el resto va como "y N más"; el panel los lista todos).
SIN_NOVEDADES_DIAS = int(os.getenv("SIN_NOVEDADES_DIAS", "7"))
RESUMEN_MAX_SIN_NOVEDADES = int(os.getenv("RESUMEN_MAX_SIN_NOVEDADES", "15"))
# Re-exigencia automática cuando Allianz contesta "fuera de tema". Apagada: confundía confirmaciones (cambio de
# agente, avisos) con respuestas fuera de tema y le pedía a Allianz lo que no hacía falta (Ceci, 04-12/12).
REEXIGIR_FUERA_DE_TEMA = _bool("REEXIGIR_FUERA_DE_TEMA", "false")

# API del panel de seguimiento (la consume el frontend de Tomi; vive ACÁ, fuera de Tomi prod).
# TOMI_JWT_SECRET: el SECRET_KEY con que Tomi firma la sesión → la API acepta la sesión de un admin
# de Tomi (el panel ya no lleva un token fijo adentro). API_TOKEN: token fijo viejo, solo mientras
# dura la transición. Sin ninguno de los dos la API no atiende, salvo API_SIN_AUTH=true (desarrollo).
# CORS_ORIGINS: orígenes del frontend permitidos (CSV). Vacío = permite todos (solo para dev).
TOMI_JWT_SECRET = os.getenv("TOMI_JWT_SECRET", "")
API_TOKEN = os.getenv("API_TOKEN", "")
# Tommy (n8n) deja las solicitudes de trámite con la misma X-Tomi-Key que usa con el backend de Tomi.
TOMI_INTERNAL_KEY = os.getenv("TOMI_INTERNAL_KEY", "")
API_SIN_AUTH = _bool("API_SIN_AUTH", "false")
CORS_ORIGINS = _csv("CORS_ORIGINS", "")

# Modo seguro: en dry-run NO se envía nada a nadie.
DRY_RUN = _bool("DRY_RUN", "true")
# Con DRY_RUN=false, qué procesos salen de verdad al arrancar ("tickets", "cobranza"). Después se prenden
# y apagan desde el panel (app/envio/interruptor.py). Vacío = ninguno: DRY_RUN=false solo no prende nada.
ENVIO_REAL = _csv("ENVIO_REAL", "")

# Umbral de confianza por debajo del cual L1 deriva a L2 (LLM).
UMBRAL_LLM = float(os.getenv("UMBRAL_LLM", "0.6"))

# Retención: purgar/archivar registros más viejos que esto (días). 6 meses.
RETENCION_DIAS = int(os.getenv("RETENCION_DIAS", "180"))

# SLA (Fase C): plazo por default cuando Allianz no especifica (horas hábiles) y con cuánta
# anticipación se avisa antes del vencimiento (horas).
SLA_DEFAULT_HORAS = int(os.getenv("SLA_DEFAULT_HORAS", "72"))
SLA_AVISO_HORAS = int(os.getenv("SLA_AVISO_HORAS", "24"))

# Etapa 1 — motor por etapa del proceso largo (docs/PLAN_ETAPA1_PROCESO_LARGO.md). Apagado por
# default: con MOTOR_ETAPAS=1 el proceso largo deja de usar el motor viejo por tipo de correo.
MOTOR_ETAPAS = _bool("MOTOR_ETAPAS", "false")
# Encendido gradual (paso 8): a quién le salen avisos y recordatorios ("ceci,asesor" primero, después
# sumar "cliente"), y si la escalación arma el correo a Allianz con copia a la ejecutiva.
MOTOR_ETAPAS_ROLES = _csv("MOTOR_ETAPAS_ROLES", "ceci,asesor,cliente")
ESCALAR_A_ALLIANZ = _bool("ESCALAR_A_ALLIANZ", "false")
# Recordatorio: se vence a las N h hábiles (o antes, si el correo de Allianz da un plazo menor)
# y se escala (correo con copia a la ejecutiva + aviso a Ceci) M h hábiles después.
RECORDATORIO_HORAS_HABILES = int(os.getenv("RECORDATORIO_HORAS_HABILES", "72"))
ESCALA_HORAS_HABILES = int(os.getenv("ESCALA_HORAS_HABILES", "24"))
# Copia del correo de escalación a Allianz (cuando Allianz no responde): la ejecutiva del producto
# (EJECUTIVOS_ALLIANZ) + Nelda Baqueiro, la ejecutiva principal (desde el 14/12; antes Penny). Siempre con aprobación previa de Ceci.
ESCALA_CC = _csv("ESCALA_CC", "nelda.baqueiro@allianz.com.mx")
# Ejecutivo de Allianz por producto (directorio que pasó Ceci el 17/11). Los trámites que abrimos van con copia
# a este ejecutivo (sin ESCALA_CC); la escalación, a este + ESCALA_CC. JSON {"PRODUCTO": "correo"} para cambiarlo.
EJECUTIVOS_ALLIANZ_DEFAULT = {
    "SVIP": "jose.monterrosa@allianz.com.mx",      # Elite — Alberto Monterrosa ("Beto")
    "OPPT": "jose.monterrosa@allianz.com.mx",      # Patrimonial — Alberto Monterrosa
    "GMMI": "blanca.xuluc@allianz.com.mx",         # SGMM — Blanca Xuluc
    "GMLI": "blanca.xuluc@allianz.com.mx",
    "SIMPLE": "blanca.xuluc@allianz.com.mx",       # Allianz Simple — Blanca Xuluc
    "AUTO": "nelda.baqueiro@allianz.com.mx",       # Auto — Nelda Baqueiro
    "VIPP": "nelda.baqueiro@allianz.com.mx",          # Vida / Protección — Nelda Baqueiro (antes Penny)
}
EJECUTIVOS_ALLIANZ = os.getenv("EJECUTIVOS_ALLIANZ", "")
# Trámites que el cliente pide por correo (Ceci, 17/11): a Servicio al Cliente de su producto, con copia a
# integraciones@. JSON {"PRODUCTO": "correo"} para cambiarlo.
CORREOS_CLIENTES_ALLIANZ_DEFAULT = {
    "PLU3": "cliente.optimaxx@allianz.com.mx",
    "SVIP": "cliente.inversion@allianz.com.mx",
    "OPPT": "cliente.inversion@allianz.com.mx",
}
CORREOS_CLIENTES_ALLIANZ = os.getenv("CORREOS_CLIENTES_ALLIANZ", "")
CC_TRAMITE_CLIENTE = os.getenv("CC_TRAMITE_CLIENTE", "integraciones@babilonia.ai")
# Firma del correo de escalación a Allianz (Ceci, 17/11).
FIRMA_ESCALACION = os.getenv("FIRMA_ESCALACION", "Cecilia Cansino")
# Los recordatorios salen también en feriados (Ceci, 17/11). false = como antes (sin feriados de México).
AVISOS_EN_FERIADOS = _bool("AVISOS_EN_FERIADOS", "true")
# Los recordatorios por WhatsApp solo salen en horario de oficina de CDMX (UTC-6, sin horario de
# verano desde 2022), de lunes a viernes. Fuera de horario esperan al siguiente escaneo.
HORARIO_AVISOS = os.getenv("HORARIO_AVISOS", "9-19")
UTC_OFFSET_MX = int(os.getenv("UTC_OFFSET_MX", "-6"))
# Buzones automáticos de Allianz (DAF, cobranzas, recordatorio de pago, emisiones). Con el motor
# por etapa, lo que mandan sin ser de un ticket NO crea ticket (fuera de alcance).
ALLIANZ_BUZONES_AVISOS = _csv("ALLIANZ_BUZONES_AVISOS",
                              "aviso.electronico,notificaciones.optimaxx,comunicados.agentes")
# Dirección del panel de Tomi (ej. https://…-babilonia-frontend…easypanel.host): los avisos a Ceci llevan
# el link directo al ticket (<PANEL_URL>/tickets-allianz?ticket=<id>). Vacío = sin link.
PANEL_URL = os.getenv("PANEL_URL", "")
# "Notificación de Cobranza (PLU3 / N)" (cargo rechazado) → aviso al asesor y a Ceci (no al cliente: le
# escribe el equipo de cobranza). Solo con MOTOR_ETAPAS. false = como antes (fuera de alcance).
COBRANZA_AVISOS = os.getenv("COBRANZA_AVISOS", "true").strip().lower() in ("1", "true", "yes", "si", "sí")
# Cómo se avisa (app/acciones/cobranza_resumen.py): "resumen" = correo diario con Excel a Yans + WhatsApp a Ceci
# con las pólizas sin asesor + martes y jueves un correo y un WhatsApp a cada asesor; "aviso" = un WhatsApp al
# asesor y otro a Ceci por cada correo (como en hola@). En integraciones@ llegan ~2.400 avisos por mes, hasta 585
# en un día: por eso el default es resumen.
COBRANZA_MODO = os.getenv("COBRANZA_MODO", "resumen").strip().lower()
COBRANZA_RESUMEN_HORA_MX = int(os.getenv("COBRANZA_RESUMEN_HORA_MX", "10"))   # lun-vie, hora de México
COBRANZA_RESUMEN_EMAILS = _csv("COBRANZA_RESUMEN_EMAILS", "")                  # Yans (y quien se sume)
COBRANZA_RESUMEN_CC = _csv("COBRANZA_RESUMEN_CC", "")                          # copia del correo diario
COBRANZA_ASESOR_DIAS = os.getenv("COBRANZA_ASESOR_DIAS", "tue,thu")            # a los asesores: martes y jueves
COBRANZA_ASESOR_HORA_MX = int(os.getenv("COBRANZA_ASESOR_HORA_MX", "10"))
# Pagos aplicados: Yans marca en la tabla de Cobranzas (NOTION_DB_COBRANZAS) "Pago hecho" = aplicado → esa
# póliza ya no sale en los resúmenes. Se miran las filas editadas en los últimos COBRANZA_PAGO_DIAS.
COBRANZA_PROP_PAGO = os.getenv("COBRANZA_PROP_PAGO", "Pago hecho")
COBRANZA_VALOR_PAGADO = os.getenv("COBRANZA_VALOR_PAGADO", "aplicado")
COBRANZA_PAGO_DIAS = int(os.getenv("COBRANZA_PAGO_DIAS", "60"))
# Los avisos de la misma póliza dentro de estos días van al mismo ticket (Allianz reintenta y avisa cada vez).
COBRANZA_AGRUPAR_DIAS = int(os.getenv("COBRANZA_AGRUPAR_DIAS", "30"))

# Etapa 2 — proceso corto y trámites (docs/PLAN_ETAPA2_CORTO_TRAMITES.md). Qué procesos maneja el
# motor por etapa: "largo" (Etapa 1) → sumar "corto" y "tramite". Los que no están siguen con el
# motor viejo.
MOTOR_ETAPAS_PROCESOS = _csv("MOTOR_ETAPAS_PROCESOS", "largo")
# Recordatorio de pago del proceso corto (desde que Ceci aprueba la guía de aportación).
# Productos del proceso corto que llevan recordatorio de pago. Patrimonial y Elite no: el cliente
# manda el comprobante por su cuenta (a cliente.inversion@ o al ticket), según la guía de Ceci.
# Ninguno por defecto: OptiMaxx Plus se cobra en automático (Ceci, 29/10); el atraso lo avisa Allianz.
RECORDATORIO_PAGO_PRODUCTOS = _csv("RECORDATORIO_PAGO_PRODUCTOS", "")
# Productos del proceso corto SIN guía de aportación: OptiMaxx Plus se cobra en automático desde la primera y
# Allianz ya le avisa al cliente (Ceci, 17/11).
GUIA_SIN_PRODUCTOS = _csv("GUIA_SIN_PRODUCTOS", "plu3")
RECORDATORIO_PAGO_HORAS_HABILES = int(os.getenv("RECORDATORIO_PAGO_HORAS_HABILES",
                                                str(RECORDATORIO_HORAS_HABILES)))
# Aprobación de la guía de aportación por Telegram. Sin token/chat (o apagado) se aprueba desde el
# panel. Es un canal interno (solo Ceci): no depende de DRY_RUN; lo que sale al cliente sí.
TELEGRAM_APROBACIONES = _bool("TELEGRAM_APROBACIONES", "false")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
# Chats que aprueban (Ceci y Jime, que la reemplaza en todo — 17/11): uno o varios separados por coma.
TELEGRAM_CECI_CHAT_ID = os.getenv("TELEGRAM_CECI_CHAT_ID", "")


def telegram_chats() -> list[str]:
    return [c.strip() for c in str(TELEGRAM_CECI_CHAT_ID or "").split(",") if c.strip()]


# Vigía del intake (01/12): si pasan más de INTAKE_ALERTA_MIN sin leer la casilla, aviso por Telegram a estos chats
# (los técnicos, no Ceci/Jime). Mismo bot; el chat id sale escribiéndole /start. Vacío = solo log de error.
TELEGRAM_ALERTAS_CHAT_ID = os.getenv("TELEGRAM_ALERTAS_CHAT_ID", "")
INTAKE_ALERTA_MIN = int(os.getenv("INTAKE_ALERTA_MIN", "30"))


def telegram_alertas_chats() -> list[str]:
    return [c.strip() for c in str(TELEGRAM_ALERTAS_CHAT_ID or "").split(",") if c.strip()]

# Intervalo de polling IMAP (segundos).
POLL_SEGUNDOS = int(os.getenv("POLL_SEGUNDOS", "90"))


def hay_imap() -> bool:
    return bool(IMAP_HOST and IMAP_USER and IMAP_PASSWORD)


def hay_gmail_api() -> bool:
    """True si ya se autorizó la Gmail API (token en env var o en archivo)."""
    return bool(GOOGLE_TOKEN.strip()) or Path(GOOGLE_TOKEN_JSON).is_file()


def hay_gmail_lectura() -> bool:
    """True si hay token de la casilla de lectura aparte (integraciones@)."""
    return bool(GMAIL_LECTURA_TOKEN.strip()) or Path(GMAIL_LECTURA_TOKEN_JSON).is_file()


def hay_smtp() -> bool:
    return bool(SMTP_HOST and SMTP_USER and SMTP_PASSWORD)


def hay_llm() -> bool:
    return bool(OPENAI_API_KEY)


def hay_db() -> bool:
    return bool(DATABASE_URL)


def hay_notion() -> bool:
    return bool(NOTION_TOKEN)


def hay_wati() -> bool:
    return bool(WATI_API_URL and WATI_API_TOKEN)


def hay_telegram() -> bool:
    """Aprobaciones por Telegram encendidas y configuradas."""
    return bool(TELEGRAM_APROBACIONES and TELEGRAM_BOT_TOKEN and telegram_chats())


def hay_bot_telegram() -> bool:
    """Bot encendido aunque falten los chats: así contesta "/start" con el chat id para configurarlos."""
    return bool(TELEGRAM_APROBACIONES and TELEGRAM_BOT_TOKEN)


def correo_clientes_allianz(producto) -> str:
    """Correo de Servicio al Cliente de Allianz al que el cliente manda sus trámites (Ceci, 17/11): OptiMaxx Plus →
    cliente.optimaxx@, Elite y Patrimonial → cliente.inversion@. Vacío si el producto no tiene (lo ve Ceci)."""
    import json
    try:
        m = {**CORREOS_CLIENTES_ALLIANZ_DEFAULT,
             **(json.loads(CORREOS_CLIENTES_ALLIANZ) if CORREOS_CLIENTES_ALLIANZ else {})}
    except Exception:  # noqa: BLE001
        m = dict(CORREOS_CLIENTES_ALLIANZ_DEFAULT)
    return m.get(str(producto or "").strip().upper(), "")


def ejecutivo_de(producto) -> str:
    """Correo del ejecutivo de Allianz del producto (vacío si no hay uno asignado)."""
    import json
    try:
        m = {**EJECUTIVOS_ALLIANZ_DEFAULT, **(json.loads(EJECUTIVOS_ALLIANZ) if EJECUTIVOS_ALLIANZ else {})}
    except Exception:  # noqa: BLE001
        m = dict(EJECUTIVOS_ALLIANZ_DEFAULT)
    return m.get(str(producto or "").strip().upper(), "")


def directorio_allianz(clave: str) -> str:
    """Correo de Allianz para un trámite (del directorio); si no está, cae a ALLIANZ_DEST."""
    import json
    try:
        m = json.loads(ALLIANZ_DIRECTORIO) if ALLIANZ_DIRECTORIO else {}
    except Exception:  # noqa: BLE001
        m = {}
    return m.get(clave) or ALLIANZ_DEST
