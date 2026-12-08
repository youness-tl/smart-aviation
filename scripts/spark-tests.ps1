# ============================================================
#  Lance les tests Spark (tests/spark) dans le conteneur sa-jupyter
#  Usage : powershell -ExecutionPolicy Bypass -File scripts\spark-tests.ps1
# ============================================================
$pyPath = "/home/jovyan:/usr/local/spark/python:/usr/local/spark/python/lib/py4j-0.10.9.7-src.zip"
docker exec sa-jupyter python -c "import pytest" 2>$null
if ($LASTEXITCODE -ne 0) { docker exec sa-jupyter pip install -q pytest==8.2.0 | Out-Null }
docker exec -w /home/jovyan -e PYTHONPATH=$pyPath sa-jupyter python -m pytest tests/spark -q -p no:cacheprovider
exit $LASTEXITCODE
