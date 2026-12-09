"""Panel (09/12): acciones archivadas fuera del panel, cliente buscado por el nombre del asunto y aviso sin la
contradicción "cliente sin identificar · <asunto con el nombre>"."""
import pytest
from fastapi.testclient import TestClient

from app import api, config
from app.acciones import mensajes_etapa
from app.clasificador.etapas import _poliza
from app.db.repo import RepositorioSQLite
from app.enriquecimiento.identificar import identificar, identificar_y_guardar

from test_identificar import fila, notion_falso


# ------------------------------------------------------------ póliza escrita con espacios en el asunto
@pytest.mark.parametrize("asunto, esperado", [
    ("APLICACION DE PAGO JUAN PEREZ / PLU3 - 4319630 / MENSUALIDAD", "PLU3-4319630"),
    ("ALTA DE CARGO PLU3 / 4319630", "PLU3-4319630"),
    ("PLU3-4319630", "PLU3-4319630"),
    ("GMMI 98577 MARTHA ZARATE URIBE N", None),      # solo un espacio: es la solicitud, no la póliza
])
def test_poliza_con_espacios_en_el_separador(asunto, esperado):
    assert _poliza(asunto) == esperado


# ------------------------------------------------------------ nombre dentro del asunto
NOTION = notion_falso([
    fila("María Teresa Gómez Ruiz", poliza="PLU3-555001"),
    fila("Juan Pérez", poliza="PLU3-555002"),                       # 2 palabras: no alcanza para decidir
    fila("Liliana Berenice Mena Gonzalez", tel="5511111111", asesor="a@b.ai"),
    fila("Liliana Berenice Mena Gonzalez", tel="5522222222", asesor="otro@b.ai"),  # homónima
])


def test_identifica_por_el_nombre_del_asunto():
    r = identificar(asunto="APLICACION DE MENSUALIDAD MARIA TERESA GOMEZ RUIZ", buscar=NOTION)
    assert r.ok and r.via == "nombre" and r.motivo == "por el nombre del asunto"
    assert r.datos["cliente_nombre"] == "María Teresa Gómez Ruiz"


def test_no_adivina_con_homonimos_ni_con_nombres_de_dos_palabras():
    assert not identificar(asunto="CAMBIO DE CONDUCTO LILIANA BERENICE MENA GONZALEZ", buscar=NOTION).ok
    assert not identificar(asunto="APLICACION DE PAGO JUAN PEREZ LOPEZ", buscar=NOTION).ok


def test_el_asunto_no_pisa_al_nombre_del_correo():
    # Si el correo trae nombre, manda el nombre (y su regla): el asunto no se usa.
    r = identificar(cliente="Otra Persona Distinta", asunto="PAGO MARIA TERESA GOMEZ RUIZ", buscar=NOTION)
    assert not r.ok


def test_identificar_y_guardar_usa_la_poliza_del_asunto(tmp_path):
    repo = RepositorioSQLite(str(tmp_path / "t.sqlite"))
    tk = repo.crear_ticket({"nro_ticket": "2600001", "estado": "abierto",
                            "titulo_hilo": "APLICACION DE PAGO / PLU3 - 555001"})
    r = identificar_y_guardar(repo, repo.obtener_ticket(tk), {}, buscar=NOTION)
    assert r.ok and r.via == "poliza"
    assert repo.obtener_ticket(tk)["identificado_por"] == "poliza"


# ------------------------------------------------------------ texto del aviso sin cliente
def test_aviso_sin_cliente_muestra_el_asunto_y_aclara_que_no_esta_en_notion():
    ctx = mensajes_etapa.contexto({"nro_ticket": "123", "proceso": "tramite",
                                   "titulo_hilo": "APLICACION DE PAGO JUAN PEREZ LOPEZ"}, {})
    assert ctx["cliente"] == "APLICACION DE PAGO JUAN PEREZ LOPEZ (cliente no está en Notion)"
    assert ctx["con_asunto"] == ""
    assert "cliente sin identificar" not in ctx["referencia"]
    assert mensajes_etapa._dato(ctx["cliente"]) == ""          # la guía no lo toma como nombre


def test_aviso_con_cliente_no_cambia():
    ctx = mensajes_etapa.contexto({"nro_ticket": "123", "proceso": "tramite", "cliente_nombre": "Ana Ruiz Paz",
                                   "titulo_hilo": "APLICACION DE PAGO"}, {})
    assert ctx["cliente"] == "Ana Ruiz Paz" and ctx["con_asunto"] == " · APLICACION DE PAGO"


# ------------------------------------------------------------ archivadas fuera del panel
@pytest.fixture
def cli(tmp_path, monkeypatch):
    for k, v in (("NOTION_TOKEN", ""), ("OPENAI_API_KEY", ""), ("DRY_RUN", True), ("API_TOKEN", "")):
        monkeypatch.setattr(config, k, v)
    repo = RepositorioSQLite(str(tmp_path / "t.sqlite"))
    monkeypatch.setattr(api, "_repo", repo)
    return TestClient(api.app), repo


def test_las_archivadas_no_se_ven_ni_cuentan(cli):
    c, repo = cli
    tk = repo.crear_ticket({"nro_ticket": "2600002", "estado": "abierto"})
    vieja = repo.crear_accion(tk, "avisar_ceci", "wati", {"mensaje": "viejo"}, estado="simulada")
    nueva = repo.crear_accion(tk, "avisar_ceci", "wati", {"mensaje": "nuevo"}, estado="simulada")
    repo.set_veredicto(vieja, api.ARCHIVADA, "Previa a las correcciones del 03/12/2026")
    r = c.get("/api/tickets-allianz").json()
    item = next(i for i in r["items"] if i["id"] == tk)
    assert [a["id"] for a in item["acciones"]] == [nueva]
    assert r["resumen"]["pendientes"] == 1


def test_comentario_de_ceci_se_guarda_con_la_calificacion(cli):
    c, repo = cli
    tk = repo.crear_ticket({"nro_ticket": "2600003", "estado": "abierto"})
    a = repo.crear_accion(tk, "avisar_ceci", "wati", {"mensaje": "x"}, estado="simulada")
    assert c.post(f"/api/tickets-allianz/accion/{a}/calificacion",
                  json={"calificacion": "pendiente", "nota": "Falta el número de póliza"}).status_code == 200
    item = next(i for i in c.get("/api/tickets-allianz").json()["items"] if i["id"] == tk)
    assert item["acciones"][0]["nota_revision"] == "Falta el número de póliza"


# ------------------------------------------------------------ reintento sobre los tickets abiertos
def test_reidentificar_simula_y_despues_guarda(tmp_path):
    from app.run_reidentificar import reidentificar
    repo = RepositorioSQLite(str(tmp_path / "t.sqlite"))
    a = repo.crear_ticket({"nro_ticket": "1", "estado": "abierto", "titulo_hilo": "PAGO MARIA TERESA GOMEZ RUIZ"})
    b = repo.crear_ticket({"nro_ticket": "2", "estado": "resuelto", "titulo_hilo": "PAGO MARIA TERESA GOMEZ RUIZ"})
    c = repo.crear_ticket({"nro_ticket": "3", "estado": "abierto", "titulo_hilo": "PAGO JUAN PEREZ LOPEZ"})
    sim = reidentificar(repo, aplicar=False, buscar=NOTION)
    assert [i["ticket"] for i in sim["identificados"]] == [a]
    assert repo.obtener_ticket(a)["identificado_por"] is None          # simular no guarda
    reidentificar(repo, aplicar=True, buscar=NOTION)
    assert repo.obtener_ticket(a)["identificado_por"] == "nombre"
    assert repo.obtener_ticket(a)["cliente_nombre"] == "María Teresa Gómez Ruiz"
    assert repo.obtener_ticket(b)["identificado_por"] is None          # cerrado: no se toca
    assert repo.obtener_ticket(c)["identificado_por"] is None          # no está en Notion: no se adivina
