"""Surveillance de la dérive (08:00 UTC) : rapport Evidently, métriques dans PostgreSQL, alerte au-delà du seuil.

  drift_report -> drift_alert

- Référence : période d'entraînement du modèle ; courant : prédictions de l'API de J-1 (table predictions, Phase 6),
  à défaut le dernier jour des features Gold.
- Rapport HTML : s3://gold/reports/drift/<ds>/ ; métriques : table model_monitoring (lue par Grafana).
- drift_alert est SKIPPED si la part de colonnes en dérive <= Variable drift_threshold (0.3 par défaut).
"""
from datetime import datetime

from airflow import DAG
from sa_helpers import DEFAULT_ARGS, python_task

with DAG(
    dag_id="dag_drift_monitoring",
    description="Dérive des données et des prédictions (Evidently) avec alerte",
    schedule="0 8 * * *",
    start_date=datetime(2026, 1, 1),
    catchup=False,
    max_active_runs=1,
    default_args=DEFAULT_ARGS,
    tags=["smart-aviation", "monitoring", "ml"],
    doc_md=__doc__,
) as dag:
    drift_report = python_task("drift_report", "src.orchestration.tasks drift-report --ds {{ ds }}")
    drift_alert = python_task(
        "drift_alert",
        "src.orchestration.tasks drift-alert --run-id '{{ run_id }}' "
        "--threshold {{ var.value.get('drift_threshold', '0.3') }}",
    )

    drift_report >> drift_alert
