# ============================================================
#  Smart Aviation — Tests de la Phase 1 (infrastructure)
#  Usage : powershell -ExecutionPolicy Bypass -File scripts\test-phase1.ps1
# ============================================================

$ErrorActionPreference = "Continue"
$script:pass = 0
$script:fail = 0

# Identifiants lus dans .env (jamais écrits dans un fichier commité)
$envFile = Join-Path (Split-Path -Parent $PSScriptRoot) ".env"
$cfg = @{}
Get-Content $envFile | Where-Object { $_ -match "^\s*([A-Z0-9_]+)=(.*)$" } | ForEach-Object { $cfg[$Matches[1]] = $Matches[2].Trim() }
$mUser = $cfg["MINIO_ROOT_USER"]; $mPass = $cfg["MINIO_ROOT_PASSWORD"]; $rPass = $cfg["REDIS_PASSWORD"]

function Test-Step([string]$name, [scriptblock]$check) {
    try {
        $ok = & $check
    } catch {
        $ok = $false
    }
    if ($ok) {
        Write-Host "  [OK]   $name" -ForegroundColor Green
        $script:pass++
    } else {
        Write-Host "  [FAIL] $name" -ForegroundColor Red
        $script:fail++
    }
}

function Test-Http([string]$url) {
    try {
        $r = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 10
        return $r.StatusCode -lt 400
    } catch {
        return $false
    }
}

Write-Host "`n1. Conteneurs en cours d'execution" -ForegroundColor Cyan
$running = docker ps --format "{{.Names}}"
$expected = @("sa-postgres","sa-redis","sa-minio","sa-minio-console","sa-zookeeper","sa-kafka","sa-schema-registry",
              "sa-kafka-ui","sa-kafka-connect","sa-spark-master","sa-spark-worker-1","sa-spark-worker-2","sa-jupyter",
              "sa-mlflow","sa-airflow-webserver","sa-airflow-scheduler","sa-grafana","sa-superset")
foreach ($c in $expected) {
    Test-Step $c { $running -contains $c }
}

Write-Host "`n2. Conteneurs d'initialisation termines (exit 0)" -ForegroundColor Cyan
foreach ($c in @("sa-kafka-init","sa-airflow-init")) {
    Test-Step $c { (docker inspect -f "{{.State.ExitCode}}" $c) -eq "0" }
}

Write-Host "`n3. PostgreSQL" -ForegroundColor Cyan
Test-Step "Bases airflow_db, mlflow_db, superset_db" {
    $dbs = docker exec sa-postgres psql -U aviation_user -d smart_aviation -tAc "SELECT datname FROM pg_database"
    ($dbs -contains "airflow_db") -and ($dbs -contains "mlflow_db") -and ($dbs -contains "superset_db")
}
Test-Step "Extension pgvector installee" {
    (docker exec sa-postgres psql -U aviation_user -d smart_aviation -tAc "SELECT extname FROM pg_extension WHERE extname='vector'") -eq "vector"
}
Test-Step "wal_level = logical (pour Debezium)" {
    (docker exec sa-postgres psql -U aviation_user -d smart_aviation -tAc "SHOW wal_level") -eq "logical"
}
Test-Step "3 vols de test inseres" {
    # La Phase 6 ajoute le programme simule (vols CMN) : on verifie les 3 vols de depart
    [int](docker exec sa-postgres psql -U aviation_user -d smart_aviation -tAc "SELECT count(*) FROM vols WHERE numero_vol IN ('AT204','AT501','AF123')") -eq 3
}

Write-Host "`n4. Kafka" -ForegroundColor Cyan
$topics = docker exec sa-kafka kafka-topics --bootstrap-server localhost:9092 --list
foreach ($t in @("flights-raw","bookings-cdc","weather","sensors","alerts")) {
    Test-Step "Topic $t" { $topics -contains $t }
}
Test-Step "Produire puis consommer un message" {
    $msg = "test-$(Get-Random)"
    $msg | docker exec -i sa-kafka kafka-console-producer --bootstrap-server localhost:9092 --topic alerts | Out-Null
    $out = docker exec sa-kafka kafka-console-consumer --bootstrap-server localhost:9092 --topic alerts --from-beginning --timeout-ms 10000 2>$null
    $out -contains $msg
}

Write-Host "`n5. MinIO" -ForegroundColor Cyan
$buckets = docker exec sa-minio /bin/sh -c "mc alias set l http://localhost:9000 $mUser $mPass >/dev/null && mc ls l"
foreach ($b in @("bronze","silver","gold","mlflow-artifacts","dvc-store")) {
    Test-Step "Bucket $b" { ($buckets | Out-String) -match "$b/" }
}

Write-Host "`n6. Redis" -ForegroundColor Cyan
Test-Step "PING -> PONG" { (docker exec sa-redis redis-cli -a $rPass --no-auth-warning ping) -eq "PONG" }

Write-Host "`n7. Spark" -ForegroundColor Cyan
Test-Step "2 workers enregistres aupres du master" {
    $json = Invoke-RestMethod -Uri "http://localhost:8090/json/" -TimeoutSec 10
    ($json.workers | Where-Object { $_.state -eq "ALIVE" }).Count -eq 2
}

Write-Host "`n8. Interfaces web" -ForegroundColor Cyan
$urls = [ordered]@{
    "Kafka UI        :8080" = "http://localhost:8080"
    "Schema Registry :8081" = "http://localhost:8081/subjects"
    "Spark Master    :8090" = "http://localhost:8090"
    "Jupyter         :8888" = "http://localhost:8888/api"
    "MLflow          :5000" = "http://localhost:5000/health"
    "Airflow         :8082" = "http://localhost:8082/health"
    "Grafana         :3000" = "http://localhost:3000/api/health"
    "Superset        :8088" = "http://localhost:8088/health"
    "MinIO Console   :9001" = "http://localhost:9001"
}
foreach ($k in $urls.Keys) {
    Test-Step $k { Test-Http $urls[$k] }
}

Write-Host "`n9. DVC -> MinIO (remote reel de la Phase 0)" -ForegroundColor Cyan
$root = Split-Path -Parent $PSScriptRoot
$tmp = Join-Path ([System.IO.Path]::GetTempPath()) ("sa-phase1-dvc-" + [guid]::NewGuid().ToString("N").Substring(0, 8))
try {
    git clone -q $root $tmp 2>$null
    Push-Location $tmp
    dvc remote modify --local minio access_key_id $mUser 2>$null
    dvc remote modify --local minio secret_access_key $mPass 2>$null
    New-Item -ItemType Directory -Force "data/reference" | Out-Null
    $csv = "data/reference/airports.csv"
    "iata_code,ident,latitude_deg,longitude_deg`nCMN,GMMN,33.3675,-7.5899" | Set-Content $csv -Encoding utf8
    $hash = (Get-FileHash $csv).Hash
    dvc add -q $csv 2>$null
    $pushOut = dvc push 2>&1 | Out-String
    Test-Step "dvc push vers s3://dvc-store (MinIO)" { $LASTEXITCODE -eq 0 }
    if ($LASTEXITCODE -ne 0) { Write-Host "         $($pushOut.Trim() -split "`n" | Select-Object -Last 1)" -ForegroundColor DarkGray }
    Test-Step "objet present dans le bucket dvc-store" {
        $ls = docker exec sa-minio /bin/sh -c "mc alias set l http://localhost:9000 $mUser $mPass >/dev/null && mc ls -r l/dvc-store"
        ($ls | Out-String).Trim().Length -gt 0
    }
    Remove-Item $csv -Force
    Remove-Item ".dvc/cache" -Recurse -Force -ErrorAction SilentlyContinue
    dvc pull -q 2>$null
    Test-Step "dvc pull depuis MinIO restaure le fichier identique" { (Test-Path $csv) -and (Get-FileHash $csv).Hash -eq $hash }
}
finally {
    Pop-Location
    Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
}

Write-Host "`n10. MLflow -> PostgreSQL + MinIO" -ForegroundColor Cyan
$venvPy = "$env:USERPROFILE\.venvs\smart-aviation\Scripts\python.exe"
if (Test-Path $venvPy) {
    $env:MLFLOW_S3_ENDPOINT_URL = "http://localhost:9000"
    $env:AWS_ACCESS_KEY_ID = $mUser
    $env:AWS_SECRET_ACCESS_KEY = $mPass
    $mlOut = & $venvPy -c @"
import mlflow, tempfile, os
mlflow.set_tracking_uri('http://localhost:5000')
mlflow.set_experiment('test-phase1')
with mlflow.start_run() as run:
    mlflow.log_param('source', 'test-phase1')
    mlflow.log_metric('auc', 0.5)
    p = os.path.join(tempfile.mkdtemp(), 'note.txt')
    open(p, 'w').write('ok')
    mlflow.log_artifact(p)
r = mlflow.get_run(run.info.run_id)
arts = [a.path for a in mlflow.MlflowClient().list_artifacts(run.info.run_id)]
print('RUN_OK' if r.data.metrics.get('auc') == 0.5 else 'RUN_KO')
print('ART_OK' if 'note.txt' in arts else 'ART_KO')
"@ 2>&1 | Out-String
    Test-Step "run MLflow enregistre (parametre + metrique)" { $mlOut -match "RUN_OK" }
    Test-Step "artefact MLflow stocke dans MinIO (s3://mlflow-artifacts)" { $mlOut -match "ART_OK" }
    if ($mlOut -notmatch "ART_OK") { Write-Host "         $(($mlOut.Trim() -split "`n" | Select-Object -Last 1))" -ForegroundColor DarkGray }
} else {
    Write-Host "  [SKIP] environnement Python du projet absent ($venvPy)" -ForegroundColor Yellow
}

Write-Host "`n========================================"
Write-Host "  Resultat : $script:pass OK / $script:fail FAIL" -ForegroundColor $(if ($script:fail -eq 0) { "Green" } else { "Yellow" })
Write-Host "========================================`n"
if ($script:fail -gt 0) { exit 1 }
