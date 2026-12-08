"""Cause probable d'un retard (carrier, weather, nas, security, late_aircraft), multi-classes.

Entraîné uniquement sur les vols en retard dont BTS donne la cause ; à partir des features connues avant le départ,
il estime la cause la plus probable si le vol est retardé. Référence : toujours prédire la cause majoritaire.
Enregistré dans le registre MLflow : smart-aviation-delay-cause (Staging).
Lancement : python -m src.ml.cause_classifier
"""
import argparse
import sys

import numpy as np

from src.ml import common
from src.processing.schema_validator import validate

REGISTRY_NAME = "smart-aviation-delay-cause"
KNOWN_CAUSES = ["carrier", "weather", "nas", "security", "late_aircraft"]
PARAMS = {"max_iter": 200, "learning_rate": 0.08, "max_leaf_nodes": 31, "class_weight": "balanced"}


def cause_metrics(y_true, pred) -> dict:
    from sklearn.metrics import accuracy_score, f1_score

    y_true = np.asarray(y_true)
    majority = max(set(y_true), key=list(y_true).count)
    return {"accuracy": accuracy_score(y_true, pred), "macro_f1": f1_score(y_true, pred, average="macro"),
            "accuracy_baseline_majority": float(np.mean(y_true == majority))}


def main(argv=None) -> int:
    from mlflow.models import infer_signature
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.metrics import classification_report
    from sklearn.pipeline import Pipeline

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--no-register", action="store_true")
    args = p.parse_args(argv)
    df = common.load_features()
    validate(df, "gold_features")
    df = df[df["delay_cause"].isin(KNOWN_CAUSES)]
    split = common.temporal_split(df)
    mlflow = common.setup_mlflow()
    import mlflow.sklearn  # noqa: F401

    pipeline = Pipeline([("prep", common.preprocessor()),
                         ("model", HistGradientBoostingClassifier(**PARAMS, early_stopping=True, random_state=42))])
    with mlflow.start_run(run_name="delay_cause_gbt") as run:
        mlflow.set_tags({**common.lineage_tags(split), "model_family": "scikit-learn", "task": "delay_cause"})
        mlflow.log_params({**PARAMS, "seed": 42, "classes": ",".join(KNOWN_CAUSES)})
        pipeline.fit(common.X(split.train), split.train["delay_cause"])
        pred = pipeline.predict(common.X(split.test))
        test = cause_metrics(split.test["delay_cause"], pred)
        mlflow.log_metrics({f"test_{k}": v for k, v in test.items()})
        mlflow.log_dict(classification_report(split.test["delay_cause"], pred, output_dict=True, zero_division=0),
                        "classification_report.json")
        sample = common.X(split.test).head(200)
        mlflow.sklearn.log_model(pipeline, "model", signature=infer_signature(sample, pipeline.predict_proba(sample)),
                                 input_example=sample.head(3))
        common.log.info("model_trained", model="delay_cause_gbt", test_macro_f1=round(test["macro_f1"], 4),
                        baseline_accuracy=round(test["accuracy_baseline_majority"], 4))
        run_id = run.info.run_id
    common.save_local(pipeline, "delay_cause", {"registry_name": REGISTRY_NAME, "run_id": run_id,
                                                "classes": KNOWN_CAUSES, "test_metrics": test, **split.info})
    if not args.no_register:
        version = common.register(mlflow, run_id, "model", REGISTRY_NAME, {"test_macro_f1": round(test["macro_f1"], 4)})
        common.log.info("model_registered", name=REGISTRY_NAME, version=version, stage="Staging")
    return 0


if __name__ == "__main__":
    sys.exit(main())
