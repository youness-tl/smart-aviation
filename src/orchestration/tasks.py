"""Tâches appelées par les DAGs Airflow (Phase 5) — une sous-commande par tâche.

Les DAGs restent minces : chaque tâche lance `python -m src.orchestration.tasks <commande>` dans /opt/sa-venv.
Le même code tourne sur l'hôte (tests, débogage) : les URL Docker (minio, mlflow, postgres) passent par localhost.

Code de sortie 99 = « rien à faire » : Airflow marque la tâche SKIPPED (skip_on_exit_code=99) et les tâches
suivantes sont sautées (ex. pas de dérive -> pas d'alerte ; candidat pas meilleur -> pas de promotion).

Sous-commandes :
  validate        contrôle Pandera de data/processed/features_ml
  evaluate        rapport Evidently de classification du modèle local (validation vs test) -> MinIO
  promote         Staging -> Production si AUC >= seuil ET meilleur que la Production actuelle
  drift-report    rapport Evidently de dérive (référence = entraînement, courant = J-1) -> MinIO + PostgreSQL
  drift-alert     notification si la part de colonnes en dérive dépasse le seuil, sinon 99
  dataset-check   99 si les données sont celles du modèle de référence (sauf --force)
  compare-promote enregistre le candidat s'il gagne plus de --min-gain d'AUC, sinon 99
  notify          insère une notification (idempotente) dans PostgreSQL, et Slack si SLACK_WEBHOOK_URL existe
"""
import argparse
import json
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from src.ingestion.common import PROJECT_ROOT, get_logger, load_env

SKIP = 99
# Colonnes calendaires : une fenêtre courte n'a qu'un jour de semaine / un mois, leur « dérive » est mécanique
DRIFT_EXCLUDED = ("dep_dow", "dep_month")
CLASSIFIER = "smart-aviation-delay-classifier"
STATE_DIR = PROJECT_ROOT / "data" / "processed" / "orchestration"   # décisions transmises entre tâches
REPORTS_BUCKET = "gold"
MONITORING_DDL = """
CREATE TABLE IF NOT EXISTS model_monitoring (
    id          SERIAL PRIMARY KEY,
    run_date    DATE NOT NULL,
    model_name  VARCHAR(100) NOT NULL,
    metric      VARCHAR(100) NOT NULL,
    value       DOUBLE PRECISION,
    details     JSONB DEFAULT '{}',
    created_at  TIMESTAMP DEFAULT NOW(),
    UNIQUE (run_date, model_name, metric)
)"""

log = get_logger("orchestration")


# ---------------------------------------------------------------- règles de décision (pures, testées sur l'hôte)
def should_promote(candidate_auc: float, production_auc: float | None, min_auc: float) -> tuple[bool, str]:
    """Promotion quotidienne : seuil absolu du cahier des charges ET pas de régression face à la Production."""
    if candidate_auc < min_auc:
        return False, f"AUC {candidate_auc:.4f} < seuil {min_auc:.2f}"
    if production_auc is not None and candidate_auc <= production_auc:
        return False, f"AUC {candidate_auc:.4f} <= Production {production_auc:.4f}"
    return True, f"AUC {candidate_auc:.4f} >= seuil {min_auc:.2f}" + (
        f" et > Production {production_auc:.4f}" if production_auc is not None else " (pas de Production)")


def candidate_wins(candidate_auc: float, reference_auc: float | None, min_gain: float) -> tuple[bool, str]:
    """Réentraînement : le candidat doit battre la référence d'au moins min_gain (évite de changer pour du bruit)."""
    if reference_auc is None:
        return True, "aucun modèle de référence"
    gain = candidate_auc - reference_auc
    if gain > min_gain:
        return True, f"gain {gain:+.4f} > {min_gain}"
    return False, f"gain {gain:+.4f} <= {min_gain}"


def drift_detected(share_drifted: float, threshold: float) -> bool:
    return share_drifted > threshold


def idempotency_key(kind: str, run_id: str) -> str:
    """Une seule notification par (type, exécution du DAG), même si la tâche est relancée."""
    return f"{kind}:{run_id}"[:100]


# ---------------------------------------------------------------- outils
def in_docker() -> bool:
    return Path("/.dockerenv").exists()


def write_state(name: str, payload: dict) -> Path:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    path = STATE_DIR / f"{name}.json"
    path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    return path


def read_state(name: str) -> dict:
    path = STATE_DIR / f"{name}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def pg_connect():
    import psycopg2

    load_env()
    return psycopg2.connect(host="postgres" if in_docker() else "localhost", port=5432,
                            dbname=os.environ["POSTGRES_DB"], user=os.environ["POSTGRES_USER"],
                            password=os.environ["POSTGRES_PASSWORD"])


def s3_client():
    import boto3

    from src.processing.register_dataset import host_url

    load_env()
    endpoint = host_url(os.environ.get("MLFLOW_S3_ENDPOINT_URL", ""), "http://minio:9000")
    credentials = {"aws_access_key_id": os.environ["MINIO_ROOT_USER"],
                   "aws_secret_access_key": os.environ["MINIO_ROOT_PASSWORD"]}   # lus dans .env, jamais en dur
    return boto3.client("s3", endpoint_url=endpoint, **credentials)


def upload_report(report, key: str) -> str:
    """Sauvegarde le rapport Evidently en local (data/processed/reports, ignoré par git) puis dans MinIO."""
    local = PROJECT_ROOT / "data" / "processed" / "reports" / key
    local.parent.mkdir(parents=True, exist_ok=True)
    report.save_html(str(local))
    s3_client().upload_file(str(local), REPORTS_BUCKET, f"reports/{key}", ExtraArgs={"ContentType": "text/html"})
    return f"s3://{REPORTS_BUCKET}/reports/{key}"


def stage_version(client, name: str, stage: str):
    versions = [v for v in client.search_model_versions(f"name='{name}'") if v.current_stage == stage]
    return max(versions, key=lambda v: int(v.version)) if versions else None


def version_auc(client, version) -> float | None:
    if version is None:
        return None
    return client.get_run(version.run_id).data.metrics.get("test_auc")


def local_model():
    import joblib

    from src.ml import common

    meta = json.loads((common.MODELS_DIR / "delay_classifier.json").read_text(encoding="utf-8"))
    return joblib.load(common.MODELS_DIR / "delay_classifier.joblib"), meta


# ---------------------------------------------------------------- sous-commandes
def cmd_validate(args) -> int:
    from src.ml import common
    from src.processing.schema_validator import validate

    df = common.load_features()
    validate(df, "gold_features")
    days = df["flight_date"].nunique()
    log.info("features_valid", rows=len(df), days=days, start=str(df["flight_date"].min()),
             end=str(df["flight_date"].max()), fingerprint=common.data_fingerprint())
    if len(df) < args.min_rows:
        log.error("too_few_rows", rows=len(df), min_rows=args.min_rows)
        return 1
    return 0


def cmd_evaluate(args) -> int:
    """Rapport de classification : validation (référence) vs test (courant), avec le seuil de décision retenu."""
    from evidently import ColumnMapping
    from evidently.metric_preset import ClassificationPreset
    from evidently.report import Report

    from src.ml import common

    model, meta = local_model()
    split = common.temporal_split(common.load_features())
    frames = []
    for part in (split.val, split.test):
        out = common.X(part).copy()
        out["is_delayed"] = part["is_delayed"].astype(int).values
        out["proba"] = model.predict_proba(common.X(part))[:, 1]
        frames.append(out)
    report = Report(metrics=[ClassificationPreset(probas_threshold=meta["decision_threshold"])])
    report.run(reference_data=frames[0], current_data=frames[1],
               column_mapping=ColumnMapping(target="is_delayed", prediction="proba", pos_label=1))
    uri = upload_report(report, f"classification/{args.ds}/delay_classifier.html")
    result = {"ds": args.ds, "report": uri, "best_model": meta["best_model"], "run_id": meta["run_id"],
              "test_auc": meta["test_metrics"]["auc"], "test_f1": meta["test_metrics"]["f1"]}
    write_state("evaluate", result)
    log.info("classification_report", **result)
    return 0


def cmd_promote(args) -> int:
    from mlflow.tracking import MlflowClient

    from src.ml import common

    common.setup_mlflow()
    client = MlflowClient()
    staging, production = stage_version(client, CLASSIFIER, "Staging"), stage_version(client, CLASSIFIER, "Production")
    if staging is None:
        log.error("no_staging_version", model=CLASSIFIER)
        return 1
    ok, reason = should_promote(version_auc(client, staging), version_auc(client, production), args.min_auc)
    if ok:
        client.transition_model_version_stage(CLASSIFIER, staging.version, "Production", archive_existing_versions=True)
    result = {"ds": args.ds, "model": CLASSIFIER, "version": staging.version, "promoted": ok, "reason": reason,
              "production_version": staging.version if ok else (production.version if production else None)}
    write_state("promote", result)
    log.info("promotion_decision", **result)
    return 0


def drift_frames(args):
    """Référence = période d'entraînement ; courant = prédictions de l'API du jour ds (table predictions, Phase 6),
    à défaut les --window derniers jours des features Gold (= la période de test, jamais vue à l'entraînement)."""
    import pandas as pd

    from src.ml import common
    from src.processing.feature_contract import FEATURE_COLUMNS

    df = common.load_features()
    split = common.temporal_split(df)
    reference = split.train
    if "flight_date" in df:
        cutoff = sorted(df["flight_date"].unique())[-args.window]
        reference = reference[reference["flight_date"] < cutoff]
    current, source = None, "gold"
    try:   # Phase 6 : l'API écrit ses prédictions (features + proba) dans PostgreSQL
        with pg_connect() as conn:
            current = pd.read_sql("SELECT * FROM predictions WHERE created_at::date = %(d)s", conn,
                                  params={"d": args.ds})
        source = "api_predictions"
    except Exception:   # noqa: BLE001 - table absente avant la Phase 6
        current = None
    if current is None or current.empty or not set(FEATURE_COLUMNS) <= set(current.columns):
        days = sorted(df["flight_date"].unique())[-args.window:]
        current, source = df[df["flight_date"].isin(days)], f"gold_last_{len(days)}_days"
    if args.sample and len(reference) > args.sample:
        reference = reference.sample(args.sample, random_state=42)
    model, _ = local_model()
    frames = []
    for part in (reference, current):
        out = common.X(part).drop(columns=list(DRIFT_EXCLUDED))
        out["prediction"] = model.predict_proba(common.X(part))[:, 1]
        frames.append(out)
    return frames[0], frames[1], source, str(current["flight_date"].max()) if "flight_date" in current else args.ds


def cmd_drift_report(args) -> int:
    from evidently import ColumnMapping
    from evidently.metric_preset import DataDriftPreset
    from evidently.report import Report

    from src.processing.feature_contract import CATEGORICAL_FEATURES, NUMERIC_FEATURES

    reference, current, source, current_day = drift_frames(args)
    report = Report(metrics=[DataDriftPreset()])
    report.run(reference_data=reference, current_data=current,
               column_mapping=ColumnMapping(
                   numerical_features=[c for c in NUMERIC_FEATURES if c not in DRIFT_EXCLUDED] + ["prediction"],
                   categorical_features=CATEGORICAL_FEATURES))
    dataset = next(m["result"] for m in report.as_dict()["metrics"] if m["metric"] == "DatasetDriftMetric")
    columns = next(m["result"] for m in report.as_dict()["metrics"] if m["metric"] == "DataDriftTable")
    drifted = sorted(c for c, r in columns["drift_by_columns"].items() if r["drift_detected"])
    uri = upload_report(report, f"drift/{args.ds}/delay_classifier.html")
    result = {"ds": args.ds, "source": source, "current_day": current_day, "n_reference": len(reference),
              "n_current": len(current), "share_drifted": dataset["share_of_drifted_columns"],
              "n_drifted": dataset["number_of_drifted_columns"], "drifted_columns": drifted,
              "prediction_drift": "prediction" in drifted, "report": uri}
    with pg_connect() as conn, conn.cursor() as cur:
        cur.execute(MONITORING_DDL)
        for metric, value in (("share_drifted_columns", result["share_drifted"]),
                              ("n_drifted_columns", result["n_drifted"]),
                              ("prediction_drift", float(result["prediction_drift"])),
                              ("n_current_rows", result["n_current"])):
            cur.execute("""INSERT INTO model_monitoring (run_date, model_name, metric, value, details)
                           VALUES (%s, %s, %s, %s, %s)
                           ON CONFLICT (run_date, model_name, metric)
                           DO UPDATE SET value = EXCLUDED.value, details = EXCLUDED.details, created_at = NOW()""",
                        (args.ds, CLASSIFIER, metric, value, json.dumps(result)))
    write_state("drift", result)
    log.info("drift_report", **{k: v for k, v in result.items() if k != "drifted_columns"}, drifted=drifted[:10])
    return 0


def cmd_drift_alert(args) -> int:
    result = read_state("drift")
    if not result:
        log.error("no_drift_state")
        return 1
    if not drift_detected(result["share_drifted"], args.threshold):
        log.info("no_drift", share=result["share_drifted"], threshold=args.threshold)
        return SKIP
    message = (f"Dérive détectée le {result['ds']} : {result['share_drifted']:.0%} des colonnes "
               f"({', '.join(result['drifted_columns'][:8])}). Rapport : {result['report']}")
    insert_notification("drift", args.run_id, message)
    return 0


def cmd_dataset_check(args) -> int:
    from mlflow.tracking import MlflowClient

    from src.ml import common

    common.setup_mlflow()
    client = MlflowClient()
    reference = stage_version(client, CLASSIFIER, "Production") or stage_version(client, CLASSIFIER, "Staging")
    current = common.data_fingerprint()
    trained_on = client.get_run(reference.run_id).data.tags.get("dataset_fingerprint") if reference else None
    result = {"fingerprint": current, "reference_version": reference.version if reference else None,
              "reference_fingerprint": trained_on, "dvc_dataset_hash": common.dvc_hash(
                  common.FEATURES_PATH.parent / "features_ml.dvc"), "force": args.force}
    write_state("dataset_check", result)
    log.info("dataset_check", **result)
    if current == trained_on and not args.force:
        log.info("dataset_unchanged", note="données identiques au modèle de référence : pas de réentraînement")
        return SKIP
    return 0


def cmd_compare_promote(args) -> int:
    from mlflow.tracking import MlflowClient

    from src.ml import common

    mlflow = common.setup_mlflow()
    meta = json.loads((common.CANDIDATES_DIR / "delay_classifier.json").read_text(encoding="utf-8"))
    client = MlflowClient()
    production = stage_version(client, CLASSIFIER, "Production")
    reference = production or stage_version(client, CLASSIFIER, "Staging")
    candidate_auc = meta["test_metrics"]["auc"]
    ok, reason = candidate_wins(candidate_auc, version_auc(client, reference), args.min_gain)
    result = {"candidate_run": meta["run_id"], "candidate_auc": candidate_auc, "reference_version":
              reference.version if reference else None, "reference_auc": version_auc(client, reference),
              "registered": ok, "reason": reason}
    if ok:
        version = common.register(mlflow, meta["run_id"], "model", CLASSIFIER,
                                  {"decision_threshold": round(meta["decision_threshold"], 4),
                                   "algorithm": meta["best_model"], "test_auc": round(candidate_auc, 4),
                                   "source": "dag_retrain_trigger"})
        promoted, why = should_promote(candidate_auc, version_auc(client, production), args.min_auc)
        if promoted:
            client.transition_model_version_stage(CLASSIFIER, version, "Production", archive_existing_versions=True)
        result.update(version=version, promoted=promoted, promotion_reason=why)
    write_state("retrain", result)
    log.info("retrain_decision", **result)
    return 0 if ok else SKIP


def insert_notification(kind: str, run_id: str, message: str) -> bool:
    """INSERT idempotent ; retourne False si la notification existait déjà (tâche relancée)."""
    with pg_connect() as conn, conn.cursor() as cur:
        cur.execute("""INSERT INTO notifications (message, type, idempotency_key) VALUES (%s, %s, %s)
                       ON CONFLICT (idempotency_key) DO NOTHING RETURNING id""",
                    (message, kind, idempotency_key(kind, run_id)))
        created = cur.fetchone() is not None
    log.info("notification", kind=kind, created=created, message=message)
    webhook = os.environ.get("SLACK_WEBHOOK_URL")
    if created and webhook:
        import requests

        requests.post(webhook, json={"text": f"[Smart Aviation] {message}"}, timeout=10).raise_for_status()
    return created


def daily_message(ds: str) -> str:
    evaluation, promotion = read_state("evaluate"), read_state("promote")
    parts = [f"Pipeline quotidien {ds} terminé."]
    if evaluation:
        parts.append(f"Modèle {evaluation['best_model']} : AUC test {evaluation['test_auc']:.3f}, "
                     f"F1 {evaluation['test_f1']:.3f}.")
    if promotion:
        parts.append(("Promu en Production" if promotion["promoted"] else "Non promu") + f" ({promotion['reason']}).")
    return " ".join(parts)


def retrain_message() -> str:
    r = read_state("retrain")
    if not r:
        return "Réentraînement terminé."
    return (f"Réentraînement : candidat AUC {r['candidate_auc']:.3f}, version {r.get('version')} enregistrée"
            + (", promue en Production." if r.get("promoted") else f" en Staging ({r.get('promotion_reason')})."))


def cmd_notify(args) -> int:
    load_env()
    message = args.message or {"pipeline": lambda: daily_message(args.ds), "modele": retrain_message}[args.kind]()
    insert_notification(args.kind, args.run_id, message)
    return 0


# ---------------------------------------------------------------- CLI
def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)
    today = date.today().isoformat()

    s = sub.add_parser("validate")
    s.add_argument("--min-rows", type=int, default=10_000)
    s.set_defaults(fn=cmd_validate)
    s = sub.add_parser("evaluate")
    s.add_argument("--ds", default=today)
    s.set_defaults(fn=cmd_evaluate)
    s = sub.add_parser("promote")
    s.add_argument("--ds", default=today)
    s.add_argument("--min-auc", type=float, default=0.80)
    s.set_defaults(fn=cmd_promote)
    s = sub.add_parser("drift-report")
    s.add_argument("--ds", default=today)
    s.add_argument("--sample", type=int, default=50_000, help="taille max. de la référence (mémoire)")
    s.add_argument("--window", type=int, default=7, help="jours Gold récents comparés à la référence")
    s.set_defaults(fn=cmd_drift_report)
    s = sub.add_parser("drift-alert")
    s.add_argument("--threshold", type=float, default=0.3)
    s.add_argument("--run-id", default=datetime.now(timezone.utc).isoformat())
    s.set_defaults(fn=cmd_drift_alert)
    s = sub.add_parser("dataset-check")
    s.add_argument("--force", type=lambda v: str(v).lower() in ("1", "true", "yes"), default=False)
    s.set_defaults(fn=cmd_dataset_check)
    s = sub.add_parser("compare-promote")
    s.add_argument("--min-gain", type=float, default=0.01)
    s.add_argument("--min-auc", type=float, default=0.80)
    s.set_defaults(fn=cmd_compare_promote)
    s = sub.add_parser("notify")
    s.add_argument("--kind", choices=["pipeline", "drift", "modele"], required=True)
    s.add_argument("--run-id", required=True)
    s.add_argument("--ds", default=today)
    s.add_argument("--message")
    s.set_defaults(fn=cmd_notify)
    return p


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
