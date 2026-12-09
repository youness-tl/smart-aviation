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
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.ingestion.common import load_env  # noqa: E402
from src.orchestration.airflow_client import FINAL_STATES, RETRAIN_DAG, AirflowClient, verdict  # noqa: E402


def summary(run: dict, tasks: dict[str, str]) -> str:
    """Résumé Markdown (pur, testé)."""
    lines = [f"### Réentraînement — {run.get('dag_run_id')}", "", f"- État du DAG : **{run.get('state')}**",
             f"- Résultat : {verdict(run.get('state'), tasks)}", "", "| Tâche | État |", "|---|---|"]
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
    client = AirflowClient()
    run = client.trigger(conf={"force": args.force}, prefix="github")
    run_id = run["dag_run_id"]
    print(f"déclenché : {RETRAIN_DAG} / {run_id} (force={args.force})", flush=True)

    deadline = time.monotonic() + args.timeout_min * 60
    while run["state"] not in FINAL_STATES and time.monotonic() < deadline:
        time.sleep(args.poll_s)
        run = client.run(run_id)
        print(f"  état : {run['state']}", flush=True)
    text = summary(run, client.task_states(run_id))
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    if run["state"] != "success":
        print("délai dépassé" if run["state"] not in FINAL_STATES else "le DAG a échoué", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
