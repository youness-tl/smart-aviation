"""Gold (s3a://gold/features_ml) -> data/processed/features_ml/ (Parquet local, versionné avec DVC).

L'entraînement scikit-learn / TensorFlow tourne sur l'hôte (le modèle servi par FastAPI ne doit pas dépendre de Spark) :
on exporte donc un instantané du jeu Gold, dont le hash DVC est enregistré dans chaque run MLflow.

Lancement : scripts/spark-job.ps1 src/ml/export_features.py
"""
import sys

from src.processing.spark_common import DATA_DIR, GOLD, share_local, spark_session

OUTPUT = f"{DATA_DIR}/processed/features_ml"


def main() -> int:
    spark = spark_session("export_features", spark__sql__parquet__outputTimestampType="TIMESTAMP_MICROS")
    df = spark.read.format("delta").load(f"{GOLD}/features_ml").drop("year", "month")
    df.orderBy("flight_date", "sched_dep_utc", "flight_number").coalesce(4) \
        .write.mode("overwrite").parquet(OUTPUT)
    share_local(OUTPUT)
    print(f"EXPORT features_ml rows={spark.read.parquet(OUTPUT).count()} path={OUTPUT}")
    spark.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
