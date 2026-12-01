"""La póliza sale solo del correo (Fede, 01/12): Notion no le pone a un correo la póliza de otro caso."""
import pytest

from app.enriquecimiento import notion

FILA = {"found": True, "poliza": "VIPP-96269", "nro_solicitud": 25287681, "cliente_nombre": "Cliente Notion",
        "cliente_correo": "persona@gmail.com", "asesor_correo": "asesor@babilonia.ai", "telefono_asesor": "5215550000"}


@pytest.fixture
def fila(monkeypatch):
    monkeypatch.setattr(notion, "_buscar", lambda ent: dict(FILA))


def test_cruce_por_correo_no_trae_la_poliza(fila):
    # Caso real: un Gmail que recibe los correos de Allianz de otros casos y tiene su propia póliza.
    d = notion.enriquecer({"cliente_correo": "persona@gmail.com"})
    assert d["poliza"] is None
    assert d["asesor_correo"] == "asesor@babilonia.ai"   # el resto del cruce sigue


def test_poliza_distinta_a_la_del_correo_no_la_pisa(fila):
    assert notion.enriquecer({"poliza": "SVIP-15922", "cliente_correo": "persona@gmail.com"})["poliza"] is None


def test_misma_poliza_queda_con_el_formato_de_notion(fila):
    assert notion.enriquecer({"poliza": "VIPP 96269"})["poliza"] == "VIPP-96269"


def test_mismo_numero_de_solicitud_si_trae_la_poliza(fila):
    # Avisos de emisión: no traen póliza, sí el n° de solicitud → la póliza de Notion es la de ese trámite.
    assert notion.enriquecer({"nro_solicitud": "25287681"})["poliza"] == "VIPP-96269"


def test_solicitud_distinta_no_trae_la_poliza(fila):
    assert notion.enriquecer({"nro_solicitud": "25290001", "cliente_correo": "persona@gmail.com"})["poliza"] is None


def test_sin_notion_no_rompe(monkeypatch):
    monkeypatch.setattr(notion, "_buscar", lambda ent: {})
    assert notion.enriquecer({"cliente_correo": "x@gmail.com"}) == {}
