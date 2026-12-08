"""Contrôle du registre MLflow après la Phase 4 (utilisé par scripts/test-phase4.ps1).

Pour chaque modèle : une version en Staging, traçabilité (git_commit, dvc_dataset_hash), métriques minimales,
puis chargement du classifieur Staging et prédiction pour un vol CMN -> CDG de Royal Air Maroc (compagnie inconnue).
Chaque ligne commence par CHECK <nom> OK|FAIL.
"""
import sys

import pandas as pd

from src.ml import common
from src.processing.feature_contract import CATEGORICAL_FEATURES, NUMERIC_FEATURES

MODELS = {
    "smart-aviation-delay-classifier": lambda m: m["test_auc"] > 0.6,
    "smart-aviation-delay-regressor": lambda m: m["test_mae"] <= 1.02 * m["test_mae_baseline_median"],
    "smart-aviation-delay-cause": lambda m: m["test_macro_f1"] > 0.2,          # hasard sur 5 classes = 0,2
    "smart-aviation-sensor-anomaly": lambda m: m["detection_rate"] >= 0.9 and m["false_positive_rate"] <= 0.05,
}
LINEAGE = {"smart-aviation-delay-classifier", "smart-aviation-delay-regressor", "smart-aviation-delay-cause"}

failures = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global failures
    failures += 0 if ok else 1
    print(f"CHECK {name} {'OK' if ok else 'FAIL'} {detail}".rstrip(), flush=True)


def cmn_example() -> pd.DataFrame:
    row = {c: 0.0 for c in NUMERIC_FEATURES}
    row.update(dep_hour_local=8, dep_dow=2, dep_month=12, distance_km=1910.0, avg_dep_delay_7d_origin=None,
               avg_delay_7d_route=None, cancellation_rate_7d_airline=None, traffic_index=0.8,
               dep_wind_speed_kmh=25.0, dep_wind_gusts_kmh=45.0, arr_cloud_cover_pct=90.0)
    row.update({c: v for c, v in zip(CATEGORICAL_FEATURES, ["AT", "nuageux", "pluie"])})
    df = pd.DataFrame([row])
    df[NUMERIC_FEATURES] = df[NUMERIC_FEATURES].astype(float)
    return df


def main() -> int:
    mlflow = common.setup_mlflow()
    from mlflow.tracking import MlflowClient

    client = MlflowClient()
    expected_hash = common.dvc_hash(common.FEATURES_PATH.parent / "features_ml.dvc")
    fingerprint = common.data_fingerprint()
    for name, rule in MODELS.items():
        versions = [v for v in client.search_model_versions(f"name='{name}'") if v.current_stage == "Staging"]
        check(f"{name}.staging", len(versions) == 1, f"versions={len(versions)}")
        if not versions:
            continue
        run = client.get_run(versions[0].run_id)
        metrics = run.data.metrics
        shown = {k: v for k, v in sorted(metrics.items())
                 if k.startswith("test_") or k in ("detection_rate", "false_positive_rate")}
        check(f"{name}.metrics", rule(metrics), " ".join(f"{k}={v:.4f}" for k, v in shown.items()))
        check(f"{name}.git_commit", len(run.data.tags.get("git_commit", "")) == 40)
        if name in LINEAGE:
            # Un modèle entraîné par Airflow porte l'ancien hash .dvc tant que `dvc add` n'a pas été relancé :
            # l'empreinte du contenu (dataset_fingerprint) fait alors foi
            tags = run.data.tags
            same_dvc = tags.get("dvc_dataset_hash") == expected_hash
            check(f"{name}.dvc_dataset_hash", same_dvc or tags.get("dataset_fingerprint") == fingerprint,
                  tags.get("dvc_dataset_hash", "") + ("" if same_dvc else " (empreinte du contenu)"))
    clf_version = [v for v in client.search_model_versions("name='smart-aviation-delay-classifier'")
                   if v.current_stage == "Staging"]
    check("classifier.decision_threshold", bool(clf_version) and "decision_threshold" in clf_version[0].tags)
    spark_runs = mlflow.search_runs(experiment_names=[common.EXPERIMENT], filter_string="tags.model_family = 'spark-mllib'")
    check("spark_mllib_baseline", len(spark_runs) >= 1 and spark_runs.iloc[0]["metrics.test_auc"] > 0.6,
          f"auc={spark_runs.iloc[0]['metrics.test_auc']:.4f}" if len(spark_runs) else "absent")
    import mlflow.sklearn

    sk = mlflow.sklearn.load_model("models:/smart-aviation-delay-classifier/Staging")
    proba = float(sk.predict_proba(cmn_example())[0, 1])
    check("classifier.predict_cmn_unknown_airline", 0.0 <= proba <= 1.0, f"proba={proba:.3f}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
