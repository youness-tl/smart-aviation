"""Bronze -> Silver : typage, conversion UTC, contrôles qualité, quarantaine, déduplication (MERGE INTO).

Qualité : Great Expectations (ge_checks.py) valide chaque table à l'entrée de Silver (porte : au moins 95 % de
lignes conformes par attente, sinon le job échoue) puis les lignes retenues (100 % conformes, clé unique) ;
les lignes non conformes partent en quarantaine (silver/quarantine_<table>).

Deux chemins (architecture Lambda) :
- batch (historique) : flights_bts, weather_hourly — relu entièrement depuis Bronze, MERGE idempotent ;
- streaming (temps réel) : flights_live, weather_live, sensor_readings, bookings — lecture en flux des tables
  Bronze stream_* (append-only) et MERGE par micro-batch (foreachBatch).

Lancement : spark-submit --packages <spark_common.PACKAGES> src/processing/silver_layer.py batch|stream [--once]
"""
import argparse
import sys

from pyspark.sql import Column, DataFrame, Window
from pyspark.sql import functions as F

from src.processing import ge_checks
from src.processing import quality_rules as qr
from src.processing.spark_common import BRONZE, SILVER, merge_upsert, spark_session

BTS_CAUSES = {
    "CARRIER_DELAY": "carrier_delay", "WEATHER_DELAY": "weather_delay", "NAS_DELAY": "nas_delay",
    "SECURITY_DELAY": "security_delay", "LATE_AIRCRAFT_DELAY": "late_aircraft_delay",
}
BTS_KEY = ["flight_date", "airline_iata", "flight_number", "dep_iata"]
WEATHER_KEY = ["airport_iata", "obs_time_utc"]
WEATHER_VARS = ["temperature_2m", "precipitation", "snowfall", "wind_speed_10m", "wind_gusts_10m",
                "wind_direction_10m", "cloud_cover", "pressure_msl", "weather_code"]
BOOKING_TABLES = {
    # RGPD (minimisation) : ni nom, ni prénom, ni e-mail, ni téléphone dans Silver ; seul le nom de code des passagers
    # SIMULÉS (« SIM-00042 », pas une donnée personnelle) est gardé en sim_ref pour évaluer la segmentation
    "passagers": "id INT, nom STRING, created_at LONG",
    "vols": "id INT, numero_vol STRING, compagnie STRING, aeroport_dep STRING, aeroport_arr STRING, "
            "heure_dep LONG, heure_arr LONG, statut STRING, retard_minutes INT, updated_at LONG",
    "reservations": "id INT, passager_id INT, vol_id INT, classe STRING, siege STRING, statut STRING, "
                    "prix DOUBLE, created_at LONG",
}


# ---------------------------------------------------------------- qualité
def violations(rules: dict) -> Column:
    """Tableau des motifs de rejet d'une ligne (vide = ligne valide)."""
    checks = [F.when(F.col(c).isNull(), F.lit(f"{c}_missing")) for c in rules["required"]]
    for c, (lo, hi) in rules["ranges"].items():
        checks.append(F.when(F.col(c).isNotNull() & ~F.col(c).between(lo, hi), F.lit(f"{c}_out_of_range")))
    for c, values in rules["allowed"].items():
        checks.append(F.when(F.col(c).isNotNull() & ~F.col(c).isin(values), F.lit(f"{c}_not_allowed")))
    return F.filter(F.array(*checks), lambda x: x.isNotNull())


def split_valid(df: DataFrame, rules: dict, extra_checks: list[Column] | None = None,
                table: str | None = None, enforce: bool = True) -> tuple[DataFrame, DataFrame]:
    if table:   # Great Expectations à l'entrée de Silver (avant le tri valide / quarantaine)
        ge_checks.validate_spark(df, rules, table, "entree", enforce=enforce)
    reasons = violations(rules)
    if extra_checks:
        reasons = F.concat(reasons, F.filter(F.array(*extra_checks), lambda x: x.isNotNull()))
    tagged = df.withColumn("_reasons", reasons)
    valid = tagged.filter(F.size("_reasons") == 0).drop("_reasons")
    quarantine = (tagged.filter(F.size("_reasons") > 0)
                  .withColumnRenamed("_reasons", "quarantine_reasons")
                  .withColumn("quarantined_at", F.current_timestamp()))
    return valid, quarantine


def write_quarantine(quarantine: DataFrame, table: str) -> None:
    """Quarantaine idempotente : une ligne rejetée n'est enregistrée qu'une fois (clé = empreinte du contenu)."""
    payload = [c for c in quarantine.columns if c not in ("quarantined_at", "ingestion_ts", "source_file")]
    q = (quarantine
         .withColumn("record_hash", F.sha2(F.to_json(F.struct(*[F.col(c) for c in payload])), 256))
         .withColumn("source_table", F.lit(table))
         .dropDuplicates(["record_hash"]))
    merge_upsert(q, f"{SILVER}/quarantine_{table}", ["record_hash"])


def latest_per_key(df: DataFrame, keys: list[str], order_col: str) -> DataFrame:
    w = Window.partitionBy(*keys).orderBy(F.col(order_col).desc_nulls_last())
    return df.withColumn("_rn", F.row_number().over(w)).filter("_rn = 1").drop("_rn")


# ---------------------------------------------------------------- BTS (batch)
def local_timestamp(date_col: str, hhmm_col: str) -> Column:
    """Date + heure locale hhmm -> timestamp « mur » local (2400 = minuit du lendemain)."""
    hhmm = F.col(hhmm_col)
    return F.expr(f"timestamp({date_col})") + F.make_interval(
        F.lit(0), F.lit(0), F.lit(0), F.lit(0),
        F.substring(hhmm, 1, 2).cast("int"), F.substring(hhmm, 3, 2).cast("int"), F.lit(0))


def bts_to_silver(bronze: DataFrame, airports: DataFrame) -> tuple[DataFrame, DataFrame]:
    tz = airports.select(F.col("iata_code").alias("_iata"), F.col("timezone").alias("_tz"))
    dep_tz = tz.withColumnRenamed("_iata", "dep_iata").withColumnRenamed("_tz", "dep_tz")
    arr_tz = tz.withColumnRenamed("_iata", "arr_iata").withColumnRenamed("_tz", "arr_tz")
    code = F.trim(F.col("CANCELLATION_CODE"))
    df = bronze.select(
        F.col("FL_DATE").alias("flight_date"),
        F.col("OP_CARRIER").alias("airline_iata"),
        F.col("OP_CARRIER_FL_NUM").alias("flight_number"),
        F.col("ORIGIN").alias("dep_iata"),
        F.col("DEST").alias("arr_iata"),
        F.col("CRS_DEP_TIME").alias("crs_dep_hhmm"),
        F.col("CRS_ARR_TIME").alias("crs_arr_hhmm"),
        F.col("DEP_DELAY").alias("dep_delay"),
        F.col("ARR_DELAY").alias("arr_delay"),
        F.col("CANCELLED").alias("cancelled"),
        F.when(code == "", None).otherwise(code).alias("cancellation_code"),
        F.col("DIVERTED").alias("diverted"),
        F.col("DISTANCE").alias("distance_miles"),
        *[F.col(src).alias(dst) for src, dst in BTS_CAUSES.items()],
        "ingestion_ts",
    )
    df = df.join(F.broadcast(dep_tz), "dep_iata", "left").join(F.broadcast(arr_tz), "arr_iata", "left")
    dep_local = local_timestamp("flight_date", "crs_dep_hhmm")
    arr_utc = F.to_utc_timestamp(local_timestamp("flight_date", "crs_arr_hhmm"), F.col("arr_tz"))
    df = (df
          .withColumn("sched_dep_utc", F.to_utc_timestamp(dep_local, F.col("dep_tz")))
          .withColumn("dep_hour_local", F.hour(dep_local))
          .withColumn("_arr_utc", arr_utc)
          # arrivée affichée le lendemain (vol de nuit) : l'heure d'arrivée UTC précède le départ
          .withColumn("sched_arr_utc", F.when(F.col("_arr_utc") < F.col("sched_dep_utc"),
                                              F.col("_arr_utc") + F.expr("INTERVAL 1 DAY"))
                      .otherwise(F.col("_arr_utc")))
          .drop("_arr_utc")
          .withColumn("year", F.year("flight_date"))
          .withColumn("month", F.month("flight_date")))
    tz_checks = [F.when(F.col("dep_tz").isNull() | (F.col("dep_tz") == ""), F.lit("dep_timezone_unknown")),
                 F.when(F.col("arr_tz").isNull() | (F.col("arr_tz") == ""), F.lit("arr_timezone_unknown"))]
    return split_valid(df, qr.BTS_FLIGHTS, tz_checks, table="flights_bts")


def weather_to_silver(bronze: DataFrame) -> tuple[DataFrame, DataFrame]:
    df = bronze.select("airport_iata", F.col("time").alias("obs_time_utc"),
                       *[F.col(v).cast("double").alias(v) for v in WEATHER_VARS], "ingestion_ts")
    df = df.withColumn("year", F.year("obs_time_utc")).withColumn("month", F.month("obs_time_utc"))
    return split_valid(df, qr.WEATHER_HOURLY, table="weather_hourly")


def run_batch(spark, tables: list[str]) -> None:
    if "flights_bts" in tables:
        bronze = spark.read.format("delta").load(f"{BRONZE}/bts_flights")
        airports = spark.read.format("delta").load(f"{BRONZE}/ref_airports")
        valid, quarantine = bts_to_silver(bronze, airports)
        valid = latest_per_key(valid, BTS_KEY, "ingestion_ts").cache()
        ge_checks.validate_spark(valid, qr.BTS_FLIGHTS, "flights_bts", "sortie", keys=BTS_KEY)
        merge_upsert(valid, f"{SILVER}/flights_bts", BTS_KEY, ["year", "month"])
        write_quarantine(quarantine, "flights_bts")
        print(f"SILVER flights_bts valid={valid.count()} quarantine={quarantine.count()}")
        valid.unpersist()
    if "weather_hourly" in tables:
        valid, quarantine = weather_to_silver(spark.read.format("delta").load(f"{BRONZE}/weather_hourly"))
        valid = latest_per_key(valid, WEATHER_KEY, "ingestion_ts").cache()
        ge_checks.validate_spark(valid, qr.WEATHER_HOURLY, "weather_hourly", "sortie", keys=WEATHER_KEY)
        merge_upsert(valid, f"{SILVER}/weather_hourly", WEATHER_KEY, ["year", "month"])
        write_quarantine(quarantine, "weather_hourly")
        print(f"SILVER weather_hourly valid={valid.count()} quarantine={quarantine.count()}")
        valid.unpersist()


# ---------------------------------------------------------------- flux (speed layer)
def flights_live(batch: DataFrame) -> tuple[DataFrame, DataFrame]:
    df = batch.select(
        "flight_iata", "airline_iata", "dep_iata", "arr_iata",
        F.to_timestamp("dep_time", "yyyy-MM-dd HH:mm").alias("sched_dep_utc"),
        F.to_timestamp("arr_time", "yyyy-MM-dd HH:mm").alias("sched_arr_utc"),
        "dep_delayed", "arr_delayed", "status",
        F.to_timestamp("ingested_at").alias("ingested_at"))
    valid, quarantine = split_valid(df, qr.AIRLABS_FLIGHTS, table="flights_live", enforce=False)
    return latest_per_key(valid, ["flight_iata", "sched_dep_utc"], "ingested_at"), quarantine


def weather_live(batch: DataFrame) -> tuple[DataFrame, DataFrame]:
    df = batch.select("airport_iata", F.to_timestamp("time").alias("obs_time_utc"),
                      *[F.col(v).cast("double").alias(v) for v in WEATHER_VARS],
                      F.col("kafka_ts").alias("ingestion_ts"))
    valid, quarantine = split_valid(df, qr.WEATHER_HOURLY, table="weather_live", enforce=False)
    return latest_per_key(valid, WEATHER_KEY, "ingestion_ts"), quarantine


def sensor_readings(batch: DataFrame) -> tuple[DataFrame, DataFrame]:
    df = batch.select("event_id", "aircraft_id", "sensor_type", "value", "unit", "threshold_min", "threshold_max",
                      "is_anomaly", F.to_timestamp("timestamp").alias("reading_ts"))
    df = df.withColumn("reading_date", F.to_date("reading_ts"))
    valid, quarantine = split_valid(df, qr.SENSOR_READINGS, table="sensor_readings", enforce=False)
    return valid.dropDuplicates(["event_id"]), quarantine


def bookings_state(batch: DataFrame, table: str) -> DataFrame:
    """État courant d'une table PostgreSQL à partir des événements CDC (dernier événement par id)."""
    rows = batch.filter(F.col("cdc_table") == table)
    parsed = F.from_json("payload", BOOKING_TABLES[table])
    meta = ["cdc_op", "cdc_ts_ms", "is_deleted"]
    df = (rows.select(parsed.alias("r"), "cdc_op", "cdc_ts_ms", (F.col("cdc_deleted") == "true").alias("is_deleted"))
          .select("r.*", *meta))
    if table == "passagers":
        df = minimise_passagers(df)
    return latest_per_key(df, ["id"], "cdc_ts_ms")


def minimise_passagers(df: DataFrame) -> DataFrame:
    """RGPD : remplace le nom par sim_ref (nom de code des seuls passagers simulés) ; aucune identité réelle."""
    return df.withColumn("sim_ref", F.when(F.col("nom").startswith("SIM-"), F.col("nom"))).drop("nom", "prenom")


STREAMS = {
    # table Bronze stream -> (fonction, table Silver, clés, colonne d'ordre, partitions)
    "stream_flights_raw": (flights_live, "flights_live", ["flight_iata", "sched_dep_utc"], "ingested_at", None),
    "stream_weather": (weather_live, "weather_live", WEATHER_KEY, "ingestion_ts", None),
    "stream_sensors": (sensor_readings, "sensor_readings", ["event_id"], None, ["reading_date"]),
}


def run_stream(spark, once: bool) -> None:
    queries = []
    for bronze_table, (fn, silver_table, keys, order_col, parts) in STREAMS.items():
        def process(batch, batch_id, fn=fn, silver_table=silver_table, keys=keys, order_col=order_col, parts=parts):
            valid, quarantine = fn(batch)
            merge_upsert(valid, f"{SILVER}/{silver_table}", keys, parts, order_col=order_col)
            if not quarantine.isEmpty():
                write_quarantine(quarantine, silver_table)
        queries.append(start(spark, bronze_table, f"silver_{silver_table}", process, once))

    def process_bookings(batch, batch_id):
        for table in BOOKING_TABLES:
            state = bookings_state(batch, table)
            merge_upsert(state, f"{SILVER}/bookings_{table}", ["id"], order_col="cdc_ts_ms", delete_col="is_deleted")
    queries.append(start(spark, "stream_bookings_cdc", "silver_bookings", process_bookings, once))
    for q in queries:
        q.awaitTermination()


def start(spark, bronze_table: str, name: str, fn, once: bool):
    # skipChangeCommits : les suppressions RGPD et de conservation dans Bronze (rgpd_purge.py) n'arrêtent pas le flux
    reader = spark.readStream.format("delta").option("skipChangeCommits", "true").load(f"{BRONZE}/{bronze_table}")
    writer = (reader.writeStream.foreachBatch(fn).queryName(name)
              .option("checkpointLocation", f"{SILVER}/_checkpoints/{name}"))
    writer = writer.trigger(availableNow=True) if once else writer.trigger(processingTime="1 minute")
    return writer.start()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=["batch", "stream"])
    p.add_argument("--tables", default="flights_bts,weather_hourly", help="mode batch")
    p.add_argument("--once", action="store_true", help="mode stream : traite ce qui est disponible puis s'arrête")
    args = p.parse_args(argv)
    spark = spark_session(f"silver_{args.mode}")
    if args.mode == "batch":
        run_batch(spark, args.tables.split(","))
    else:
        run_stream(spark, args.once)
    spark.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
