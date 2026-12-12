"""RGPD dans le lakehouse : effacement, minimisation et durée de conservation (job Spark quotidien).

1. Minimisation Silver : silver/bookings_passagers ne garde que l'identifiant, la date de création et sim_ref (nom de
   code des passagers simulés) ; nom et prénom retirés s'ils sont encore présents (migration idempotente).
2. Droit à l'effacement : pour chaque demande enregistrée par l'API (table rgpd_demandes, type « effacement », pas
   encore purgée), suppression dans Bronze (stream_bookings_cdc) des événements CDC de ce passager ANTÉRIEURS à
   l'effacement (ils contiennent nom et prénom ; e-mail et téléphone sont exclus par Debezium). L'événement
   d'effacement lui-même (fiche vide) est gardé, pour qu'un rejeu de Bronze reproduise l'état effacé.
   La date est notée dans rgpd_demandes.
3. Conservation : les messages des flux Bronze (stream_*) plus anciens que SA_BRONZE_RETENTION_DAYS (90) jours sont
   supprimés (Silver et Gold gardent les données nettoyées et agrégées).
4. VACUUM (7 jours, minimum Delta) : les fichiers Parquet des anciennes versions, qui contiennent encore les lignes
   supprimées, sont effacés physiquement de MinIO.

Les lectures en flux de Bronze (silver_layer.py) ignorent ces suppressions (option skipChangeCommits).
Lancement : scripts/spark-job.ps1 src/governance/rgpd_purge.py   (tâche Airflow « rgpd_purge » du DAG quotidien)
"""
import os
import sys

from src.processing.spark_common import BRONZE, SILVER, spark_session, table_exists

CDC_TABLE = f"{BRONZE}/stream_bookings_cdc"
STREAM_TABLES = ["stream_flights_raw", "stream_weather", "stream_sensors", "stream_bookings_cdc", "stream_rejected"]
PII_SILVER_COLUMNS = ["nom", "prenom", "email", "telephone"]


def erasure_condition(requests: list[tuple[int, int]]) -> str | None:
    """Prédicat SQL des événements CDC à supprimer : (passager, horodatage de l'effacement en ms)."""
    parts = [f"(id = {int(pid)} AND cdc_ts_ms < {int(ts_ms)})" for pid, ts_ms in requests]
    return f"cdc_table = 'passagers' AND ({' OR '.join(parts)})" if parts else None


def pg_connect():
    """Connexion au registre (variables POSTGRES_* de .env, transmises aux conteneurs Spark et Airflow)."""
    import psycopg2

    return psycopg2.connect(host=os.environ.get("SA_PG_HOST", "postgres"), port=int(os.environ.get("SA_PG_PORT", "5432")),
                            dbname=os.environ["POSTGRES_DB"], user=os.environ["POSTGRES_USER"],
                            password=os.environ["POSTGRES_PASSWORD"])


def pending_requests() -> list[tuple[int, int, int]]:
    """(id de la demande, passager, effacement en ms epoch) des demandes non purgées."""
    with pg_connect() as conn, conn.cursor() as cur:
        cur.execute("""SELECT id, passager_id, (extract(epoch FROM base_traitee_at) * 1000)::bigint
                       FROM rgpd_demandes WHERE type = 'effacement' AND bronze_purge_at IS NULL
                         AND base_traitee_at IS NOT NULL""")
        return cur.fetchall()


def mark_done(ids: list[int]) -> None:
    with pg_connect() as conn, conn.cursor() as cur:
        cur.execute("UPDATE rgpd_demandes SET bronze_purge_at = timezone('UTC', now()) WHERE id = ANY(%s)", (ids,))


def minimise_silver(spark) -> bool:
    path = f"{SILVER}/bookings_passagers"
    if not table_exists(spark, path):
        return False
    df = spark.read.format("delta").load(path)
    pii = [c for c in PII_SILVER_COLUMNS if c in df.columns]
    if not pii:
        return False
    from src.processing.silver_layer import minimise_passagers

    df = minimise_passagers(df) if "nom" in df.columns else df
    df.drop(*[c for c in pii if c in df.columns]).write.format("delta").mode("overwrite") \
        .option("overwriteSchema", "true").save(path)
    print(f"RGPD silver/bookings_passagers : colonnes retirées {pii}")
    return True


def main() -> int:
    from delta.tables import DeltaTable

    spark = spark_session("rgpd_purge")
    spark.conf.set("spark.databricks.delta.retentionDurationCheck.enabled", "true")   # VACUUM >= 7 jours
    minimise_silver(spark)

    try:
        requests = pending_requests()
    except Exception as e:  # noqa: BLE001 - base indisponible : la conservation et le VACUUM s'appliquent quand même
        print(f"RGPD registre illisible : {str(e)[:150]}")
        requests = []
    if requests and table_exists(spark, CDC_TABLE):
        cond = erasure_condition([(pid, ts) for _, pid, ts in requests])
        cdc = DeltaTable.forPath(spark, CDC_TABLE)
        before = cdc.toDF().filter(cond).count()
        cdc.delete(cond)
        print(f"RGPD effacement : {len(requests)} demande(s), {before} événement(s) CDC supprimé(s) de Bronze")
    if requests:
        mark_done([r[0] for r in requests])

    days = int(os.environ.get("SA_BRONZE_RETENTION_DAYS", "90"))
    for name in STREAM_TABLES:
        path = f"{BRONZE}/{name}"
        if not table_exists(spark, path):
            continue
        t = DeltaTable.forPath(spark, path)
        old = f"kafka_ts < current_timestamp() - INTERVAL {days} DAYS"
        n = t.toDF().filter(old).count()
        if n:
            t.delete(old)
        t.vacuum(168)
        print(f"RGPD conservation {name} : {n} message(s) de plus de {days} j supprimé(s), VACUUM 7 j")
    spark.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
