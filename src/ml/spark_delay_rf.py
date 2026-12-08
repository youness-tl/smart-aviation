"""Référence Big Data : Random Forest Spark MLlib sur le même découpage temporel que scikit-learn.

Pipeline : StringIndexer(handleInvalid="keep") -> OneHotEncoder -> Imputer -> VectorAssembler -> StandardScaler
           -> RandomForestClassifier(numTrees=100, maxDepth=10, seed=42)
Le modèle Spark est sauvegardé sur MinIO (s3a://gold/models/delay_rf_spark) ; les métriques sont écrites dans
data/processed/metrics/spark_delay_rf.json, puis enregistrées dans MLflow par delay_classifier.py (MLflow est sur l'hôte).

Lancement : scripts/spark-job.ps1 src/ml/spark_delay_rf.py
"""
import json
import sys
from pathlib import Path

from pyspark.ml import Pipeline
from pyspark.ml.classification import RandomForestClassifier
from pyspark.ml.evaluation import BinaryClassificationEvaluator, MulticlassClassificationEvaluator
from pyspark.ml.feature import Imputer, OneHotEncoder, StandardScaler, StringIndexer, VectorAssembler
from pyspark.sql import functions as F

from src.ml.split import split_date
from src.processing.feature_contract import CATEGORICAL_FEATURES, NUMERIC_FEATURES
from src.processing.spark_common import DATA_DIR, GOLD, spark_session

PARAMS = {"numTrees": 100, "maxDepth": 10, "seed": 42}
OUTPUT = Path(DATA_DIR) / "processed" / "metrics" / "spark_delay_rf.json"
MODEL_PATH = f"{GOLD}/models/delay_rf_spark"


def build_pipeline() -> Pipeline:
    idx = [StringIndexer(inputCol=c, outputCol=f"{c}_idx", handleInvalid="keep") for c in CATEGORICAL_FEATURES]
    ohe = OneHotEncoder(inputCols=[f"{c}_idx" for c in CATEGORICAL_FEATURES],
                        outputCols=[f"{c}_ohe" for c in CATEGORICAL_FEATURES], handleInvalid="keep")
    imp = Imputer(inputCols=NUMERIC_FEATURES, outputCols=[f"{c}_imp" for c in NUMERIC_FEATURES], strategy="median")
    vec = VectorAssembler(inputCols=[f"{c}_imp" for c in NUMERIC_FEATURES] + [f"{c}_ohe" for c in CATEGORICAL_FEATURES],
                          outputCol="raw_features")
    scaler = StandardScaler(inputCol="raw_features", outputCol="features")
    rf = RandomForestClassifier(labelCol="label", featuresCol="features", **PARAMS)
    return Pipeline(stages=[*idx, ohe, imp, vec, scaler, rf])


def main() -> int:
    spark = spark_session("spark_delay_rf")
    df = spark.read.format("delta").load(f"{GOLD}/features_ml").withColumn("label", F.col("is_delayed").cast("double"))
    for c in NUMERIC_FEATURES:
        df = df.withColumn(c, F.col(c).cast("double"))
    bounds = df.agg(F.min("flight_date"), F.max("flight_date")).first()
    first_test = split_date(bounds[0], bounds[1])
    train, test = df.filter(F.col("flight_date") < F.lit(first_test)), df.filter(F.col("flight_date") >= F.lit(first_test))
    model = build_pipeline().fit(train)
    pred = model.transform(test).cache()
    f1 = MulticlassClassificationEvaluator(labelCol="label", metricName="f1")
    metrics = {
        "auc": BinaryClassificationEvaluator(labelCol="label", metricName="areaUnderROC").evaluate(pred),
        "pr_auc": BinaryClassificationEvaluator(labelCol="label", metricName="areaUnderPR").evaluate(pred),
        "weighted_f1": f1.evaluate(pred),
        "precision_delayed": f1.setMetricName("precisionByLabel").setMetricLabel(1.0).evaluate(pred),
        "recall_delayed": f1.setMetricName("recallByLabel").setMetricLabel(1.0).evaluate(pred),
    }
    model.write().overwrite().save(MODEL_PATH)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps({"params": PARAMS, "metrics": metrics, "model_path": MODEL_PATH,
                                  "test_start": str(first_test), "n_train": train.count(), "n_test": pred.count()},
                                 indent=2), encoding="utf-8")
    print("SPARK_RF " + " ".join(f"{k}={v:.4f}" for k, v in metrics.items()))
    spark.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
