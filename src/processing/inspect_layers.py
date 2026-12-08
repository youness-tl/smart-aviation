"""Contrôles des couches Silver et Gold (utilisé par scripts/test-phase3.ps1).

Lancement : scripts/spark-job.ps1 src/processing/inspect_layers.py
Chaque ligne commence par INSPECT pour être facile à filtrer.
"""
import sys

from pyspark.sql import functions as F

from src.processing.feature_contract import FEATURE_COLUMNS, FORBIDDEN_FEATURES
from src.processing.spark_common import GOLD, SILVER, spark_session, table_exists


def show(msg: str) -> None:
    print(f"INSPECT {msg}", flush=True)


def main() -> int:
    spark = spark_session("inspect_layers")
    for table in ("flights_bts", "weather_hourly", "flights_live", "weather_live", "sensor_readings",
                  "bookings_reservations", "bookings_vols", "bookings_passagers"):
        path = f"{SILVER}/{table}"
        show(f"silver.{table} rows={spark.read.format('delta').load(path).count() if table_exists(spark, path) else -1}")

    flights = spark.read.format("delta").load(f"{SILVER}/flights_bts")
    dup = flights.groupBy("flight_date", "airline_iata", "flight_number", "dep_iata").count().filter("count > 1").count()
    show(f"silver.flights_bts duplicate_keys={dup}")
    show(f"silver.flights_bts negative_dep_delay={flights.filter('dep_delay < 0').count()}")
    show(f"silver.flights_bts null_sched_dep_utc={flights.filter('sched_dep_utc IS NULL').count()}")

    q_path = f"{SILVER}/quarantine_flights_bts"
    if table_exists(spark, q_path):
        reasons = (spark.read.format("delta").load(q_path).select(F.explode("quarantine_reasons").alias("r"))
                   .groupBy("r").count().orderBy(F.desc("count")).collect())
        show("silver.quarantine_flights_bts reasons=" + ",".join(f"{r['r']}:{r['count']}" for r in reasons))

    gold = spark.read.format("delta").load(f"{GOLD}/features_ml")
    n = gold.count()
    show(f"gold.features_ml rows={n} columns={len(gold.columns)}")
    show(f"gold.features_ml forbidden_features={sorted(FORBIDDEN_FEATURES & set(FEATURE_COLUMNS))}")
    show(f"gold.features_ml missing_features={sorted(set(FEATURE_COLUMNS) - set(gold.columns))}")
    nulls = gold.select([F.avg(F.col(c).isNull().cast("int")).alias(c) for c in FEATURE_COLUMNS]).first().asDict()
    show("gold.features_ml null_rate " + " ".join(f"{c}={nulls[c]:.3f}" for c in FEATURE_COLUMNS))
    stats = gold.agg(F.avg("is_delayed").alias("delay_rate"), F.min("delay_minutes").alias("min_delay_minutes"),
                     F.sum((F.col("dep_weather_group") == "inconnu").cast("int")).alias("no_dep_weather"),
                     F.max("traffic_index").alias("max_traffic")).first()
    show(f"gold.features_ml delay_rate={stats['delay_rate']:.4f} min_delay_minutes={stats['min_delay_minutes']} "
         f"dep_weather_coverage={1 - stats['no_dep_weather'] / n:.4f} max_traffic_index={stats['max_traffic']:.2f}")
    causes = gold.filter("is_delayed = 1").groupBy("delay_cause").count().orderBy(F.desc("count")).collect()
    show("gold.features_ml delay_causes=" + ",".join(f"{r['delay_cause']}:{r['count']}" for r in causes))
    spark.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
