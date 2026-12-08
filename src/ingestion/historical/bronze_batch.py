"""Chargement batch des fichiers bruts (data/raw, data/reference) vers la couche Bronze Delta sur MinIO.

À lancer dans le conteneur sa-jupyter :
  docker exec -e PYTHONPATH=/home/jovyan sa-jupyter spark-submit \
    --packages io.delta:delta-spark_2.12:3.1.0,org.apache.hadoop:hadoop-aws:3.3.4 \
    /home/jovyan/src/ingestion/historical/bronze_batch.py all

Tables : s3a://bronze/bts_flights, weather_hourly, opensky_movements (partitionnées year/month,
écrasement dynamique des seules partitions rechargées : relancer est idempotent) et ref_airports.
"""
import argparse
import os
import sys
from pathlib import Path

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from src.ingestion.historical.bts_schema import NUMERIC_COLUMNS, resolve_columns

DATA = Path(os.environ.get("SA_DATA_DIR", "/home/jovyan/data"))
BRONZE = os.environ.get("SA_BRONZE_PATH", "s3a://bronze")


def spark_session() -> SparkSession:
    return (
        SparkSession.builder.appName("bronze_batch")
        .config("spark.sql.extensions", "io.delta.sql.DeltaSparkSessionExtension")
        .config("spark.sql.catalog.spark_catalog", "org.apache.spark.sql.delta.catalog.DeltaCatalog")
        .config("spark.sql.sources.partitionOverwriteMode", "dynamic")
        .config("spark.sql.session.timeZone", "UTC")
        .config("spark.hadoop.fs.s3a.endpoint", os.environ.get("SA_S3_ENDPOINT", "http://minio:9000"))
        .config("spark.hadoop.fs.s3a.access.key", os.environ["MINIO_ROOT_USER"])
        .config("spark.hadoop.fs.s3a.secret.key", os.environ["MINIO_ROOT_PASSWORD"])
        .config("spark.hadoop.fs.s3a.path.style.access", "true")
        .config("spark.hadoop.fs.s3a.connection.ssl.enabled", "false")
        .config("spark.hadoop.fs.s3a.impl", "org.apache.hadoop.fs.s3a.S3AFileSystem")
        .getOrCreate()
    )


def with_audit(df: DataFrame) -> DataFrame:
    return df.withColumn("ingestion_ts", F.current_timestamp()).withColumn("source_file", F.input_file_name())


def write_partitioned(df: DataFrame, table: str) -> int:
    path = f"{BRONZE}/{table}"
    df.write.format("delta").mode("overwrite").partitionBy("year", "month").save(path)
    return df.sparkSession.read.format("delta").load(path).count()


def load_bts(spark: SparkSession) -> int:
    files = sorted(str(p) for p in (DATA / "raw" / "bts").glob("*.csv"))
    if not files:
        raise FileNotFoundError("aucun CSV dans data/raw/bts")
    raw = spark.read.option("header", True).option("inferSchema", False).csv(files)
    mapping = resolve_columns(raw.columns)
    cols = []
    for std, src in mapping.items():
        c = F.trim(F.col(f"`{src}`"))
        if std in NUMERIC_COLUMNS:
            c = c.cast(NUMERIC_COLUMNS[std])
        elif std in ("CRS_DEP_TIME", "CRS_ARR_TIME", "DEP_TIME", "ARR_TIME"):
            c = F.when(c.isNull() | (c == ""), None).otherwise(F.lpad(c, 4, "0"))  # hhmm, heure locale
        elif std == "FL_DATE":
            c = F.to_date(F.substring(c, 1, 10))
        cols.append(c.alias(std))
    df = with_audit(raw.select(*cols))
    df = df.withColumn("year", F.year("FL_DATE")).withColumn("month", F.month("FL_DATE"))
    return write_partitioned(df, "bts_flights")


def load_weather(spark: SparkSession) -> int:
    df = with_audit(spark.read.parquet(str(DATA / "raw" / "weather")))
    df = df.withColumn("year", F.year("time")).withColumn("month", F.month("time"))
    return write_partitioned(df, "weather_hourly")


def load_opensky(spark: SparkSession) -> int:
    src = DATA / "raw" / "opensky"
    if not any(src.glob("*.parquet")):
        print("opensky : aucun fichier (identifiants OpenSky pas encore configurés), étape ignorée")
        return 0
    df = with_audit(spark.read.parquet(str(src)))
    df = df.withColumn("year", F.year("firstSeen")).withColumn("month", F.month("firstSeen"))
    return write_partitioned(df, "opensky_movements")


def load_airports(spark: SparkSession) -> int:
    path = f"{BRONZE}/ref_airports"
    df = with_audit(spark.read.option("header", True).csv(str(DATA / "reference" / "airports.csv")))
    df = df.withColumn("latitude_deg", F.col("latitude_deg").cast("double")) \
           .withColumn("longitude_deg", F.col("longitude_deg").cast("double"))
    df.write.format("delta").mode("overwrite").option("overwriteSchema", "true").save(path)
    return spark.read.format("delta").load(path).count()


def check(spark: SparkSession) -> None:
    """Affiche, pour chaque table Bronze présente : lignes, partitions, schéma et contrôles simples."""
    for table in ("ref_airports", "bts_flights", "weather_hourly", "opensky_movements"):
        try:
            df = spark.read.format("delta").load(f"{BRONZE}/{table}")
        except Exception:  # noqa: BLE001 - table absente
            print(f"CHECK {table} absent")
            continue
        parts = []
        if "year" in df.columns:
            parts = sorted({(r.year, r.month) for r in df.select("year", "month").distinct().collect()})
        print(f"CHECK {table} rows={df.count()} partitions={parts}")
        print("CHECK   " + ", ".join(f"{f.name}:{f.dataType.simpleString()}" for f in df.schema.fields))
    bts = spark.read.format("delta").load(f"{BRONZE}/bts_flights")
    bad_time = bts.filter(F.length("CRS_DEP_TIME") != 4).count()
    no_date = bts.filter(F.col("FL_DATE").isNull()).count()
    cancelled = bts.filter(F.col("CANCELLED") == 1).count()
    null_cancelled = bts.filter(F.col("CANCELLED").isNull()).count()
    print(f"CHECK bts_flights crs_dep_time_not_hhmm={bad_time} null_fl_date={no_date} "
          f"cancelled={cancelled} null_cancelled={null_cancelled}")


JOBS = {"airports": load_airports, "bts": load_bts, "weather": load_weather, "opensky": load_opensky}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", choices=[*JOBS, "all", "check"])
    args = p.parse_args(argv)
    spark = spark_session()
    spark.sparkContext.setLogLevel("WARN")
    if args.source == "check":
        check(spark)
        spark.stop()
        return 0
    for name in (JOBS if args.source == "all" else [args.source]):
        print(f"BRONZE {name} rows={JOBS[name](spark)}")
    spark.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
