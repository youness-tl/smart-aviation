# ============================================================
#  Smart Aviation — Tests de la Phase 5 (orchestration Airflow)
#  Prérequis : stack démarrée avec l'image Airflow du projet (docker compose up -d --build),
#              DAGs exécutés au moins une fois (voir le prompt Phase 5).
#  Usage : powershell -ExecutionPolicy Bypass -File scripts\test-phase5.ps1
# ============================================================

$ErrorActionPreference = "Continue"
$script:pass = 0
$script:fail = 0
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$py = Join-Path $env:USERPROFILE ".venvs\smart-aviation\Scripts\python.exe"
$sched = "sa-airflow-scheduler"

function Test-Step([string]$name, [scriptblock]$check) {
    try { $ok = & $check } catch { $ok = $false }
    if ($ok) { Write-Host "  [OK]   $name" -ForegroundColor Green; $script:pass++ }
    else     { Write-Host "  [FAIL] $name" -ForegroundColor Red;   $script:fail++ }
}

Write-Host "`n1. Fichiers de la Phase 5" -ForegroundColor Cyan
foreach ($f in @("docker\airflow\Dockerfile","docker\airflow\requirements-tasks.txt","dags\sa_helpers.py",
                 "dags\.airflowignore","dags\dag_daily_pipeline.py","dags\dag_drift_monitoring.py",
                 "dags\dag_retrain_trigger.py","src\orchestration\tasks.py","src\orchestration\check_phase5.py",
                 "tests\dags\test_dags.py","tests\unit\test_orchestration.py")) {
    Test-Step $f { Test-Path (Join-Path $root $f) }
}

Write-Host "`n2. Tests unitaires et qualite (hote)" -ForegroundColor Cyan
Test-Step "pytest tests/unit" { & $py -m pytest tests/unit -q -p no:cacheprovider 2>&1 | Out-Null; $LASTEXITCODE -eq 0 }
Test-Step "flake8 src tests dags" { & $py -m flake8 --max-line-length 130 src tests dags 2>&1 | Out-Null; $LASTEXITCODE -eq 0 }
Test-Step "bandit src/orchestration" { & $py -m bandit -q -r src/orchestration -ll 2>&1 | Out-Null; $LASTEXITCODE -eq 0 }

Write-Host "`n3. Image Airflow du projet" -ForegroundColor Cyan
Test-Step "Scheduler sur l'image smart-aviation/airflow" {
    (docker inspect -f "{{.Config.Image}}" $sched) -eq "smart-aviation/airflow:2.9.3" }
Test-Step "Java 17 + spark-submit 3.5.0" { (docker exec $sched spark-submit --version 2>&1 | Out-String) -match "version 3\.5\.0" }
Test-Step "venv des taches (pyspark, delta, mlflow, evidently, plotly 5)" {
    (docker exec $sched /opt/sa-venv/bin/python -c "import pyspark, delta, mlflow, evidently, plotly, psycopg2; print(plotly.__version__)" 2>&1 | Out-String) -match "^5\." }
Test-Step "Jars Delta/S3A/Kafka pre-telecharges" { [int](docker exec $sched bash -c "ls /opt/ivy/jars | wc -l") -ge 10 }
Test-Step "Webserver Airflow (http://localhost:8082/health)" {
    (Invoke-RestMethod http://localhost:8082/health -TimeoutSec 10).scheduler.status -eq "healthy" }

Write-Host "`n4. DAGs" -ForegroundColor Cyan
Test-Step "Aucune erreur d'import" { (docker exec $sched airflow dags list-import-errors 2>&1 | Out-String) -match "No data found" }
$dags = docker exec $sched airflow dags list -o plain 2>$null | Out-String
foreach ($d in @("dag_daily_pipeline","dag_drift_monitoring","dag_retrain_trigger")) { Test-Step "DAG $d charge" { $dags -match $d } }
Test-Step "pytest tests/dags (dans le conteneur)" {
    docker exec -w /opt/smart-aviation $sched python -m pytest tests/dags -q -p no:cacheprovider 2>&1 | Out-Null; $LASTEXITCODE -eq 0 }

Write-Host "`n5. Executions reelles" -ForegroundColor Cyan
foreach ($d in @("dag_daily_pipeline","dag_drift_monitoring","dag_retrain_trigger")) {
    Test-Step "$d : derniere execution en succes" {
        $runs = docker exec $sched airflow dags list-runs -d $d -o json 2>$null | ConvertFrom-Json
        ($runs | Select-Object -First 1).state -eq "success" }
}
$lines = & $py -m src.orchestration.check_phase5 2>$null | Where-Object { $_ -like "CHECK *" }
foreach ($l in $lines) {
    $parts = $l -split " ", 4
    $detail = if ($parts.Count -gt 3) { " ($($parts[3]))" } else { "" }
    Test-Step "$($parts[1])$detail" { $parts[2] -eq "OK" }
}
Test-Step "Controle des effets execute" { $lines.Count -ge 12 }

Write-Host "`n========================================"
Write-Host "  Resultat : $($script:pass) OK, $($script:fail) FAIL"
Write-Host "========================================`n"
if ($script:fail -gt 0) { exit 1 }
