"""Enregistre le manifeste du jeu Gold features_ml dans MLflow (expérience smart-aviation-datasets).

À lancer sur l'hôte après gold_layer.py : python -m src.processing.register_dataset
Idempotent : si un run porte déjà le même dataset_sha256, rien n'est ajouté.
--verify : n'enregistre rien, code 0 si le manifeste actuel est déjà dans MLflow, 1 sinon.
"""
import argparse
import json
import os
import sys
from pathlib import Path

from src.ingestion.common import get_logger, load_env

BUCKET = "gold"
PREFIX = "_manifests/features_ml/"
EXPERIMENT = "smart-aviation-datasets"

log = get_logger("register_dataset")


def host_url(url: str, default: str) -> str:
    """Les URL de .env visent le réseau Docker (minio, mlflow) : sur l'hôte on passe par localhost."""
    if not url or Path("/.dockerenv").exists():
        return url or default
    return url.replace("//minio:", "//localhost:").replace("//mlflow:", "//localhost:")


def read_manifest(s3) -> dict:
    objects = s3.list_objects_v2(Bucket=BUCKET, Prefix=PREFIX).get("Contents", [])
    parts = [o["Key"] for o in objects if o["Key"].rsplit("/", 1)[-1].startswith("part-") and o["Size"] > 0]
    if len(parts) != 1:
        raise FileNotFoundError(f"manifeste introuvable dans s3://{BUCKET}/{PREFIX} (lancer gold_layer.py)")
    return json.loads(s3.get_object(Bucket=BUCKET, Key=parts[0])["Body"].read().decode("utf-8"))


def find_run(manifest: dict, mlflow) -> str | None:
    if mlflow.get_experiment_by_name(EXPERIMENT) is None:
        return None
    runs = mlflow.search_runs(experiment_names=[EXPERIMENT],
                              filter_string=f"tags.dataset_sha256 = '{manifest['sha256']}'")
    return runs.iloc[0]["run_id"] if len(runs) else None


def register(manifest: dict, mlflow) -> str:
    existing = find_run(manifest, mlflow)
    if existing:
        return existing
    mlflow.set_experiment(EXPERIMENT)
    with mlflow.start_run(run_name=f"features_ml-{manifest['sha256'][:12]}") as run:
        mlflow.set_tags({"dataset": manifest["dataset"], "dataset_sha256": manifest["sha256"],
                         "dataset_path": manifest["path"]})
        mlflow.log_params({"rows": manifest["rows"], "n_features": len(manifest["feature_columns"]),
                           "min_date": manifest["min_date"], "max_date": manifest["max_date"]})
        mlflow.log_metric("delay_rate", manifest["delay_rate"])
        mlflow.log_dict(manifest, "dataset/features_ml_manifest.json")
        return run.info.run_id


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--verify", action="store_true")
    args = p.parse_args(argv)
    load_env()
    import boto3
    import mlflow

    s3_url = host_url(os.environ.get("MLFLOW_S3_ENDPOINT_URL", ""), "http://localhost:9000")
    os.environ["MLFLOW_S3_ENDPOINT_URL"] = s3_url
    os.environ.setdefault("AWS_ACCESS_KEY_ID", os.environ.get("MINIO_ROOT_USER", ""))
    os.environ.setdefault("AWS_SECRET_ACCESS_KEY", os.environ.get("MINIO_ROOT_PASSWORD", ""))
    mlflow.set_tracking_uri(host_url(os.environ.get("MLFLOW_TRACKING_URI", ""), "http://localhost:5000"))
    s3 = boto3.client("s3", endpoint_url=s3_url)
    manifest = read_manifest(s3)
    if args.verify:
        run_id = find_run(manifest, mlflow)
        log.info("dataset_verified" if run_id else "dataset_not_registered", sha256=manifest["sha256"], run_id=run_id)
        return 0 if run_id else 1
    run_id = register(manifest, mlflow)
    log.info("dataset_registered", sha256=manifest["sha256"], rows=manifest["rows"], run_id=run_id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
