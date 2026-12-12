"""Couche de service de l'API : charge dans PostgreSQL ce dont l'API a besoin pour répondre vite, sans Spark.

1. Statistiques récentes (même définition que la couche Gold, valeurs du dernier jour connu de chaque clé) :
   serving_origin_stats (retard moyen 7 j par aéroport de départ), serving_route_stats (par route),
   serving_airline_stats (taux d'annulation et de retard 7 j par compagnie), serving_traffic (traffic_index médian par
   aéroport et heure UTC)
2. Segmentation et recommandations (sorties Parquet de src/ml/passenger_segmentation.py) :
   passenger_segments, passenger_recommendations
3. Métriques de segmentation dans MLflow (expérience smart-aviation-segmentation, tag synthetic_data)
4. Cube analytique Gold (sortie Parquet de src/processing/gold_cube.py) : gold_cube_retards (Superset, API)

Chaque table est remplacée dans une transaction (TRUNCATE + INSERT) : l'API ne voit jamais d'état partiel.
Lancement : python -m src.serving.build_serving   (tâche Airflow serving du DAG quotidien)
"""
import json
import sys

import pandas as pd

from src.ingestion.common import DATA_DIR, get_logger
from src.orchestration.tasks import pg_connect

log = get_logger("serving")
SERVING = DATA_DIR / "processed" / "serving"
SEGMENTATION_METRICS = DATA_DIR / "processed" / "metrics" / "segmentation.json"

DDL = """
CREATE TABLE IF NOT EXISTS serving_origin_stats (dep_iata VARCHAR(5) PRIMARY KEY, avg_dep_delay_7d DOUBLE PRECISION,
    as_of DATE);
CREATE TABLE IF NOT EXISTS serving_route_stats (dep_iata VARCHAR(5), arr_iata VARCHAR(5),
    avg_delay_7d DOUBLE PRECISION, as_of DATE, PRIMARY KEY (dep_iata, arr_iata));
CREATE TABLE IF NOT EXISTS serving_airline_stats (airline_iata VARCHAR(5) PRIMARY KEY,
    cancellation_rate_7d DOUBLE PRECISION, as_of DATE);
ALTER TABLE serving_airline_stats ADD COLUMN IF NOT EXISTS delay_rate_7d DOUBLE PRECISION;
ALTER TABLE serving_airline_stats ADD COLUMN IF NOT EXISTS n_flights_7d INT;
CREATE TABLE IF NOT EXISTS serving_traffic (dep_iata VARCHAR(5), hour_utc INT, traffic_index DOUBLE PRECISION,
    PRIMARY KEY (dep_iata, hour_utc));
CREATE TABLE IF NOT EXISTS passenger_segments (passager_id INT PRIMARY KEY, segment VARCHAR(60), cluster INT,
    profile JSONB, updated_at TIMESTAMP DEFAULT NOW());
CREATE TABLE IF NOT EXISTS passenger_recommendations (passager_id INT, rank INT, destination VARCHAR(5),
    score DOUBLE PRECISION, PRIMARY KEY (passager_id, rank));
CREATE TABLE IF NOT EXISTS gold_cube_retards (compagnie VARCHAR(5), aeroport_depart VARCHAR(5), jour_semaine VARCHAR(20),
    periode VARCHAR(30), meteo_depart VARCHAR(20), niveau INT NOT NULL, dimensions VARCHAR(80) NOT NULL, vols INT,
    annules INT, taux_annulation DOUBLE PRECISION, vols_retardes INT, taux_retard DOUBLE PRECISION,
    retard_moyen_min DOUBLE PRECISION, retard_p90_min DOUBLE PRECISION, part_retard_meteo DOUBLE PRECISION);
CREATE INDEX IF NOT EXISTS gold_cube_retards_niveau ON gold_cube_retards (niveau);
COMMENT ON TABLE gold_cube_retards IS 'Cube Gold (Spark SQL GROUP BY CUBE) : retards et annulations sur 5 dimensions';
"""
CUBE_COLUMNS = ["compagnie", "aeroport_depart", "jour_semaine", "periode", "meteo_depart", "niveau", "dimensions",
                "vols", "annules", "taux_annulation", "vols_retardes", "taux_retard", "retard_moyen_min",
                "retard_p90_min", "part_retard_meteo"]


def latest(df: pd.DataFrame, keys: list[str], column: str) -> pd.DataFrame:
    """Valeur de la feature au dernier jour connu de chaque clé (moyenne des vols de ce jour)."""
    day = df.groupby(keys)["flight_date"].transform("max")
    last = df[df["flight_date"] == day]
    return last.groupby(keys).agg(value=(column, "mean"), as_of=("flight_date", "max")).reset_index().dropna()


def airline_delays(features: pd.DataFrame, days: int = 7) -> pd.DataFrame:
    """Taux de vols en retard (is_delayed) par compagnie sur les `days` derniers jours connus (site web)."""
    last = sorted(features["flight_date"].unique())[-days:]
    recent = features[features["flight_date"].isin(last)]
    grouped = recent.groupby("airline_iata")
    return grouped.agg(delay_rate=("is_delayed", "mean"), n_flights=("is_delayed", "size")).reset_index()


def stats_tables(features: pd.DataFrame) -> dict[str, tuple[list[str], list[tuple]]]:
    origin = latest(features, ["dep_iata"], "avg_dep_delay_7d_origin")
    route = latest(features, ["dep_iata", "arr_iata"], "avg_delay_7d_route")
    airline = latest(features, ["airline_iata"], "cancellation_rate_7d_airline").merge(
        airline_delays(features), on="airline_iata", how="left")
    hours = pd.to_datetime(features["sched_dep_utc"]).dt.hour
    traffic = (features.assign(hour_utc=hours).groupby(["dep_iata", "hour_utc"])["traffic_index"].median()
               .reset_index().dropna())
    return {
        "serving_origin_stats": (["dep_iata", "avg_dep_delay_7d", "as_of"],
                                 list(origin[["dep_iata", "value", "as_of"]].itertuples(index=False))),
        "serving_route_stats": (["dep_iata", "arr_iata", "avg_delay_7d", "as_of"],
                                list(route[["dep_iata", "arr_iata", "value", "as_of"]].itertuples(index=False))),
        "serving_airline_stats": (["airline_iata", "cancellation_rate_7d", "as_of", "delay_rate_7d", "n_flights_7d"],
                                  [(a, float(v), d, float(r), int(n)) for a, v, d, r, n in
                                   airline[["airline_iata", "value", "as_of", "delay_rate", "n_flights"]]
                                   .itertuples(index=False)]),
        "serving_traffic": (["dep_iata", "hour_utc", "traffic_index"],
                            [(d, int(h), float(t)) for d, h, t in traffic.itertuples(index=False)]),
    }


def segment_tables() -> dict[str, tuple[list[str], list[tuple]]]:
    if not (SERVING / "segments").exists():
        log.warning("no_segments", hint="lancer src/ml/passenger_segmentation.py")
        return {}
    seg = pd.read_parquet(SERVING / "segments")
    recs = pd.read_parquet(SERVING / "recommendations")
    profile_cols = [c for c in seg.columns if c not in ("passager_id", "cluster", "segment")]
    rows = [(int(r.passager_id), r.segment, int(r.cluster),
             json.dumps({c: round(float(getattr(r, c)), 3) for c in profile_cols})) for r in seg.itertuples()]
    return {
        "passenger_segments": (["passager_id", "segment", "cluster", "profile"], rows),
        "passenger_recommendations": (["passager_id", "rank", "destination", "score"],
                                      [(int(a), int(b), c, float(d)) for a, b, c, d in
                                       recs[["passager_id", "rank", "destination", "score"]].itertuples(index=False)]),
    }


def cube_table() -> dict[str, tuple[list[str], list[tuple]]]:
    if not (SERVING / "cube_retards").exists():
        log.warning("no_cube", hint="lancer src/processing/gold_cube.py")
        return {}
    cube = pd.read_parquet(SERVING / "cube_retards", columns=CUBE_COLUMNS)
    cube = cube.astype(object).where(cube.notna(), None)
    return {"gold_cube_retards": (CUBE_COLUMNS, [tuple(r) for r in cube.itertuples(index=False)])}


def replace_tables(tables: dict) -> dict[str, int]:
    from psycopg2.extras import execute_values

    with pg_connect() as conn, conn.cursor() as cur:
        cur.execute(DDL)
        for table, (cols, rows) in tables.items():
            cur.execute(f"TRUNCATE {table}")    # nosec B608 - noms de tables fixes, définis ci-dessus
            if rows:
                execute_values(cur, f"INSERT INTO {table} ({', '.join(cols)}) VALUES %s", rows)  # nosec B608
    return {t: len(rows) for t, (_, rows) in tables.items()}


def log_segmentation() -> None:
    if not SEGMENTATION_METRICS.exists():
        return
    from src.ml import common

    m = json.loads(SEGMENTATION_METRICS.read_text(encoding="utf-8"))
    mlflow = common.setup_mlflow("smart-aviation-segmentation")
    with mlflow.start_run(run_name="kmeans_als"):
        mlflow.set_tags({"synthetic_data": str(m.get("synthetic_data", True)).lower(), "git_commit": common.git_commit(),
                         "model_family": "spark-mllib"})
        seg, als = m["segmentation"], m["als"]
        mlflow.log_params({"k": seg["k"], "n_passengers": m["n_passengers"], "n_trips": m["n_trips"]})
        mlflow.log_metrics({"silhouette": seg["silhouette"], "hit_rate_at_3": als["hit_rate_at_3"],
                            "popularity_hit_rate_at_3": als["popularity_hit_rate_at_3"],
                            **({"adjusted_rand_vs_simulator": seg["adjusted_rand_vs_simulator"]}
                               if seg.get("adjusted_rand_vs_simulator") is not None else {})})
        mlflow.log_dict(m, "segmentation.json")


def main() -> int:
    from src.ml.common import load_features

    tables = stats_tables(load_features())
    tables.update(segment_tables())
    tables.update(cube_table())
    counts = replace_tables(tables)
    log_segmentation()
    log.info("serving_loaded", **counts)
    return 0


if __name__ == "__main__":
    sys.exit(main())
