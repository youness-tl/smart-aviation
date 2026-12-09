"""Session Spark commune (Delta Lake + MinIO S3A) et chemins des couches.

Les jobs tournent dans le conteneur sa-jupyter (Spark 3.5.0) :
  docker exec -e PYTHONPATH=/home/jovyan sa-jupyter spark-submit --packages <PACKAGES> /home/jovyan/src/processing/<job>.py ...
Sous Git Bash, préfixer par MSYS_NO_PATHCONV=1.
"""
import os

PACKAGES = ",".join([
    "io.delta:delta-spark_2.12:3.1.0",
    "org.apache.hadoop:hadoop-aws:3.3.4",
    "org.apache.spark:spark-sql-kafka-0-10_2.12:3.5.0",
])

# Dossier data/ du projet vu par le job : /home/jovyan/data (Jupyter) ou /opt/smart-aviation/data (Airflow)
DATA_DIR = os.environ.get("SA_DATA_DIR", "/home/jovyan/data")
BRONZE = os.environ.get("SA_BRONZE_PATH", "s3a://bronze")
SILVER = os.environ.get("SA_SILVER_PATH", "s3a://silver")
GOLD = os.environ.get("SA_GOLD_PATH", "s3a://gold")


def share_local(path) -> None:
    """Rend une sortie locale (data/...) modifiable par tous : les jobs tournent sous deux utilisateurs différents
    (jovyan uid 1000 dans Jupyter, airflow uid 50000 dans Airflow) sur le même dossier monté. Ignore ce qui
    appartient à l'autre utilisateur (seul le propriétaire peut changer les droits)."""
    from pathlib import Path

    root = Path(str(path).removeprefix("file://"))
    if not root.exists():
        return
    for p in [root, *root.rglob("*")] if root.is_dir() else [root]:
        try:
            p.chmod(0o777 if p.is_dir() else 0o666)
        except OSError:
            pass


def write_text_shared(path, text: str) -> None:
    """Écrit un fichier par remplacement atomique (il suffit de pouvoir écrire dans le dossier, même si l'ancien
    fichier appartient à l'autre utilisateur), puis le rend modifiable par tous."""
    import os
    from pathlib import Path

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    share_local(path.parent)


def spark_session(app_name: str, **extra_conf):
    from pyspark.sql import SparkSession

    builder = (
        SparkSession.builder.appName(app_name)
        .config("spark.sql.extensions", "io.delta.sql.DeltaSparkSessionExtension")
        .config("spark.sql.catalog.spark_catalog", "org.apache.spark.sql.delta.catalog.DeltaCatalog")
        .config("spark.sql.sources.partitionOverwriteMode", "dynamic")
        .config("spark.sql.session.timeZone", "UTC")
        .config("spark.sql.parquet.compression.codec", "snappy")
        .config("spark.sql.shuffle.partitions", os.environ.get("SA_SHUFFLE_PARTITIONS", "16"))
        .config("spark.databricks.delta.schema.autoMerge.enabled", "true")
        .config("spark.hadoop.fs.s3a.endpoint", os.environ.get("SA_S3_ENDPOINT", "http://minio:9000"))
        .config("spark.hadoop.fs.s3a.access.key", os.environ["MINIO_ROOT_USER"])
        .config("spark.hadoop.fs.s3a.secret.key", os.environ["MINIO_ROOT_PASSWORD"])
        .config("spark.hadoop.fs.s3a.path.style.access", "true")
        .config("spark.hadoop.fs.s3a.connection.ssl.enabled", "false")
        .config("spark.hadoop.fs.s3a.impl", "org.apache.hadoop.fs.s3a.S3AFileSystem")
    )
    for key, value in extra_conf.items():
        builder = builder.config(key.replace("__", "."), value)
    spark = builder.getOrCreate()
    spark.sparkContext.setLogLevel("WARN")
    return spark


def table_exists(spark, path: str) -> bool:
    from delta.tables import DeltaTable

    try:
        return DeltaTable.isDeltaTable(spark, path)
    except Exception:  # noqa: BLE001 - chemin absent ou bucket vide
        return False


def merge_upsert(df, path: str, keys: list[str], partition_by: list[str] | None = None,
                 order_col: str | None = None, delete_col: str | None = None) -> None:
    """MERGE INTO idempotent : insère les nouvelles clés, met à jour les clés connues.

    order_col : ne met à jour que si la ligne entrante est plus récente.
    delete_col : colonne booléenne ; si vraie, la ligne est supprimée de la cible (CDC).
    """
    from delta.tables import DeltaTable

    spark = df.sparkSession
    if not table_exists(spark, path):
        out = df.filter(~df[delete_col]) if delete_col else df
        writer = out.write.format("delta").mode("overwrite")
        if partition_by:
            writer = writer.partitionBy(*partition_by)
        writer.save(path)
        return
    cond = " AND ".join(f"t.`{k}` <=> s.`{k}`" for k in keys)
    m = DeltaTable.forPath(spark, path).alias("t").merge(df.alias("s"), cond)
    newer = f"s.`{order_col}` >= t.`{order_col}`" if order_col else None
    if delete_col:
        m = m.whenMatchedDelete(condition=f"s.`{delete_col}`")
    m = m.whenMatchedUpdateAll(condition=newer) if newer else m.whenMatchedUpdateAll()
    m = m.whenNotMatchedInsertAll(condition=f"NOT s.`{delete_col}`" if delete_col else None)
    m.execute()
