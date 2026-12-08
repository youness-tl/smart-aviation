"""Durée d'un retard : « si le vol part en retard (> 15 min), de combien de minutes ? ».

Entraîné sur les seuls vols en retard ; Gradient Boosting avec perte absolue (prédit la durée médiane attendue).
Sur tous les vols, la majorité vaut 0 et prédire 0 bat n'importe quel modèle en erreur absolue : la question utile pour
l'application est donc conditionnelle (probabilité du classifieur × durée de ce modèle).
Comparé à une référence naïve : la médiane des retards de l'entraînement.
Enregistré dans le registre MLflow : smart-aviation-delay-regressor (Staging).
Lancement : python -m src.ml.delay_regressor
"""
import argparse
import sys

import numpy as np

from src.ml import common
from src.processing.schema_validator import validate

REGISTRY_NAME = "smart-aviation-delay-regressor"
PARAMS = {"loss": "absolute_error", "max_iter": 300, "learning_rate": 0.08, "max_leaf_nodes": 63, "l2_regularization": 1.0}


def regression_metrics(y_true, pred, baseline_value: float) -> dict:
    from sklearn.metrics import mean_absolute_error, mean_squared_error

    y_true, pred = np.asarray(y_true, dtype=float), np.asarray(pred, dtype=float)
    base = mean_absolute_error(y_true, np.full_like(y_true, baseline_value))
    mae = mean_absolute_error(y_true, pred)
    return {"mae": mae, "rmse": float(np.sqrt(mean_squared_error(y_true, pred))),
            "mae_baseline_median": base, "mae_gain_vs_baseline": base - mae}


def main(argv=None) -> int:
    from mlflow.models import infer_signature
    from sklearn.ensemble import HistGradientBoostingRegressor
    from sklearn.pipeline import Pipeline

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--no-register", action="store_true")
    args = p.parse_args(argv)
    df = common.load_features()
    validate(df, "gold_features")
    split = common.temporal_split(df[df["delay_minutes"] > 15])
    mlflow = common.setup_mlflow()
    import mlflow.sklearn  # noqa: F401

    pipeline = Pipeline([("prep", common.preprocessor()),
                         ("model", HistGradientBoostingRegressor(**PARAMS, early_stopping=True, random_state=42))])
    with mlflow.start_run(run_name="delay_minutes_gbt") as run:
        mlflow.set_tags({**common.lineage_tags(split), "model_family": "scikit-learn", "task": "delay_regression"})
        mlflow.log_params({**PARAMS, "seed": 42, "population": "vols en retard (> 15 min)"})
        pipeline.fit(common.X(split.train), split.train["delay_minutes"])
        test = regression_metrics(split.test["delay_minutes"], pipeline.predict(common.X(split.test)),
                                  float(split.train["delay_minutes"].median()))
        mlflow.log_metrics({f"test_{k}": v for k, v in test.items()})
        sample = common.X(split.test).head(200)
        mlflow.sklearn.log_model(pipeline, "model", signature=infer_signature(sample, pipeline.predict(sample)),
                                 input_example=sample.head(3))
        common.log.info("model_trained", model="delay_minutes_gbt", test_mae=round(test["mae"], 2),
                        baseline_mae=round(test["mae_baseline_median"], 2))
        run_id = run.info.run_id
    common.save_local(pipeline, "delay_regressor", {"registry_name": REGISTRY_NAME, "run_id": run_id,
                                                    "test_metrics": test, **split.info})
    if not args.no_register:
        version = common.register(mlflow, run_id, "model", REGISTRY_NAME, {"test_mae": round(test["mae"], 2)})
        common.log.info("model_registered", name=REGISTRY_NAME, version=version, stage="Staging")
    return 0


if __name__ == "__main__":
    sys.exit(main())
