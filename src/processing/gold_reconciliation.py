"""Gold : réconciliation des deux chemins de l'architecture Lambda (batch + speed) en vues de service.

1. gold/meteo_consolidee : météo horaire par aéroport.
   - chemin batch : silver/weather_hourly (archives Open-Meteo, rechargées chaque nuit) ;
   - chemin speed : silver/weather_live (topic Kafka weather, micro-batchs).
   Union sur la clé (aéroport, heure UTC) ; si les deux chemins ont la même heure, la ligne la plus récemment
   ingérée gagne (le flux corrige l'archive du jour, l'archive remplace le flux une fois consolidée).
   Colonne couche_source = batch | speed.
2. gold/compagnies_lambda : une ligne par compagnie.
   - vue batch  : taux de retard et retard moyen historiques (silver/flights_bts) ;
   - vue speed  : vols suivis en temps réel, part en retard annoncé, retard annoncé moyen (silver/flights_live) ;
   jointure complète : une compagnie peut n'exister que dans un des deux chemins (ex. AT, Royal Air Maroc).

La logique métier commune (règles de qualité, conversions) est définie une fois (quality_rules.py, silver_layer.py)
et appliquée aux deux chemins : c'est la parade au risque principal de Lambda (logique dupliquée).
Lancement : scripts/spark-job.ps1 src/processing/gold_reconciliation.py   (tâche Airflow « reconcile »)
"""
import sys

from pyspark.sql import DataFrame, Window
from pyspark.sql import functions as F

from src.processing.spark_common import GOLD, SILVER, spark_session, table_exists

WEATHER_KEY = ["airport_iata", "obs_time_utc"]
WEATHER_VARS = ["temperature_2m", "precipitation", "snowfall", "wind_speed_10m", "wind_gusts_10m",
                "wind_direction_10m", "cloud_cover", "pressure_msl", "weather_code"]


def reconcile_weather(batch: DataFrame, speed: DataFrame | None) -> DataFrame:
    cols = [*WEATHER_KEY, *WEATHER_VARS, "ingestion_ts"]
    both = batch.select(*cols).withColumn("couche_source", F.lit("batch"))
    if speed is not None:
        both = both.unionByName(speed.select(*cols).withColumn("couche_source", F.lit("speed")))
    w = Window.partitionBy(*WEATHER_KEY).orderBy(F.col("ingestion_ts").desc_nulls_last(),
                                                 F.when(F.col("couche_source") == "speed", 0).otherwise(1))
    return (both.withColumn("_rn", F.row_number().over(w)).filter("_rn = 1").drop("_rn")
            .withColumn("year", F.year("obs_time_utc")).withColumn("month", F.month("obs_time_utc")))


def reconcile_airlines(bts: DataFrame, live: DataFrame | None) -> DataFrame:
    batch = (bts.groupBy("airline_iata").agg(
        F.count("*").alias("vols_historique"),
        F.round(F.avg(F.when(F.col("cancelled") == 0, (F.col("dep_delay") > 15).cast("double"))), 4)
         .alias("taux_retard_historique"),
        F.round(F.avg(F.when(F.col("cancelled") == 0, F.greatest("dep_delay", F.lit(0)))), 1)
         .alias("retard_moyen_historique_min"),
        F.max("flight_date").alias("maj_batch")))
    if live is None:
        speed = batch.select("airline_iata").limit(0).withColumn("vols_temps_reel", F.lit(None).cast("long")) \
            .withColumn("part_retard_annonce", F.lit(None).cast("double")) \
            .withColumn("retard_annonce_moyen_min", F.lit(None).cast("double")) \
            .withColumn("maj_speed", F.lit(None).cast("timestamp"))
    else:
        speed = live.groupBy("airline_iata").agg(
            F.count("*").alias("vols_temps_reel"),
            F.round(F.avg((F.coalesce("dep_delayed", F.lit(0)) >= 15).cast("double")), 4).alias("part_retard_annonce"),
            F.round(F.avg(F.coalesce("dep_delayed", F.lit(0))), 1).alias("retard_annonce_moyen_min"),
            F.max("ingested_at").alias("maj_speed"))
    out = batch.join(speed, "airline_iata", "full_outer")
    return out.withColumn("chemins", F.concat_ws("+", F.when(F.col("vols_historique").isNotNull(), F.lit("batch")),
                                                 F.when(F.col("vols_temps_reel").isNotNull(), F.lit("speed"))))


def main() -> int:
    spark = spark_session("gold_reconciliation")
    live_w = f"{SILVER}/weather_live"
    live_f = f"{SILVER}/flights_live"
    weather = reconcile_weather(spark.read.format("delta").load(f"{SILVER}/weather_hourly"),
                                spark.read.format("delta").load(live_w) if table_exists(spark, live_w) else None)
    weather.write.format("delta").mode("overwrite").option("partitionOverwriteMode", "static") \
        .option("overwriteSchema", "true").partitionBy("year", "month").save(f"{GOLD}/meteo_consolidee")
    airlines = reconcile_airlines(spark.read.format("delta").load(f"{SILVER}/flights_bts"),
                                  spark.read.format("delta").load(live_f) if table_exists(spark, live_f) else None)
    airlines.write.format("delta").mode("overwrite").option("overwriteSchema", "true").save(f"{GOLD}/compagnies_lambda")
    m = spark.read.format("delta").load(f"{GOLD}/meteo_consolidee").groupBy("couche_source").count().collect()
    a = spark.read.format("delta").load(f"{GOLD}/compagnies_lambda").groupBy("chemins").count().collect()
    print("GOLD meteo_consolidee " + ", ".join(f"{r['couche_source']}={r['count']}" for r in m))
    print("GOLD compagnies_lambda " + ", ".join(f"{r['chemins']}={r['count']}" for r in a))
    spark.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
