# ============================================================
#  Lance un job Spark du projet dans le conteneur sa-jupyter
#  Exemples :
#    powershell -ExecutionPolicy Bypass -File scripts\spark-job.ps1 src/ingestion/historical/bronze_batch.py all
#    powershell -ExecutionPolicy Bypass -File scripts\spark-job.ps1 src/processing/silver_layer.py batch
#    powershell -ExecutionPolicy Bypass -File scripts\spark-job.ps1 src/processing/gold_layer.py
# ============================================================
param(
    [Parameter(Mandatory = $true, Position = 0)][string]$Job,
    [Parameter(ValueFromRemainingArguments = $true)][string[]]$JobArgs
)
$packages = "io.delta:delta-spark_2.12:3.1.0,org.apache.hadoop:hadoop-aws:3.3.4,org.apache.spark:spark-sql-kafka-0-10_2.12:3.5.0"

# Le volume spark-ivy est créé au nom de root : on le rend à jovyan (sans effet s'il l'est déjà)
docker exec -u root sa-jupyter chown jovyan:users /home/jovyan/.ivy2 | Out-Null

$script = "/home/jovyan/" + ($Job -replace "\\", "/")
docker exec -e PYTHONPATH=/home/jovyan sa-jupyter spark-submit --driver-memory 3g --packages $packages $script @JobArgs
$code = $LASTEXITCODE
# Les dossiers créés par Spark (jovyan, 755) doivent rester modifiables par les tâches Airflow (autre utilisateur)
docker exec -u root sa-jupyter bash -c "find /home/jovyan/data -type d ! -perm -o+w -exec chmod a+rwx {} +" | Out-Null
exit $code
