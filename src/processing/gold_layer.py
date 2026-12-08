"""Silver -> Gold : jeu de features ML (s3a://gold/features_ml) + manifeste du jeu de données.

Règles :
- uniquement des informations connues AVANT le décollage (pas de DEP_TIME, ARR_TIME, TAXI_OUT ni colonnes de cause) ;
- pas d'identité d'aéroport en feature (entraînement sur les États-Unis, prédiction sur CMN/CDG/ORY) ;
- agrégats glissants sur les 7 jours PRÉCÉDENTS (le jour du vol est exclu, sinon fuite de la cible) ;
- vols annulés ou déroutés exclus du jeu de retard (mais comptés dans le taux d'annulation et le trafic).
airline_iata reste une chaîne : le StringIndexer(handleInvalid="keep") est ajusté dans le pipeline
d'entraînement (Phase 4), pour qu'une compagnie inconnue (ex. AT, Royal Air Maroc) tombe dans la catégorie « autre ».

Lancement : spark-submit --packages <spark_common.PACKAGES> src/processing/gold_layer.py
Puis, sur l'hôte : python -m src.processing.register_dataset  (enregistre le manifeste dans MLflow)
"""
import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone

from pyspark.sql import Column, DataFrame, Window
from pyspark.sql import functions as F

from src.processing.feature_contract import (CATEGORICAL_FEATURES, FEATURE_COLUMNS, FORBIDDEN_FEATURES,  # noqa: F401
                                             ID_COLUMNS, NUMERIC_FEATURES, TARGET_COLUMNS)
from src.processing.spark_common import GOLD, SILVER, spark_session

WEATHER_MAP = {"wind_speed_10m": "wind_speed_kmh", "wind_gusts_10m": "wind_gusts_kmh",
               "precipitation": "precipitation_mm", "snowfall": "snowfall_cm", "cloud_cover": "cloud_cover_pct"}
CAUSES = {"carrier_delay": "carrier", "weather_delay": "weather", "nas_delay": "nas",
          "security_delay": "security", "late_aircraft_delay": "late_aircraft"}


def weather_group(code: Column) -> Column:
    """Code météo WMO -> groupe lisible."""
    return (F.when(code.isNull(), F.lit("inconnu"))
            .when(code <= 1, "clair")
            .when(code <= 3, "nuageux")
            .when(code.isin(45, 48), "brouillard")
            .when(code.between(51, 67) | code.between(80, 82), "pluie")
            .when(code.between(71, 77) | code.between(85, 86), "neige")
            .when(code.between(95, 99), "orage")
            .otherwise("autre"))


def nearest_hour(ts: Column) -> Column:
    return F.date_trunc("hour", ts + F.expr("INTERVAL 30 MINUTES"))


def rolling_7d(flights: DataFrame, keys: list[str], num: Column, den: Column, name: str) -> DataFrame:
    """Moyenne glissante sur les 7 jours précédant le vol (jour J exclu) : somme(num) / somme(den)."""
    daily = (flights.withColumn("day_num", F.datediff("flight_date", F.lit("1970-01-01")))
             .groupBy(*keys, "day_num").agg(F.sum(num).alias("_n"), F.sum(den).alias("_d")))
    w = Window.partitionBy(*keys).orderBy("day_num").rangeBetween(-7, -1)
    return (daily.withColumn(name, F.sum("_n").over(w) / F.sum("_d").over(w))
            .select(*keys, "day_num", name))


def traffic_index(flights: DataFrame) -> DataFrame:
    """Mouvements prévus (départs + arrivées) de l'aéroport dans l'heure / 90e centile horaire de l'aéroport."""
    moves = (flights.select(F.col("dep_iata").alias("airport"), F.date_trunc("hour", "sched_dep_utc").alias("hour"))
             .unionByName(flights.select(F.col("arr_iata").alias("airport"),
                                         F.date_trunc("hour", "sched_arr_utc").alias("hour")))
             .groupBy("airport", "hour").count())
    p90 = moves.groupBy("airport").agg(F.percentile_approx("count", 0.9).alias("p90"))
    return (moves.join(p90, "airport")
            .select(F.col("airport").alias("dep_iata"), F.col("hour").alias("dep_hour_utc"),
                    (F.col("count") / F.col("p90")).alias("traffic_index")))


def weather_side(weather: DataFrame, side: str) -> DataFrame:
    cols = [F.col(src).alias(f"{side}_{dst}") for src, dst in WEATHER_MAP.items()]
    return weather.select(F.col("airport_iata").alias(f"{side}_iata"),
                          F.col("obs_time_utc").alias(f"{side}_wx_hour"), *cols,
                          weather_group(F.col("weather_code")).alias(f"{side}_weather_group"))


def delay_cause(df: DataFrame) -> Column:
    causes = [F.coalesce(F.col(c), F.lit(0.0)) for c in CAUSES]
    top = F.greatest(*causes)
    expr = F.when(F.col("arr_delay").isNull() | (F.col("arr_delay") < 15), F.lit("none"))
    expr = expr.when(top <= 0, F.lit("unknown"))
    for c, label in CAUSES.items():
        expr = expr.when(F.coalesce(F.col(c), F.lit(0.0)) == top, F.lit(label))
    return expr


def build_features(flights: DataFrame, weather: DataFrame) -> DataFrame:
    origin = rolling_7d(flights.filter("cancelled = 0"), ["dep_iata"], F.col("dep_delay"),
                        F.col("dep_delay").isNotNull().cast("int"), "avg_dep_delay_7d_origin")
    route = rolling_7d(flights.filter("cancelled = 0"), ["dep_iata", "arr_iata"], F.col("dep_delay"),
                       F.col("dep_delay").isNotNull().cast("int"), "avg_delay_7d_route")
    airline = rolling_7d(flights, ["airline_iata"], F.col("cancelled"), F.lit(1), "cancellation_rate_7d_airline")
    traffic = traffic_index(flights)

    df = (flights.filter("cancelled = 0 AND diverted = 0 AND dep_delay IS NOT NULL")
          .withColumn("day_num", F.datediff("flight_date", F.lit("1970-01-01")))
          .withColumn("dep_hour_utc", F.date_trunc("hour", "sched_dep_utc"))
          .withColumn("dep_wx_hour", nearest_hour(F.col("sched_dep_utc")))
          .withColumn("arr_wx_hour", nearest_hour(F.col("sched_arr_utc"))))
    df = (df.join(origin, ["dep_iata", "day_num"], "left")
          .join(route, ["dep_iata", "arr_iata", "day_num"], "left")
          .join(airline, ["airline_iata", "day_num"], "left")
          .join(traffic, ["dep_iata", "dep_hour_utc"], "left")
          .join(weather_side(weather, "dep"), ["dep_iata", "dep_wx_hour"], "left")
          .join(weather_side(weather, "arr"), ["arr_iata", "arr_wx_hour"], "left"))
    df = (df
          .withColumn("dep_dow", F.dayofweek("flight_date"))
          .withColumn("dep_month", F.month("flight_date"))
          .withColumn("distance_km", F.round(F.col("distance_miles") * 1.609344, 1))
          .withColumn("dep_weather_group", F.coalesce("dep_weather_group", F.lit("inconnu")))
          .withColumn("arr_weather_group", F.coalesce("arr_weather_group", F.lit("inconnu")))
          .withColumn("is_delayed", (F.col("dep_delay") > 15).cast("int"))
          .withColumn("delay_minutes", F.greatest(F.col("dep_delay"), F.lit(0.0)))
          .withColumn("delay_cause", delay_cause(df))
          .withColumn("year", F.year("flight_date")).withColumn("month", F.month("flight_date")))
    return df.select(*ID_COLUMNS, *FEATURE_COLUMNS, *TARGET_COLUMNS, "year", "month")


def manifest(df: DataFrame, path: str) -> dict:
    """Description reproductible du jeu : schéma, nombre de lignes, empreinte du contenu, SHA-256."""
    stats = df.agg(F.count("*").alias("rows"),
                   F.sum(F.xxhash64(*df.columns).cast("decimal(38,0)")).alias("checksum"),
                   F.min("flight_date").alias("min_date"), F.max("flight_date").alias("max_date"),
                   F.avg("is_delayed").alias("delay_rate")).first()
    body = {
        "dataset": "features_ml", "path": path,
        "columns": [f"{f.name}:{f.dataType.simpleString()}" for f in df.schema.fields],
        "feature_columns": FEATURE_COLUMNS, "target_columns": TARGET_COLUMNS,
        "rows": stats["rows"], "content_checksum": str(stats["checksum"]),
        "min_date": str(stats["min_date"]), "max_date": str(stats["max_date"]),
        "delay_rate": round(float(stats["delay_rate"] or 0), 4),
    }
    body["sha256"] = hashlib.sha256(json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest()
    body["created_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return body


def main(argv=None) -> int:
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    spark = spark_session("gold_features")
    flights = spark.read.format("delta").load(f"{SILVER}/flights_bts")
    weather = spark.read.format("delta").load(f"{SILVER}/weather_hourly")
    path = f"{GOLD}/features_ml"
    # Écrasement complet : les agrégats glissants sont recalculés sur tout Silver
    build_features(flights, weather).write.format("delta").mode("overwrite") \
        .option("partitionOverwriteMode", "static").option("overwriteSchema", "true") \
        .partitionBy("year", "month").save(path)
    gold = spark.read.format("delta").load(path)
    info = manifest(gold, path)
    spark.createDataFrame([(json.dumps(info),)], ["value"]).coalesce(1) \
        .write.mode("overwrite").text(f"{GOLD}/_manifests/features_ml")
    print(f"GOLD features_ml rows={info['rows']} delay_rate={info['delay_rate']} sha256={info['sha256']}")
    spark.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
