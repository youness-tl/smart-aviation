"""Surveillance de la qualité ML (08:00 UTC) : rapport Evidently, métriques dans PostgreSQL, alerte.

  drift_report -> drift_alert

- drift_report (src/monitoring/drift_report.py) : DataDriftPreset + DataQualityPreset + TargetDriftPreset.
  Référence : période d'entraînement ; courant : les 7 derniers jours des features Gold (étiquetés : AUC « en
  production » jour par jour, dérive de la cible), ou les prédictions de l'API du jour s'il y en a au moins 200.
- Rapport HTML : s3://gold/reports/drift/<ds>/ ; métriques : table model_monitoring, exposées à Prometheus par
  monitoring-exporter:8001 et affichées dans Grafana (tableau de bord « Smart Aviation — Qualité ML »).
- drift_alert notifie si la dérive dépasse la Variable drift_threshold (0.3 par défaut) ou si le rapport lève une
  alerte rouge (dérive > 0,5, AUC < 0,75) ou qualité (valeurs manquantes > 5 %) ; SKIPPED sinon.
  Les mêmes seuils existent côté Prometheus (src/monitoring/alertmanager_rules.yml) -> Alertmanager.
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
