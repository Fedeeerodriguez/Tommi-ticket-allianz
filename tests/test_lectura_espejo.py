"""Lectura de Emisiones y Cobranzas desde el espejo de Notion (sin red: el espejo y Notion se simulan)."""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import pytest

from app import config
from app.rieles import espejo as esp
from app.rieles import notion as rn

ESQUEMA = {"Número de Póliza": "rich_text", "Número de Solicitud": "number", "Nombre Cliente": "rich_text",
           "Correo Cliente": "rich_text", "Teléfono Cliente": "rollup", "Correo Asesor": "rich_text",
           "Teléfono del Asesor": "rollup", "Asesor DAF": "people", "Producto (nombre)": "rollup",
           "Estado": "select", "Etiquetas": "multi_select"}


def _base(atraso=60, estado="ok"):
    return {"slug": "emisiones", "db_id": "db-emi", "estado": estado, "esquema": ESQUEMA,
            "ultimo_sync": datetime.now(timezone.utc) - timedelta(seconds=atraso)}


def _fila(**props):
    base = {"Número de Póliza": "PLU3-429083", "Nombre Cliente": "Ana Prueba", "Correo Cliente": "ana@mail.com",
            "Teléfono Cliente": "+52 999 111 2222", "Correo Asesor": "ase@babilonia.ai",
            "Teléfono del Asesor": ["9991234567"], "Asesor DAF": [{"id": "u1", "name": "Daf Uno"}],
            "Producto (nombre)": "OptiMaxx Plus", "Estado": "Activo", "Número de Solicitud": 5511}
    base.update(props)
    return {"page_id": "11111111-1111-1111-1111-111111111111", "url": "u", "props": base,
            "last_edited_time": datetime.now(timezone.utc)}


@pytest.fixture(autouse=True)
def _entorno(monkeypatch):
    monkeypatch.setattr(config, "NOTION_DB_EMISIONES", "db-emi")
    monkeypatch.setattr(config, "NOTION_DB_COBRANZAS", "db-cob")
    monkeypatch.setattr(config, "ESPEJO_DATABASE_URL", "postgresql://x:y@h/z")
    monkeypatch.setattr(config, "LECTURA_ESPEJO", "espejo")
    monkeypatch.setattr(config, "NOTION_TOKEN", "")
    esp._bases.update({"t": 0.0, "por_db": {}})
    esp._caido_hasta = 0.0
    rn._cache_schema.clear()
    rn._cache_map.clear()
    rn._cache_db.clear()
    for k in esp._stats:
        esp._stats[k] = 0
    monkeypatch.setattr(rn, "_post", lambda *a, **k: pytest.fail("no debería pedirle nada a Notion"))
    monkeypatch.setattr(rn, "_get", lambda *a, **k: pytest.fail("no debería pedirle nada a Notion"))
    yield


def _falso(monkeypatch, filas, base=None):
    llamadas = []

    def ejecutar(sql, args=None, timeout_ms=8000):
        llamadas.append((sql, args))
        if "notion_espejo.bases" in sql:
            return [base or _base()]
        return filas
    monkeypatch.setattr(esp, "_ejecutar", ejecutar)
    return llamadas


# ---------------------------------------------------------------- traducción
@pytest.mark.parametrize("filt", [
    {"property": "Número de Póliza", "rich_text": {"contains": "429083"}},
    {"property": "Número de Solicitud", "number": {"equals": 5511}},
    {"property": "Nombre", "title": {"equals": "x"}},
    {"timestamp": "last_edited_time", "last_edited_time": {"on_or_after": "2026-12-01T00:00:00+00:00"}},
    {"and": [{"property": "A", "rich_text": {"contains": "x"}}, {"property": "B", "rich_text": {"contains": "y"}}]},
    None,
])
def test_los_filtros_traducen_con_tantos_parametros_como_marcadores(filt):
    sql, args = esp.traducir(filt)
    assert sql.count("%s") == len(args)


def test_lo_buscado_va_como_parametro_no_en_el_sql():
    sql, args = esp.traducir({"property": "N", "rich_text": {"contains": "x'; drop table t;--"}})
    assert "drop" not in sql and any("drop table" in str(a) for a in args)


def test_filtro_desconocido_se_avisa():
    with pytest.raises(esp.NoSoportado):
        esp.traducir({"property": "T", "formula": {"number": {"greater_than": 1}}})


# ---------------------------------------------------------------- lectura
def test_resolver_emision_por_poliza_sin_tocar_notion(monkeypatch):
    _falso(monkeypatch, [_fila()])
    r = rn.resolver_emision(poliza="PLU3-429083")
    assert r["found"] and r["poliza"] == "PLU3-429083" and r["cliente_correo"] == "ana@mail.com"
    assert r["telefono_asesor"] == "9991234567" and r["daf_nombre"] == "Daf Uno"
    assert r["producto"] == "OptiMaxx Plus"


def test_la_poliza_parecida_se_sigue_descartando(monkeypatch):
    # 'contains 1131' trae PLU3-421131: la verificación exacta de siempre sigue aplicando
    _falso(monkeypatch, [_fila(**{"Número de Póliza": "PLU3-421131"})])
    assert rn.resolver_emision(poliza="GMLI-1131") == {}


def test_por_numero_de_solicitud(monkeypatch):
    llamadas = _falso(monkeypatch, [_fila()])
    r = rn.resolver_emision(nro_solicitud="5511")
    assert r["found"] and r["nro_solicitud"] == 5511
    assert 5511.0 in llamadas[-1][1]


def test_buscar_emisiones_dice_si_hay_mas(monkeypatch):
    _falso(monkeypatch, [_fila(), _fila(), _fila()])
    filas, mas = rn.buscar_emisiones("cliente_correo", "contains", "ana@mail.com", page_size=2)
    assert len(filas) == 2 and mas is True


def test_polizas_pagadas_desde_cobranzas(monkeypatch):
    base = {"slug": "cobranzas", "db_id": "db-cob", "estado": "ok", "ultimo_sync": datetime.now(timezone.utc),
            "esquema": {"Póliza": "title", "Pago hecho": "select"}}
    cobranza = {"page_id": "22222222-2222-2222-2222-222222222222", "url": "u", "last_edited_time": None,
                "props": {"Póliza": "PLU3-429083", "Pago hecho": "aplicado"}}
    otra = {"page_id": "33333333-3333-3333-3333-333333333333", "url": "u", "last_edited_time": None,
            "props": {"Póliza": "PLU3-111111", "Pago hecho": "pendiente"}}
    _falso(monkeypatch, [cobranza, otra], base=base)
    assert rn.polizas_pagadas(["PLU3-429083", "PLU3-111111"]) == {"PLU3-429083"}


# ---------------------------------------------------------------- respaldo
def _notion_responde(monkeypatch, paginas):
    monkeypatch.setattr(config, "NOTION_TOKEN", "t")
    monkeypatch.setattr(rn, "_post", lambda url, body: {"results": paginas, "has_more": False})
    monkeypatch.setattr(rn, "_get", lambda url: {"properties": {n: {"type": t} for n, t in ESQUEMA.items()}})


def _pagina_notion():
    return {"id": "n1", "properties": {
        "Número de Póliza": {"type": "rich_text", "rich_text": [{"plain_text": "PLU3-429083"}]},
        "Correo Cliente": {"type": "rich_text", "rich_text": [{"plain_text": "ana@mail.com"}]}}}


def test_si_el_espejo_esta_atrasado_se_usa_notion(monkeypatch):
    _falso(monkeypatch, [_fila()], base=_base(atraso=7200))
    _notion_responde(monkeypatch, [_pagina_notion()])
    assert rn.resolver_emision(poliza="PLU3-429083")["emision_id"] == "n1"


def test_si_el_espejo_se_cae_se_usa_notion_y_no_se_insiste(monkeypatch):
    def roto(*a, **k):
        raise RuntimeError("sin conexión")
    monkeypatch.setattr(esp, "_ejecutar", roto)
    _notion_responde(monkeypatch, [_pagina_notion()])
    assert rn.resolver_emision(poliza="PLU3-429083")["emision_id"] == "n1"
    assert esp.stats()["errores"] == 1
    rn.resolver_emision(poliza="PLU3-429083")
    assert esp.stats()["errores"] == 1  # durante 20 s ni lo intenta


def test_en_modo_notion_no_se_toca_el_espejo(monkeypatch):
    monkeypatch.setattr(config, "LECTURA_ESPEJO", "notion")
    monkeypatch.setattr(esp, "_ejecutar", lambda *a, **k: pytest.fail("no debe usarse"))
    _notion_responde(monkeypatch, [_pagina_notion()])
    assert rn.resolver_emision(poliza="PLU3-429083")["emision_id"] == "n1"


# ---------------------------------------------------------------- sombra
def test_en_sombra_responde_notion_y_compara_con_el_espejo(monkeypatch):
    monkeypatch.setattr(config, "LECTURA_ESPEJO", "sombra")
    _falso(monkeypatch, [_fila()])
    _notion_responde(monkeypatch, [_pagina_notion()])
    r = rn.resolver_emision(poliza="PLU3-429083")
    assert r["emision_id"] == "n1"  # lo que responde es Notion
    for _ in range(100):
        if esp.stats()["comparadas"]:
            break
        time.sleep(0.02)
    s = esp.stats()
    assert s["comparadas"] == 1 and s["distintas"] == 1  # el id de la página y otros campos difieren


# ---------------------------------------------------------------- valores
@pytest.mark.parametrize("v,t,esperado", [
    ("hola", "rich_text", "hola"), ("", "rich_text", None), (None, "number", None), (5511, "number", 5511),
    (["a", "b"], "multi_select", "a, b"), ([{"id": "1", "name": "Ana"}], "people", "Ana"),
    (["9991234567", "x"], "rollup", "9991234567"), ({"start": "2026-01-01", "end": None}, "date", None),
    (["id1"], "relation", None), (True, "checkbox", True),
])
def test_valor_plano_igual_que_valor_de_notion(v, t, esperado):
    assert esp.valor_plano({"type": "plano", "plano": v, "tipo": t}) == esperado
