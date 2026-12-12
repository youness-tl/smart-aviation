"""Pipeline quotidien (02:00 UTC) : ingestion -> Bronze -> Silver -> Gold -> validation -> entraînement -> promotion.

  stream_bronze -> stream_silver ─┐
  bronze_batch  -> silver_batch  ─┴─> gold -> register_dataset ─┐       (Great Expectations à l'entrée de Silver)
                                          ├─> cube (Spark SQL GROUP BY CUBE) -> serving
                                          ├─> reconcile (Lambda : météo et compagnies batch + speed dans Gold)
                                          └─> export_features -> validate ─┴─> train -> evaluate -> promote -> notify
  stream_silver -> segmentation (K-Means + ALS) ─┐
  stream_silver -> rgpd_purge (effacements, conservation 90 j, VACUUM) ; cube + segmentation + rgpd_purge -> catalog
  export_features ───────────────────────────────┴─> serving (tables PostgreSQL de l'API) -> notify
  notify_failure (si une tâche échoue)

Seuil de promotion : Variable Airflow promotion_min_auc (0.80 par défaut, cahier des charges). Un modèle sous le seuil
reste en Staging : l'API peut l'utiliser, mais il n'est pas déclaré « Production ».
"""
from datetime import datetime, timedelta

from airflow import DAG
from airflow.utils.trigger_rule import TriggerRule
from sa_helpers import DEFAULT_ARGS, python_task, spark_job

with DAG(
    dag_id="dag_daily_pipeline",
    description="Ingestion, couches Delta, features, entraînement et promotion du classifieur de retard",
    schedule="0 2 * * *",
    start_date=datetime(2026, 1, 1),
    catchup=False,
    max_active_runs=1,
    max_active_tasks=1,          # un seul job Spark à la fois (mémoire du poste)
    default_args=DEFAULT_ARGS,
    dagrun_timeout=timedelta(hours=6),
    tags=["smart-aviation", "pipeline", "ml"],
    doc_md=__doc__,
) as dag:
    stream_bronze = spark_job("stream_bronze", "src/processing/bronze_layer.py", ["--once"])
    stream_silver = spark_job("stream_silver", "src/processing/silver_layer.py", ["stream", "--once"])
    bronze_batch = spark_job("bronze_batch", "src/ingestion/historical/bronze_batch.py", ["all"])
    silver_batch = spark_job("silver_batch", "src/processing/silver_layer.py", ["batch"])
    gold = spark_job("gold", "src/processing/gold_layer.py")
    cube = spark_job("cube", "src/processing/gold_cube.py")
    reconcile = spark_job("reconcile", "src/processing/gold_reconciliation.py")
    catalog = spark_job("catalog", "src/governance/build_catalog.py")
    rgpd_purge = spark_job("rgpd_purge", "src/governance/rgpd_purge.py")
    register_dataset = python_task("register_dataset", "src.processing.register_dataset")
    export_features = spark_job("export_features", "src/ml/export_features.py")
    validate = python_task("validate", "src.orchestration.tasks validate")
    segmentation = spark_job("segmentation", "src/ml/passenger_segmentation.py")
    serving = python_task("serving", "src.serving.build_serving")
    train = python_task("train", "src.ml.delay_classifier", execution_timeout=timedelta(hours=2))
    evaluate = python_task("evaluate", "src.orchestration.tasks evaluate --ds {{ ds }}")
    promote = python_task(
        "promote",
        "src.orchestration.tasks promote --ds {{ ds }} --min-auc {{ var.value.get('promotion_min_auc', '0.80') }}",
    )
    notify = python_task("notify", "src.orchestration.tasks notify --kind pipeline --ds {{ ds }} --run-id '{{ run_id }}'")
    notify_failure = python_task(
        "notify_failure",
        "src.orchestration.tasks notify --kind pipeline --run-id 'failed:{{ run_id }}' "
        "--message 'Échec du pipeline quotidien {{ ds }} : voir Airflow (dag_daily_pipeline)'",
        trigger_rule=TriggerRule.ONE_FAILED,
        retries=0,
    )

    stream_bronze >> stream_silver
    bronze_batch >> silver_batch
    [stream_silver, silver_batch] >> gold >> [register_dataset, export_features]
    export_features >> validate
    stream_silver >> segmentation
    gold >> cube
    gold >> reconcile                    # Lambda : vues batch + speed réconciliées dans Gold
    stream_silver >> rgpd_purge          # après la lecture du flux CDC : purge Bronze, conservation, VACUUM
    [cube, reconcile, segmentation, rgpd_purge] >> catalog >> notify
    [export_features, segmentation, cube] >> serving >> notify
    [register_dataset, validate] >> train >> evaluate >> promote >> notify
    [stream_bronze, stream_silver, bronze_batch, silver_batch, gold, register_dataset, export_features, validate,
     train, evaluate, promote, segmentation, cube, reconcile, serving, catalog, rgpd_purge] >> notify_failure
