"""Réentraînement à la demande (déclenché à la main, ou par une alerte de dérive).

  dataset_check -> train_candidate -> compare_promote -> notify

- dataset_check : SKIPPED si les features sont identiques à celles du modèle de référence (empreinte SHA-256),
  sauf avec le paramètre force=true.
- train_candidate : entraîne sans toucher au registre (data/processed/candidates/).
- compare_promote : enregistre le candidat seulement s'il gagne plus de retrain_min_gain d'AUC (0.01 par défaut) face
  à la Production (ou au Staging s'il n'y a pas de Production) ; sinon SKIPPED.
- DVC reste sur l'hôte (cache local Windows dans .dvc/config.local) : après un export par Airflow, lancer
  `dvc add data/processed/features_ml` puis `dvc push` depuis l'hôte pour versionner le nouveau jeu.
"""
from datetime import datetime, timedelta

from airflow import DAG
from airflow.models.param import Param
from sa_helpers import DEFAULT_ARGS, python_task

with DAG(
    dag_id="dag_retrain_trigger",
    description="Réentraînement du classifieur, comparaison au modèle en place et promotion",
    schedule=None,
    start_date=datetime(2026, 1, 1),
    catchup=False,
    max_active_runs=1,
    default_args=DEFAULT_ARGS,
    params={"force": Param(False, type="boolean", description="réentraîner même si les données n'ont pas changé")},
    tags=["smart-aviation", "ml"],
    doc_md=__doc__,
) as dag:
    dataset_check = python_task("dataset_check", "src.orchestration.tasks dataset-check --force {{ params.force }}")
    train_candidate = python_task("train_candidate", "src.ml.delay_classifier --candidate",
                                  execution_timeout=timedelta(hours=2))
    compare_promote = python_task(
        "compare_promote",
        "src.orchestration.tasks compare-promote --min-gain {{ var.value.get('retrain_min_gain', '0.01') }} "
        "--min-auc {{ var.value.get('promotion_min_auc', '0.80') }}",
    )
    notify = python_task("notify", "src.orchestration.tasks notify --kind modele --run-id '{{ run_id }}'")

    dataset_check >> train_candidate >> compare_promote >> notify
