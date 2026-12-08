"""Classifieur de retard au départ (> 15 min) : Random Forest et Gradient Boosting (scikit-learn), suivis dans MLflow.

- Données : data/processed/features_ml (export Gold, hash DVC dans le run), validées par Pandera
- Découpage TEMPOREL : test = période la plus récente ; le seuil de décision est choisi sur la validation (F1), jamais sur le test
- Un run MLflow par modèle (delay_rf, delay_gbt) + le run Spark MLlib s'il existe (delay_rf_spark, voir spark_delay_rf.py)
- Le meilleur AUC est enregistré dans le registre (smart-aviation-delay-classifier, stage Staging, tag decision_threshold)
- Évaluation de transférabilité sur des vols CMN/CDG/ORY labellisés (data/processed/airlabs_labelled) quand ils existent

Lancement : python -m src.ml.delay_classifier
            python -m src.ml.delay_classifier --candidate   (DAG de réentraînement : rien n'est enregistré dans le
            registre, le meilleur modèle est écrit dans data/processed/candidates/ pour être comparé)
"""
import argparse
import json
import sys

import numpy as np
import pandas as pd

from src.ml import common
from src.processing.schema_validator import validate

REGISTRY_NAME = "smart-aviation-delay-classifier"
EXTERNAL_PATH = common.PROJECT_ROOT / "data" / "processed" / "airlabs_labelled"
SPARK_METRICS = common.PROJECT_ROOT / "data" / "processed" / "metrics" / "spark_delay_rf.json"


def candidates(seed: int = 42) -> dict:
    from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier

    return {
        "delay_rf": (RandomForestClassifier(n_estimators=100, max_depth=10, min_samples_leaf=20,
                                            class_weight="balanced_subsample", n_jobs=-1, random_state=seed),
                     {"n_estimators": 100, "max_depth": 10, "min_samples_leaf": 20, "class_weight": "balanced_subsample"}),
        "delay_gbt": (HistGradientBoostingClassifier(max_iter=300, learning_rate=0.08, max_leaf_nodes=63,
                                                     l2_regularization=1.0, class_weight="balanced",
                                                     early_stopping=True, random_state=seed),
                      {"max_iter": 300, "learning_rate": 0.08, "max_leaf_nodes": 63, "class_weight": "balanced"}),
    }


def best_threshold(y_true, proba) -> float:
    """Seuil qui maximise le F1 (choisi sur la validation)."""
    from sklearn.metrics import precision_recall_curve

    precision, recall, thresholds = precision_recall_curve(y_true, proba)
    f1 = 2 * precision * recall / np.clip(precision + recall, 1e-9, None)
    return float(thresholds[int(np.argmax(f1[:-1]))])


def classification_metrics(y_true, proba, threshold: float) -> dict:
    from sklearn.metrics import (accuracy_score, average_precision_score, f1_score, precision_score, recall_score,
                                 roc_auc_score)

    pred = (proba >= threshold).astype(int)
    return {"auc": roc_auc_score(y_true, proba), "pr_auc": average_precision_score(y_true, proba),
            "f1": f1_score(y_true, pred), "precision": precision_score(y_true, pred, zero_division=0),
            "recall": recall_score(y_true, pred), "accuracy": accuracy_score(y_true, pred),
            "positive_rate": float(np.mean(y_true))}


def feature_importances(pipeline, X_val: pd.DataFrame, y_val, seed: int = 42) -> dict:
    """Importance par permutation sur la validation (comparable entre modèles), regroupée par feature d'origine."""
    from sklearn.inspection import permutation_importance

    sample = X_val.sample(min(len(X_val), 20000), random_state=seed)
    r = permutation_importance(pipeline, sample, y_val.loc[sample.index], scoring="roc_auc", n_repeats=3,
                               random_state=seed, n_jobs=-1)
    return dict(sorted(zip(X_val.columns, r.importances_mean.round(5)), key=lambda kv: -kv[1]))


def train_one(name, estimator, params, split, mlflow, tags) -> dict:
    from mlflow.models import infer_signature
    from sklearn.pipeline import Pipeline

    pipeline = Pipeline([("prep", common.preprocessor()), ("model", estimator)])
    with mlflow.start_run(run_name=name) as run:
        mlflow.set_tags({**tags, "model_family": "scikit-learn", "task": "delay_classification"})
        mlflow.log_params({**params, "seed": 42, "n_features": len(common.X(split.fit).columns)})
        pipeline.fit(common.X(split.fit), split.fit["is_delayed"])
        threshold = best_threshold(split.val["is_delayed"], pipeline.predict_proba(common.X(split.val))[:, 1])
        mlflow.log_param("decision_threshold", round(threshold, 4))
        val = classification_metrics(split.val["is_delayed"], pipeline.predict_proba(common.X(split.val))[:, 1],
                                     threshold)
        test_proba = pipeline.predict_proba(common.X(split.test))[:, 1]
        test = classification_metrics(split.test["is_delayed"], test_proba, threshold)
        mlflow.log_metrics({f"val_{k}": v for k, v in val.items()})
        mlflow.log_metrics({f"test_{k}": v for k, v in test.items()})
        mlflow.log_dict(feature_importances(pipeline, common.X(split.val), split.val["is_delayed"]),
                        "feature_importance.json")
        sample = common.X(split.test).head(200)
        mlflow.sklearn.log_model(pipeline, "model", signature=infer_signature(sample, pipeline.predict_proba(sample)),
                                 input_example=sample.head(3))
        common.log.info("model_trained", model=name, test_auc=round(test["auc"], 4), test_f1=round(test["f1"], 4),
                        threshold=round(threshold, 3))
        return {"name": name, "run_id": run.info.run_id, "pipeline": pipeline, "threshold": threshold, "test": test}


def log_spark_baseline(mlflow, tags) -> None:
    if not SPARK_METRICS.exists():
        common.log.info("spark_baseline_missing", hint="lancer scripts/spark-job.ps1 src/ml/spark_delay_rf.py")
        return
    data = json.loads(SPARK_METRICS.read_text(encoding="utf-8"))
    with mlflow.start_run(run_name="delay_rf_spark"):
        mlflow.set_tags({**tags, "model_family": "spark-mllib", "task": "delay_classification",
                         "spark_model_path": data["model_path"]})
        mlflow.log_params(data["params"])
        mlflow.log_metrics({f"test_{k}": v for k, v in data["metrics"].items()})


def evaluate_external(best, mlflow, tags) -> None:
    """Transférabilité : mêmes features calculées pour des vols CMN/CDG/ORY dont on connaît le vrai retard."""
    files = list(EXTERNAL_PATH.glob("*.parquet")) if EXTERNAL_PATH.exists() else []
    if not files:
        common.log.info("transfer_eval_skipped", reason="pas encore de vols CMN/CDG/ORY labellisés (AirLabs)")
        return
    df = pd.concat(pd.read_parquet(f) for f in files)
    with mlflow.start_run(run_name="transfer_cmn_cdg_ory"):
        mlflow.set_tags({**tags, "evaluated_run": best["run_id"], "airports": "CMN,CDG,ORY"})
        proba = best["pipeline"].predict_proba(common.X(df))[:, 1]
        mlflow.log_metrics({f"transfer_{k}": v
                            for k, v in classification_metrics(df["is_delayed"], proba, best["threshold"]).items()})
        mlflow.log_param("n_flights", len(df))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--no-register", action="store_true")
    p.add_argument("--candidate", action="store_true", help="n'enregistre pas ; écrit data/processed/candidates/")
    args = p.parse_args(argv)
    df = common.load_features()
    validate(df, "gold_features")
    split = common.temporal_split(df)
    common.log.info("split", **split.info)
    mlflow = common.setup_mlflow()
    import mlflow.sklearn  # noqa: F401  (sous-module utilisé par train_one)

    tags = common.lineage_tags(split)
    results = [train_one(name, est, params, split, mlflow, tags) for name, (est, params) in candidates().items()]
    log_spark_baseline(mlflow, tags)
    best = max(results, key=lambda r: r["test"]["auc"])
    evaluate_external(best, mlflow, tags)
    meta = {"registry_name": REGISTRY_NAME, "best_model": best["name"], "run_id": best["run_id"],
            "decision_threshold": best["threshold"], "test_metrics": best["test"], **split.info}
    if args.candidate:
        common.save_local(best["pipeline"], "delay_classifier", meta, common.CANDIDATES_DIR)
    else:
        common.save_local(best["pipeline"], "delay_classifier", meta)
    if not (args.no_register or args.candidate):
        version = common.register(mlflow, best["run_id"], "model", REGISTRY_NAME,
                                  {"decision_threshold": round(best["threshold"], 4), "algorithm": best["name"],
                                   "test_auc": round(best["test"]["auc"], 4)})
        common.log.info("model_registered", name=REGISTRY_NAME, version=version, stage="Staging", best=best["name"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
