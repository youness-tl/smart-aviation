"""Analyse et gouvernance exposées par l'API.

- GET /analytics/cube    : tranche du cube Gold (Spark SQL GROUP BY CUBE, table gold_cube_retards) ;
- GET /quality           : derniers résultats Great Expectations à l'entrée de Silver ;
- GET /catalog           : catalogue de métadonnées (src/governance/catalog.py).
"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query

from src.api import db
from src.ingestion.common import DATA_DIR

router = APIRouter()

DIMENSIONS = ["compagnie", "aeroport_depart", "jour_semaine", "periode", "meteo_depart"]
MEASURES = ["vols", "annules", "taux_annulation", "vols_retardes", "taux_retard", "retard_moyen_min",
            "retard_p90_min", "part_retard_meteo"]
SORTABLE = {"vols", "taux_retard", "taux_annulation", "retard_moyen_min", "retard_p90_min"}
GE_DIR = Path(DATA_DIR) / "quality" / "great_expectations"


def parse_dims(dims: str) -> list[str]:
    chosen = [d.strip() for d in dims.split(",") if d.strip()]
    unknown = [d for d in chosen if d not in DIMENSIONS]
    if unknown:
        raise HTTPException(422, f"dimension inconnue : {', '.join(unknown)} (possibles : {', '.join(DIMENSIONS)})")
    return [d for d in DIMENSIONS if d in chosen]          # ordre canonique = valeur de la colonne dimensions


@router.get("/analytics/cube")
def cube(dims: str = Query("compagnie", description="dimensions séparées par des virgules ('' = total général)"),
         compagnie: str | None = None, aeroport_depart: str | None = None, jour_semaine: str | None = None,
         periode: str | None = None, meteo_depart: str | None = None,
         sort: str = Query("vols"), min_vols: int = Query(30, ge=0), limit: int = Query(50, ge=1, le=500)):
    """Une « tranche » du cube : les cellules agrégées sur `dims`, filtrées (dice) sur les autres valeurs données."""
    chosen = parse_dims(dims)
    if sort not in SORTABLE:
        raise HTTPException(422, f"tri possible : {', '.join(sorted(SORTABLE))}")
    filters = {"compagnie": compagnie, "aeroport_depart": aeroport_depart, "jour_semaine": jour_semaine,
               "periode": periode, "meteo_depart": meteo_depart}
    where, params = ["dimensions = %s", "vols >= %s"], [",".join(chosen), min_vols]
    for col, value in filters.items():
        if value is not None:
            if col not in chosen:
                raise HTTPException(422, f"filtrer sur {col} demande de l'inclure dans dims")
            where.append(f"{col} = %s")
            params.append(value)
    sql = (f"SELECT {', '.join(chosen + MEASURES)} FROM gold_cube_retards WHERE {' AND '.join(where)} "  # nosec B608
           f"ORDER BY {sort} DESC NULLS LAST LIMIT %s")
    try:
        with db.cursor() as cur:
            cur.execute(sql, [*params, limit])
            names = [c.name for c in cur.description]
            rows = [dict(zip(names, r)) for r in cur.fetchall()]
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "cube indisponible (lancer gold_cube.py puis src.serving.build_serving)") from e
    return {"dimensions": chosen, "measures": MEASURES, "rows": rows,
            "source": "Gold cube_retards (Spark SQL GROUP BY CUBE, vols BTS)", "available_dimensions": DIMENSIONS}


def read_quality(folder: Path = GE_DIR) -> list[dict]:
    out = []
    for path in sorted(folder.glob("*/latest_*.json")):
        try:
            out.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return out


@router.get("/quality")
def quality():
    results = read_quality()
    return {"engine": "great_expectations", "gate_min_valid": 0.95, "validations": results,
            "all_passed": bool(results) and all(r["success"] for r in results if r["stage"] == "sortie")}


@router.get("/catalog")
def catalog():
    from src.governance import catalog as cat

    return cat.load()
