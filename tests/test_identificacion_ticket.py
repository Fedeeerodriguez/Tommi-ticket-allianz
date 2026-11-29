"""Cada correo va al ticket de SU caso (29/11, lista de Ceci: 2681398, 2681864, 2676722, 2667920…).

Pasaba: integraciones@ contaba como 'el cliente' de todo lo que llega ahí, entonces un correo de una ejecutiva
sin n° de ticket ("RE: Cambio de agente / … / PLU3 / 348565") se pegaba al último ticket abierto, de otro caso.
"""
import pytest

from app import config
from app.db.repo import RepositorioSQLite
from app.enriquecimiento import identificar as ident_mod
from app.extraccion import extraer
from app.grafo import construir_grafo
from app.models import Correo

from test_motor_etapas import fila, notion

INTEGRACIONES = "integraciones@babilonia.ai"
SISTEMA = "allianz.mexico@allianz.com.mx"
EJECUTIVA = "ejecutiva.prueba@allianz.com.mx"
ASESOR = "asesor.prueba@gmail.com"

ACUSE = ("[Allianz México Ticket-2681398] Sistema escribió un mensaje",
         "Nuevo mensaje\nSISTEMA escribió un mensaje en [EXT] ACTUALIZACION SISTEMA / CANCELACION POLIZA VIPP 120406:\n"
         "Estimado cliente, esta es una respuesta automática para confirmar que hemos recibido su solicitud.")
CAMBIO_AGENTE = ("RE: Cambio de agente / Cliente Prueba / PLU3 / 348565",
                 "Internal\n\nHola buen día\nSe confirma de recibido, continuamos con el proceso.\n\nSaludos.")


def correo(mid, asunto, cuerpo, remitente=SISTEMA, para=(INTEGRACIONES,), cc=()):
    return Correo(mid, remitente, remitente.split("@")[1], list(para), list(cc), asunto, cuerpo)


@pytest.fixture
def grafo(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "NOTION_TOKEN", "")
    monkeypatch.setattr(config, "OPENAI_API_KEY", "")
    monkeypatch.setattr(config, "DRY_RUN", True)
    monkeypatch.setattr(config, "PANEL_URL", "")
    monkeypatch.setattr(ident_mod, "_buscador_notion", lambda: notion(fila()))
    repo = RepositorioSQLite(str(tmp_path / "t.sqlite"))
    return repo, construir_grafo(repo)


def _ticket(out):
    return out.get("ticket_id")


def test_integraciones_no_es_el_cliente():
    ent = extraer(correo("m1", *CAMBIO_AGENTE, remitente=EJECUTIVA))
    assert ent.get("cliente_correo") is None
    ent = extraer(correo("m2", *CAMBIO_AGENTE, remitente=EJECUTIVA, para=("admin@babilonia.ai",)))
    assert ent.get("cliente_correo") is None


@pytest.mark.parametrize("motor", [False, True])
def test_correo_de_ejecutiva_sin_numero_no_se_pega_al_ultimo_ticket(grafo, monkeypatch, motor):
    monkeypatch.setattr(config, "MOTOR_ETAPAS", motor)
    repo, g = grafo
    tk = _ticket(g.invoke({"correo": correo("m1", *ACUSE), "despachar": False}))
    assert repo.obtener_ticket(tk)["nro_ticket"] == "2681398"
    out = g.invoke({"correo": correo("m2", *CAMBIO_AGENTE, remitente=EJECUTIVA), "despachar": False})
    assert _ticket(out) != tk
    asuntos = [c["asunto"] for c in repo.listar_correos(tk)]
    assert asuntos == [ACUSE[0]]


def test_correo_de_allianz_no_se_une_por_el_asesor_en_copia(grafo, monkeypatch):
    """El asesor tiene varios casos abiertos: que esté en copia no dice de cuál es el correo."""
    monkeypatch.setattr(config, "MOTOR_ETAPAS", True)
    repo, g = grafo
    tk = _ticket(g.invoke({"correo": correo("m1", *ACUSE, para=(ASESOR,), cc=(INTEGRACIONES,)), "despachar": False}))
    out = g.invoke({"correo": correo("m2", "RE: Continúa pendiente el acceso al portal",
                                     "Buen día, tu información ha sido actualizada, ya tienes acceso al portal.",
                                     remitente=EJECUTIVA, para=(ASESOR,), cc=(INTEGRACIONES,)),
                    "despachar": False})
    assert _ticket(out) and _ticket(out) != tk


def test_numero_nuevo_no_cae_en_un_ticket_sin_numero_de_la_misma_poliza(grafo, monkeypatch):
    monkeypatch.setattr(config, "MOTOR_ETAPAS", False)
    repo, g = grafo
    viejo = repo.crear_ticket({"poliza": "PLU3-264619", "estado": "abierto", "asunto_hilo": "Cambio de aportaciones"})
    out = g.invoke({"correo": correo("m1", "[Allianz México Ticket-2459506] Sistema escribió un mensaje",
                                     "Recibimos su solicitud de la póliza PLU3-264619.", ), "despachar": False})
    assert _ticket(out) != viejo
    assert repo.obtener_ticket(viejo)["nro_ticket"] in (None, "")
    assert repo.obtener_ticket(_ticket(out))["nro_ticket"] == "2459506"
