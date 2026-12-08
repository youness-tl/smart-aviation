"""Kafka -> Bronze (Spark Structured Streaming).

Consomme flights-raw, bookings-cdc, sensors et weather, valide chaque message contre un schéma strict
et écrit en Delta Lake (Snappy) partitionné year/month/day :
  s3a://bronze/stream_<topic>     messages valides + métadonnées Kafka
  s3a://bronze/stream_rejected    messages illisibles ou incomplets (valeur brute + motif) -> alerte SCHEMA_ALERT
Écritures idempotentes (txnAppId/txnVersion) : un micro-batch rejoué n'est pas écrit deux fois.

Lancement : spark-submit --packages <spark_common.PACKAGES> src/processing/bronze_layer.py [--once]
"""
import argparse
import os
import sys

from pyspark.sql import DataFrame
from pyspark.sql import functions as F

from src.processing.spark_common import BRONZE, spark_session

ENVELOPE = "event_id STRING, event_type STRING, source STRING"
TOPICS = {
    "flights-raw": {
        "schema": f"{ENVELOPE}, flight_iata STRING, airline_iata STRING, dep_iata STRING, arr_iata STRING, "
                  "dep_time STRING, arr_time STRING, dep_delayed INT, arr_delayed INT, status STRING, ingested_at STRING",
        "required": ["event_id", "flight_iata", "dep_iata", "ingested_at"],
    },
    "sensors": {
        "schema": f"{ENVELOPE}, aircraft_id STRING, sensor_type STRING, value DOUBLE, unit STRING, "
                  "threshold_min DOUBLE, threshold_max DOUBLE, is_anomaly BOOLEAN, timestamp STRING",
        "required": ["event_id", "aircraft_id", "sensor_type", "value", "timestamp"],
    },
    "weather": {
        "schema": f"{ENVELOPE}, airport_iata STRING, time STRING, temperature_2m DOUBLE, precipitation DOUBLE, "
                  "snowfall DOUBLE, wind_speed_10m DOUBLE, wind_gusts_10m DOUBLE, wind_direction_10m DOUBLE, "
                  "cloud_cover DOUBLE, pressure_msl DOUBLE, weather_code DOUBLE",
        "required": ["event_id", "airport_iata", "time"],
    },
    # Debezium : une seule file pour 3 tables aux colonnes différentes -> métadonnées CDC + ligne JSON brute
    "bookings-cdc": {
        "schema": "id INT, `__op` STRING, `__table` STRING, `__deleted` STRING, `__source_ts_ms` LONG",
        "required": ["id", "__op", "__table"],
    },
}


def table_name(topic: str) -> str:
    return "stream_" + topic.replace("-", "_")


def parse_topic(raw: DataFrame, topic: str) -> tuple[DataFrame, DataFrame]:
    """Messages Kafka d'un topic -> (lignes valides, lignes rejetées avec motif)."""
    spec = TOPICS[topic]
    df = (raw.filter(F.col("topic") == topic)
          .withColumn("json", F.col("value").cast("string"))
          .withColumn("m", F.from_json("json", spec["schema"], {"mode": "PERMISSIVE"})))
    missing = [F.when(F.col(f"m.`{c}`").isNull(), F.lit(c)) for c in spec["required"]]
    df = df.withColumn("missing", F.filter(F.array(*missing), lambda x: x.isNotNull()))
    meta = [F.col("topic").alias("kafka_topic"), F.col("partition").alias("kafka_partition"),
            F.col("offset").alias("kafka_offset"), F.col("timestamp").alias("kafka_ts")]
    payload = [F.col("json").alias("payload")] if topic == "bookings-cdc" else []
    valid = df.filter(F.size("missing") == 0).select("m.*", *meta, *payload)
    if topic == "bookings-cdc":
        valid = (valid.withColumnRenamed("__op", "cdc_op").withColumnRenamed("__table", "cdc_table")
                 .withColumnRenamed("__deleted", "cdc_deleted").withColumnRenamed("__source_ts_ms", "cdc_ts_ms"))
    rejected = df.filter(F.size("missing") > 0).select(
        *meta, F.col("json").alias("raw_value"),
        F.concat(F.lit("champs manquants ou illisibles: "), F.array_join("missing", ",")).alias("reason"))
    return with_partitions(valid), with_partitions(rejected)


def with_partitions(df: DataFrame) -> DataFrame:
    return (df.withColumn("ingestion_ts", F.current_timestamp())
            .withColumn("year", F.year("kafka_ts")).withColumn("month", F.month("kafka_ts"))
            .withColumn("day", F.dayofmonth("kafka_ts")))


def append(df: DataFrame, path: str, app_id: str, batch_id: int) -> None:
    (df.write.format("delta").mode("append").partitionBy("year", "month", "day")
     .option("txnAppId", app_id).option("txnVersion", batch_id).save(path))


def process_batch(raw: DataFrame, batch_id: int) -> None:
    raw = raw.persist()
    for topic in TOPICS:
        valid, rejected = parse_topic(raw, topic)
        append(valid, f"{BRONZE}/{table_name(topic)}", f"bronze_{topic}", batch_id)
        n_rejected = rejected.count()
        if n_rejected:
            append(rejected, f"{BRONZE}/stream_rejected", f"bronze_rejected_{topic}", batch_id)
            print(f"SCHEMA_ALERT topic={topic} batch={batch_id} rejected={n_rejected}", flush=True)
    raw.unpersist()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--once", action="store_true", help="traite les messages disponibles puis s'arrête")
    p.add_argument("--starting-offsets", default="earliest")
    args = p.parse_args(argv)
    spark = spark_session("bronze_stream")
    stream = (spark.readStream.format("kafka")
              .option("kafka.bootstrap.servers", os.environ.get("SA_KAFKA_BOOTSTRAP", "kafka:29092"))
              .option("subscribe", ",".join(TOPICS))
              .option("startingOffsets", args.starting_offsets)
              .option("failOnDataLoss", "false")
              .load())
    writer = (stream.writeStream.foreachBatch(process_batch).queryName("bronze_stream")
              .option("checkpointLocation", f"{BRONZE}/_checkpoints/bronze_stream"))
    writer = writer.trigger(availableNow=True) if args.once else writer.trigger(processingTime="30 seconds")
    writer.start().awaitTermination()
    spark.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
