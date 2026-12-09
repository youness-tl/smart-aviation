# ============================================================
#  Smart Aviation — Tests de la Phase 8 (CI/CD GitHub Actions)
#  Rejoue en local ce que la CI exécute (sans GitHub) : workflows valides, lint, tests unitaires + schémas,
#  tests d'intégration sur une base PostgreSQL jetable, tests des DAG dans l'image Airflow, docker-compose avec
#  .env.example, image de l'API, déclenchement du réentraînement par l'API REST d'Airflow.
#  Usage : powershell -ExecutionPolicy Bypass -File scripts\test-phase8.ps1
# ============================================================

$ErrorActionPreference = "Continue"
$script:pass = 0
$script:fail = 0
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$py = Join-Path $env:USERPROFILE ".venvs\smart-aviation\Scripts\python.exe"

function Test-Step([string]$name, [scriptblock]$check) {
    try { $ok = & $check } catch { $ok = $false }
    if ($ok) { Write-Host "  [OK]   $name" -ForegroundColor Green; $script:pass++ }
    else     { Write-Host "  [FAIL] $name" -ForegroundColor Red;   $script:fail++ }
}

Write-Host "`n1. Fichiers de la Phase 8" -ForegroundColor Cyan
foreach ($f in @(".github\workflows\ci.yml",".github\workflows\cd.yml",".github\workflows\retrain.yml",".env.example",
                 "tests\test_schemas.py","tests\integration\test_postgres.py","tests\unit\test_cicd.py","tests\conftest.py",
                 "tests\fixtures\airports_sample.csv","scripts\trigger_retrain.py")) {
    Test-Step $f { Test-Path (Join-Path $root $f) }
}
Test-Step ".env.example versionnable, .env ignoré" {
    (git check-ignore .env.example 2>$null) -eq $null -and (git check-ignore .env 2>$null) -ne $null }

Write-Host "`n2. Job lint" -ForegroundColor Cyan
Test-Step "flake8 src tests dags scripts (130 car.)" {
    & $py -m flake8 src tests dags scripts --max-line-length=130 2>$null | Out-Null; $LASTEXITCODE -eq 0 }
Test-Step "bandit -r src -ll" { & $py -m bandit -r src -ll -q 2>$null | Out-Null; $LASTEXITCODE -eq 0 }
Test-Step "Workflows et configurations YAML valides" {
    & $py -c "import pathlib,yaml;[yaml.safe_load(f.read_text(encoding='utf-8')) for f in [*pathlib.Path('.github/workflows').glob('*.yml'),*pathlib.Path('src/monitoring').rglob('*.yml')]]" 2>$null
    $LASTEXITCODE -eq 0 }
Test-Step "Aucun fichier secret suivi par git" { -not (git ls-files | Select-String -Pattern '(^|/)\.env$|config\.local$|\.pem$') }

Write-Host "`n3. Job test" -ForegroundColor Cyan
Test-Step "Schémas de données (tests/test_schemas.py)" {
    & $py -m pytest tests/test_schemas.py -q -p no:cacheprovider 2>$null | Out-Null; $LASTEXITCODE -eq 0 }
Test-Step "Tests unitaires (dont structure des workflows)" {
    & $py -m pytest tests/unit -q -p no:cacheprovider 2>$null | Out-Null; $LASTEXITCODE -eq 0 }

# Base jetable sur un port libre : les tests d'intégration écrivent, jamais dans la base du projet
$pw = [guid]::NewGuid().ToString("N")
docker rm -f sa-ci-pg 2>$null | Out-Null
docker run -d --rm --name sa-ci-pg -e POSTGRES_USER=ci_user -e "POSTGRES_PASSWORD=$pw" -e POSTGRES_DB=smart_aviation `
    -p 55432:5432 pgvector/pgvector:pg16 2>$null | Out-Null
$ready = $false
for ($i = 0; $i -lt 60 -and -not $ready; $i++) {
    Start-Sleep -Seconds 1
    docker exec sa-ci-pg pg_isready -U ci_user -d smart_aviation 2>$null | Out-Null
    $ready = $LASTEXITCODE -eq 0
}
Start-Sleep -Seconds 2
Test-Step "init-postgres.sql s'applique sur une base vierge" {
    Get-Content scripts\init-postgres.sql -Raw | docker exec -i sa-ci-pg psql -v ON_ERROR_STOP=1 -q -U ci_user -d smart_aviation 2>$null | Out-Null
    $LASTEXITCODE -eq 0 }
$env:SA_INTEGRATION = "1"; $env:SA_PG_HOST = "localhost"; $env:SA_PG_PORT = "55432"
$saved = @{ db = $env:POSTGRES_DB; user = $env:POSTGRES_USER; pw = $env:POSTGRES_PASSWORD }
$env:POSTGRES_DB = "smart_aviation"; $env:POSTGRES_USER = "ci_user"; $env:POSTGRES_PASSWORD = $pw
Test-Step "Tests d'intégration PostgreSQL (pgvector, prédictions, surveillance, notifications)" {
    & $py -m pytest tests/integration -q -p no:cacheprovider 2>$null | Out-Null; $LASTEXITCODE -eq 0 }
Remove-Item Env:SA_INTEGRATION, Env:SA_PG_HOST, Env:SA_PG_PORT
$env:POSTGRES_DB = $saved.db; $env:POSTGRES_USER = $saved.user; $env:POSTGRES_PASSWORD = $saved.pw
docker rm -f sa-ci-pg 2>$null | Out-Null

Write-Host "`n4. Job dags (image Airflow du projet)" -ForegroundColor Cyan
$env:AIRFLOW_CONN_SPARK_LOCAL = '{"conn_type": "spark", "host": "local[*]"}'
$env:AIRFLOW_CONN_POSTGRES_DEFAULT = '{"conn_type": "postgres", "host": "postgres", "port": 5432, "schema": "smart_aviation"}'
Test-Step "tests/dags sans base Airflow du projet" {
    docker run --rm -v "${root}:/opt/smart-aviation" -w /opt/smart-aviation -e AIRFLOW__CORE__DAGS_FOLDER=/opt/smart-aviation/dags `
        -e AIRFLOW__CORE__LOAD_EXAMPLES=False -e SA_PROJECT_DIR=/opt/smart-aviation -e AIRFLOW_CONN_SPARK_LOCAL `
        -e AIRFLOW_CONN_POSTGRES_DEFAULT smart-aviation/airflow:2.9.3 `
        bash -c "airflow db migrate > /dev/null && python -m pytest tests/dags -q -p no:cacheprovider" 2>$null | Out-Null
    $LASTEXITCODE -eq 0 }
Remove-Item Env:AIRFLOW_CONN_SPARK_LOCAL, Env:AIRFLOW_CONN_POSTGRES_DEFAULT

Write-Host "`n5. Job docker" -ForegroundColor Cyan
$tmp = Join-Path $env:TEMP "sa-phase8-compose"
Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force (Join-Path $tmp "docker\airflow") | Out-Null
Copy-Item docker-compose.yml $tmp; Copy-Item .env.example (Join-Path $tmp ".env")
Test-Step "docker compose config avec .env.example" {
    Push-Location $tmp; docker compose config -q 2>$null | Out-Null; $ok = $LASTEXITCODE -eq 0; Pop-Location; $ok }
Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
Test-Step "Image de l'API : l'application s'importe" {
    (docker run --rm --entrypoint python smart-aviation/api:1.0 -c "import src.api.main, src.monitoring.prometheus_exporter; print('ok')" 2>$null) -eq "ok" }

Write-Host "`n6. Réentraînement (retrain.yml -> API REST d'Airflow)" -ForegroundColor Cyan
Test-Step "API REST d'Airflow accessible en authentification basique" {
    & $py -c "import os,requests;from src.ingestion.common import load_env;load_env();r=requests.get('http://localhost:8082/api/v1/dags/dag_retrain_trigger',auth=(os.environ['AIRFLOW_ADMIN_USER'],os.environ['AIRFLOW_ADMIN_PASSWORD']),timeout=30);raise SystemExit(0 if r.ok else 1)" 2>$null
    $LASTEXITCODE -eq 0 }
$env:PYTHONIOENCODING = "utf-8"
$out = & $py scripts/trigger_retrain.py --poll-s 5 --timeout-min 15 2>&1 | Out-String
$code = $LASTEXITCODE
Test-Step "trigger_retrain.py : DAG déclenché et terminé en succès" { $code -eq 0 -and $out -match "\*\*success\*\*" }

Write-Host "`n========================================"
Write-Host "  Resultat : $($script:pass) OK, $($script:fail) FAIL"
Write-Host "========================================`n"
if ($script:fail -gt 0) { exit 1 }
