"""Session Spark locale pour les tests de transformation (sans Delta ni MinIO).

Ces tests tournent dans le conteneur sa-jupyter (PySpark local est instable sous Windows) :
  powershell -ExecutionPolicy Bypass -File scripts/spark-tests.ps1
"""
import os
import tempfile

import pytest

# Résultats Great Expectations des tests dans un dossier temporaire (pas dans data/quality)
os.environ.setdefault("SA_DATA_DIR", tempfile.mkdtemp(prefix="sa-tests-"))

if os.name == "nt":
    pytest.skip("tests Spark : à lancer dans le conteneur sa-jupyter", allow_module_level=True)


@pytest.fixture(scope="session")
def spark():
    from pyspark.sql import SparkSession

    session = (SparkSession.builder.master("local[2]").appName("tests")
               .config("spark.sql.session.timeZone", "UTC")
               .config("spark.sql.shuffle.partitions", "2")
               .config("spark.ui.enabled", "false")
               .getOrCreate())
    session.sparkContext.setLogLevel("ERROR")
    yield session
    session.stop()
