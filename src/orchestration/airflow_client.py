"""Client minimal de l'API REST d'Airflow (authentification basique, activée dans docker-compose.yml).

Utilisé par scripts/trigger_retrain.py (workflow retrain.yml) et par l'API (POST /admin/trigger-retrain du site web).
"""
from __future__ import annotations

import os
from datetime import datetime, timezone

import requests

RETRAIN_DAG = "dag_retrain_trigger"
FINAL_STATES = {"success", "failed"}
VERDICT = {   # état de compare_promote -> phrase
    "success": "nouveau modèle enregistré et promu en Staging",
    "skipped": "candidat pas assez meilleur (ou données inchangées) : modèle en place conservé",
}


class AirflowClient:
    def __init__(self, url: str | None = None, user: str | None = None, password: str | None = None,
                 timeout: int = 30):
        self.url = (url or os.environ.get("AIRFLOW_URL", "http://localhost:8082")).rstrip("/") + "/api/v1"
        self.session = requests.Session()
        self.session.auth = (user or os.environ["AIRFLOW_ADMIN_USER"],
                             password or os.environ["AIRFLOW_ADMIN_PASSWORD"])
        self.timeout = timeout

    def trigger(self, dag_id: str = RETRAIN_DAG, conf: dict | None = None, prefix: str = "api") -> dict:
        self.session.patch(f"{self.url}/dags/{dag_id}", json={"is_paused": False},
                           timeout=self.timeout).raise_for_status()
        run_id = f"{prefix}__{datetime.now(timezone.utc):%Y%m%dT%H%M%S}"
        resp = self.session.post(f"{self.url}/dags/{dag_id}/dagRuns", timeout=self.timeout,
                                 json={"dag_run_id": run_id, "conf": conf or {}})
        resp.raise_for_status()
        return resp.json()

    def run(self, run_id: str, dag_id: str = RETRAIN_DAG) -> dict:
        resp = self.session.get(f"{self.url}/dags/{dag_id}/dagRuns/{run_id}", timeout=self.timeout)
        resp.raise_for_status()
        return resp.json()

    def task_states(self, run_id: str, dag_id: str = RETRAIN_DAG) -> dict[str, str | None]:
        resp = self.session.get(f"{self.url}/dags/{dag_id}/dagRuns/{run_id}/taskInstances", timeout=self.timeout)
        resp.raise_for_status()
        return {t["task_id"]: t["state"] for t in resp.json().get("task_instances", [])}


def verdict(state: str | None, tasks: dict[str, str | None]) -> str:
    """Phrase de résultat d'un réentraînement (pure, testée)."""
    if state == "failed":
        return "ÉCHEC : voir les journaux Airflow"
    if state not in FINAL_STATES:
        return "en cours"
    if tasks.get("dataset_check") == "skipped":
        return "données identiques au modèle de référence : pas de réentraînement (utiliser force)"
    return VERDICT.get(tasks.get("compare_promote") or "", "voir les journaux Airflow")
