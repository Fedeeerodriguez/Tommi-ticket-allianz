"""Botón 'Re-exigir a Allianz' del panel: el agente redacta, Ceci revisa y recién entonces se encola el envío."""
import pytest
from fastapi.testclient import TestClient

from app import api, config
from app.db.repo import RepositorioSQLite

CUERPO = "Estimados, solicitamos confirmar el estatus del ticket 55 y adjuntar la póliza emitida. Quedamos atentos."


@pytest.fixture
def cli(tmp_path, monkeypatch):
    for k, v in (("DRY_RUN", True), ("API_TOKEN", ""), ("OPENAI_API_KEY", "")):
        monkeypatch.setattr(config, k, v)
    repo = RepositorioSQLite(str(tmp_path / "t.sqlite"))
    monkeypatch.setattr(api, "_repo", repo)
    return TestClient(api.app), repo


def test_borrador_no_guarda_ni_envia_nada(cli, monkeypatch):
    c, repo = cli
    tk = repo.crear_ticket({"nro_ticket": "55", "estado": "esperando_allianz", "cliente_nombre": "Ana Pérez"})
    vistos = {}

    def falso(ctx, mensaje_allianz="", instruccion=""):
        vistos.update(ctx=ctx, instruccion=instruccion)
        return {"cuerpo_allianz": CUERPO, "fuera_de_tema": True, "nota_asertividad": "faltó la póliza",
                "tramite_resuelto": False}
    monkeypatch.setattr("app.agentes.redactar_allianz", falso)
    r = c.post(f"/api/tickets-allianz/{tk}/reexigir/borrador", json={"instruccion": "pedí la póliza"})
    assert r.status_code == 200 and r.json()["cuerpo"] == CUERPO and r.json()["nota"] == "faltó la póliza"
    assert vistos["instruccion"] == "pedí la póliza" and vistos["ctx"]["nro_ticket"] == "55"
    assert repo.listar_acciones(ticket_id=tk) == []


def test_borrador_sin_ia_o_descartado_avisa(cli, monkeypatch):
    c, repo = cli
    tk = repo.crear_ticket({"nro_ticket": "55", "estado": "esperando_allianz"})
    monkeypatch.setattr("app.agentes.redactar_allianz", lambda *a, **k: None)
    assert c.post(f"/api/tickets-allianz/{tk}/reexigir/borrador", json={}).status_code == 503
    monkeypatch.setattr("app.agentes.redactar_allianz",
                        lambda *a, **k: {"cuerpo_allianz": None, "descartado": "inventa nombres"})
    assert c.post(f"/api/tickets-allianz/{tk}/reexigir/borrador", json={}).status_code == 422
    assert c.post("/api/tickets-allianz/9999/reexigir/borrador", json={}).status_code == 404


def test_enviar_encola_con_el_visto_bueno_de_ceci_y_no_se_apila(cli):
    c, repo = cli
    tk = repo.crear_ticket({"nro_ticket": "55", "estado": "esperando_allianz"})
    assert c.post(f"/api/tickets-allianz/{tk}/reexigir", json={"cuerpo": "corto"}).status_code == 400
    r = c.post(f"/api/tickets-allianz/{tk}/reexigir", json={"cuerpo": CUERPO, "usuario": "Ceci"})
    assert r.status_code == 200 and r.json()["estado"] == "sugerida"
    a = repo.listar_acciones(ticket_id=tk)[0]
    assert a["tipo_accion"] == "enviar_a_allianz" and a["canal"] == "email"
    assert "panel:Ceci" in str(a["resultado"]) and CUERPO in str(a["payload"])
    assert c.post(f"/api/tickets-allianz/{tk}/reexigir", json={"cuerpo": CUERPO}).status_code == 409
