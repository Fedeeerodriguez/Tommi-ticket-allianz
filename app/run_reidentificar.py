"""Reintenta identificar cliente y asesor en los tickets abiertos que siguen sin identificar.

La identificación corre cuando entra un correo; si en ese momento no se pudo (Notion sin la fila, póliza escrita
con espacios en el asunto, nombre solo en el asunto), el ticket quedaba sin identificar hasta el próximo correo.
Usa las mismas reglas que el motor (no adivina) y no manda nada: solo completa el ticket y deja un evento.

    python -m app.run_reidentificar            # muestra qué pasaría
    python -m app.run_reidentificar --aplicar  # lo guarda
"""
from __future__ import annotations

import argparse
import collections

from app.db.repo import get_repo
from app.enriquecimiento.identificar import identificar, identificar_y_guardar

_CERRADOS = {"resuelto", "cerrado"}


def reidentificar(repo, aplicar: bool = False, buscar=None) -> dict:
    conteo: collections.Counter = collections.Counter()
    identificados = []
    for t in repo.listar_tickets(limite=5000, cobranza=False):  # la cobranza se identifica por su lado
        if t.get("identificado_por") or (t.get("estado") or "") in _CERRADOS:
            continue
        if aplicar:
            r = identificar_y_guardar(repo, t, {}, buscar=buscar)
        else:
            from app.clasificador.etapas import _poliza
            r = identificar(nro_solicitud=t.get("nro_solicitud"),
                            poliza=t.get("poliza") or _poliza(t.get("titulo_hilo") or ""),
                            cliente=t.get("cliente_nombre"), asunto=t.get("titulo_hilo"), buscar=buscar)
        conteo[r.estado] += 1
        if r.ok:
            identificados.append({"ticket": t["id"], "via": r.via, "motivo": r.motivo})
    return {"aplicado": aplicar, "conteo": dict(conteo), "identificados": identificados}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--aplicar", action="store_true", help="guardar la identificación en los tickets")
    res = reidentificar(get_repo(), aplicar=ap.parse_args().aplicar)
    print(f"{'Guardado' if res['aplicado'] else 'Simulación'}: {res['conteo']}")
    for i in res["identificados"]:
        print(f"  ticket {i['ticket']}: {i['motivo']}")


if __name__ == "__main__":
    main()
