"""Contrôle des effets des DAGs (utilisé par scripts/test-phase5.ps1) — chaque ligne : CHECK <nom> OK|FAIL [détail].

Vérifie ce que les exécutions réelles ont laissé : rapports Evidently dans MinIO, métriques de dérive et notifications
dans PostgreSQL, décisions des tâches, et cohérence du registre MLflow (au plus une version Production).
"""
import sys

from src.orchestration import tasks

failures = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global failures
    failures += 0 if ok else 1
    print(f"CHECK {name} {'OK' if ok else 'FAIL'} {detail}".rstrip(), flush=True)


def main() -> int:
    s3 = tasks.s3_client()
    for kind in ("classification", "drift"):
        keys = [o["Key"] for o in s3.list_objects_v2(Bucket=tasks.REPORTS_BUCKET, Prefix=f"reports/{kind}/")
                .get("Contents", []) if o["Key"].endswith(".html")]
        check(f"minio.reports.{kind}", bool(keys), keys[-1] if keys else "aucun rapport")

    with tasks.pg_connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT metric, value FROM model_monitoring WHERE run_date = (SELECT max(run_date) FROM "
                    "model_monitoring) ORDER BY metric")
        metrics = dict(cur.fetchall())
        check("postgres.model_monitoring", "share_drifted_columns" in metrics,
              " ".join(f"{k}={v:g}" for k, v in metrics.items()))
        cur.execute("SELECT type, count(*) FROM notifications WHERE idempotency_key IS NOT NULL GROUP BY type")
        counts = dict(cur.fetchall())
        check("postgres.notifications.pipeline", counts.get("pipeline", 0) >= 1, str(counts))
        cur.execute("SELECT count(*) FROM notifications GROUP BY idempotency_key HAVING count(*) > 1")
        check("postgres.notifications.idempotent", cur.fetchone() is None)

    for state in ("evaluate", "promote", "drift", "dataset_check"):
        content = tasks.read_state(state)
        check(f"state.{state}", bool(content), str({k: content[k] for k in list(content)[:3]}) if content else "")
    promote = tasks.read_state("promote")
    if promote:
        check("promote.reason", bool(promote.get("reason")), promote.get("reason", ""))

    from mlflow.tracking import MlflowClient

    from src.ml import common

    common.setup_mlflow()
    client = MlflowClient()
    versions = client.search_model_versions(f"name='{tasks.CLASSIFIER}'")
    stages = [v.current_stage for v in versions]
    check("mlflow.one_staging", stages.count("Staging") == 1, f"versions={len(versions)}")
    check("mlflow.at_most_one_production", stages.count("Production") <= 1, f"production={stages.count('Production')}")
    latest = max(versions, key=lambda v: int(v.version))
    tags = client.get_run(latest.run_id).data.tags
    check("mlflow.latest_has_fingerprint", len(tags.get("dataset_fingerprint", "")) == 64, f"version={latest.version}")
    check("mlflow.latest_git_commit", len(tags.get("git_commit", "")) == 40, tags.get("git_commit", ""))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
