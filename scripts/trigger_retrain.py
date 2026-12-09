"""Déclenche dag_retrain_trigger par l'API REST d'Airflow, attend la fin et résume le résultat.

Utilisé par .github/workflows/retrain.yml (runner auto-hébergé, chaque dimanche à 03:00 UTC) et utilisable à la main :
    python scripts/trigger_retrain.py [--force] [--timeout-min 60]

Variables : AIRFLOW_URL (http://localhost:8082 par défaut), AIRFLOW_ADMIN_USER, AIRFLOW_ADMIN_PASSWORD (lues dans .env
si absentes de l'environnement). L'API REST d'Airflow doit accepter l'authentification basique
(AIRFLOW__API__AUTH_BACKENDS, réglé dans docker-compose.yml).

Code de sortie : 0 si le DAG a réussi (le candidat a été promu OU il n'apportait pas assez de gain : tâches SKIPPED),
1 si le DAG a échoué ou n'a pas fini à temps. Le résumé est aussi écrit dans $GITHUB_STEP_SUMMARY s'il existe.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.ingestion.common import load_env  # noqa: E402

DAG_ID = "dag_retrain_trigger"
FINAL = {"success", "failed"}
VERDICT = {   # état de compare_promote -> phrase
    "success": "nouveau modèle enregistré et promu en Staging",
    "skipped": "candidat pas assez meilleur (ou données inchangées) : modèle en place conservé",
}


def summary(run: dict, tasks: dict[str, str]) -> str:
    """Résumé Markdown (pur, testé)."""
    verdict = VERDICT.get(tasks.get("compare_promote", ""), "voir les journaux Airflow")
    if tasks.get("dataset_check") == "skipped":
        verdict = "données identiques au modèle de référence : pas de réentraînement (utiliser --force)"
    if run.get("state") == "failed":
        verdict = "ÉCHEC : voir les journaux Airflow"
    lines = [f"### Réentraînement — {run.get('dag_run_id')}", "", f"- État du DAG : **{run.get('state')}**",
             f"- Résultat : {verdict}", "", "| Tâche | État |", "|---|---|"]
    lines += [f"| {t} | {s} |" for t, s in tasks.items()]
    return "\n".join(lines)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--force", action="store_true", help="réentraîner même si les données n'ont pas changé")
    p.add_argument("--timeout-min", type=int, default=60)
    p.add_argument("--poll-s", type=int, default=20)
    args = p.parse_args(argv)
    for key in ("AIRFLOW_ADMIN_USER", "AIRFLOW_ADMIN_PASSWORD"):   # secret GitHub absent = chaîne vide : lire .env
        if not os.environ.get(key):
            os.environ.pop(key, None)
    load_env()
    url = os.environ.get("AIRFLOW_URL", "http://localhost:8082").rstrip("/") + "/api/v1"
    session = requests.Session()
    session.auth = (os.environ["AIRFLOW_ADMIN_USER"], os.environ["AIRFLOW_ADMIN_PASSWORD"])

    session.patch(f"{url}/dags/{DAG_ID}", json={"is_paused": False}, timeout=30).raise_for_status()
    run_id = f"github__{datetime.now(timezone.utc):%Y%m%dT%H%M%S}"
    resp = session.post(f"{url}/dags/{DAG_ID}/dagRuns", timeout=30,
                        json={"dag_run_id": run_id, "conf": {"force": args.force}})
    resp.raise_for_status()
    print(f"déclenché : {DAG_ID} / {run_id} (force={args.force})", flush=True)

    deadline = time.monotonic() + args.timeout_min * 60
    run = resp.json()
    while run["state"] not in FINAL and time.monotonic() < deadline:
        time.sleep(args.poll_s)
        run = session.get(f"{url}/dags/{DAG_ID}/dagRuns/{run_id}", timeout=30).json()
        print(f"  état : {run['state']}", flush=True)
    instances = session.get(f"{url}/dags/{DAG_ID}/dagRuns/{run_id}/taskInstances", timeout=30).json()
    tasks = {t["task_id"]: t["state"] for t in instances.get("task_instances", [])}
    text = summary(run, tasks)
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    if run["state"] != "success":
        print("délai dépassé" if run["state"] not in FINAL else "le DAG a échoué", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
