# ============================================================
#  Smart Aviation — Tests de la Phase 7 (surveillance et qualité ML)
#  Prérequis : docker compose up -d api monitoring-exporter prometheus alertmanager grafana ;
#              au moins un passage de dag_drift_monitoring (ou : python -m src.orchestration.tasks drift-report).
#  Usage : powershell -ExecutionPolicy Bypass -File scripts\test-phase7.ps1
# ============================================================

$ErrorActionPreference = "Continue"
$script:pass = 0
$script:fail = 0
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$py = Join-Path $env:USERPROFILE ".venvs\smart-aviation\Scripts\python.exe"
$prom = "http://localhost:9090"

function Test-Step([string]$name, [scriptblock]$check) {
    try { $ok = & $check } catch { $ok = $false }
    if ($ok) { Write-Host "  [OK]   $name" -ForegroundColor Green; $script:pass++ }
    else     { Write-Host "  [FAIL] $name" -ForegroundColor Red;   $script:fail++ }
}
function Invoke-Sql([string]$sql) {
    $sql | docker exec -i sa-postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tA' 2>$null
}
function Get-PromValue([string]$query) {
    $r = Invoke-RestMethod "$prom/api/v1/query?query=$([uri]::EscapeDataString($query))" -TimeoutSec 30
    $r.data.result
}
function Get-Grafana([string]$path) {
    # identifiants lus dans le conteneur Grafana : ils ne passent pas par ce script
    docker exec sa-grafana sh -c "wget -qO- `"http://`$GF_SECURITY_ADMIN_USER:`$GF_SECURITY_ADMIN_PASSWORD@localhost:3000$path`"" 2>$null |
        Out-String | ConvertFrom-Json
}

Write-Host "`n1. Fichiers de la Phase 7" -ForegroundColor Cyan
foreach ($f in @("src\monitoring\drift_report.py","src\monitoring\prometheus_exporter.py","src\monitoring\prometheus.yml",
                 "src\monitoring\alertmanager_rules.yml","src\monitoring\alertmanager.yml",
                 "src\monitoring\grafana_dashboards\smart_aviation_ml.json",
                 "src\monitoring\grafana_provisioning\datasources\datasources.yml",
                 "src\monitoring\grafana_provisioning\dashboards\dashboards.yml","tests\unit\test_monitoring.py")) {
    Test-Step $f { Test-Path (Join-Path $root $f) }
}

Write-Host "`n2. Qualité du code" -ForegroundColor Cyan
Test-Step "pytest tests/unit/test_monitoring.py" { & $py -m pytest tests/unit/test_monitoring.py -q 2>$null | Out-Null; $LASTEXITCODE -eq 0 }
Test-Step "flake8 src/monitoring" { & $py -m flake8 --max-line-length 130 src/monitoring src/orchestration 2>$null | Out-Null; $LASTEXITCODE -eq 0 }
Test-Step "bandit src/monitoring" { & $py -m bandit -q -r src/monitoring 2>$null | Out-Null; $LASTEXITCODE -eq 0 }
Test-Step "Aucun secret dans les configurations" {
    -not (Select-String -Path src\monitoring\*.yml, src\monitoring\grafana_provisioning\datasources\*.yml `
          -Pattern "password:\s*[^$\s{]" -Quiet) }

Write-Host "`n3. Conteneurs" -ForegroundColor Cyan
foreach ($c in @("sa-monitoring-exporter","sa-prometheus","sa-alertmanager","sa-grafana","sa-api")) {
    Test-Step "$c en marche" { (docker inspect -f "{{.State.Running}}" $c 2>$null) -eq "true" }
}
Test-Step "sa-monitoring-exporter healthy" { (docker inspect -f "{{.State.Health.Status}}" sa-monitoring-exporter 2>$null) -eq "healthy" }

Write-Host "`n4. Rapport Evidently et métriques (PostgreSQL)" -ForegroundColor Cyan
$last = Invoke-Sql "SELECT max(run_date) FROM model_monitoring WHERE metric = 'share_drifted_columns'"
Test-Step "Rapport de dérive présent (dernier : $last)" { [string]$last -match "^\d{4}-\d{2}-\d{2}" }
$metrics = Invoke-Sql "SELECT string_agg(DISTINCT metric, ',') FROM model_monitoring WHERE run_date = '$last' AND metric NOT LIKE 'feature_drift:%'"
foreach ($m in @("auc","share_drifted_columns","n_drifted_columns","max_null_rate","target_drift","alert_level")) {
    Test-Step "Métrique $m" { ([string]$metrics).Split(",") -contains $m }
}
Test-Step "Score de dérive par feature (>= 20 colonnes)" {
    [int](Invoke-Sql "SELECT count(*) FROM model_monitoring WHERE run_date = '$last' AND metric LIKE 'feature_drift:%'") -ge 20 }
Test-Step "AUC jour par jour (>= 5 jours)" { [int](Invoke-Sql "SELECT count(*) FROM model_monitoring WHERE metric = 'auc_daily'") -ge 5 }
Test-Step "Rapport HTML dans MinIO (s3://gold/reports/drift/)" {
    (docker exec sa-minio sh -c "ls /bitnami/minio/data/gold/reports/drift/$last/" 2>$null | Out-String) -match "delay_classifier.html" }

Write-Host "`n5. Exportateur (:8001)" -ForegroundColor Cyan
$exp = (Invoke-WebRequest "http://localhost:8001/metrics" -UseBasicParsing -TimeoutSec 30).Content
foreach ($m in @("sa_model_auc","sa_data_drift_score","sa_n_drifted_features","sa_feature_drift_score",
                 "sa_model_auc_daily","sa_monitoring_alert_level","sa_predictions_logged_total")) {
    Test-Step "Exportateur : $m" { $exp -match "(?m)^$m[ {]" }
}
Test-Step "Exportateur : PostgreSQL joignable" { $exp -match "(?m)^sa_monitoring_db_up 1" }

Write-Host "`n6. Prometheus" -ForegroundColor Cyan
$targets = (Invoke-RestMethod "$prom/api/v1/targets" -TimeoutSec 30).data.activeTargets
foreach ($job in @("api","monitoring-exporter","prometheus")) {
    Test-Step "Cible $job : up" { ($targets | Where-Object { $_.labels.job -eq $job }).health -eq "up" }
}
$rules = (Invoke-RestMethod "$prom/api/v1/rules" -TimeoutSec 30).data.groups.rules
foreach ($r in @("ModelAUCDegraded","DataDriftHigh","APIHighLatency","DataDriftModerate","DataQualityNulls")) {
    Test-Step "Règle $r chargée" { ($rules | Where-Object { $_.name -eq $r }).health -eq "ok" }
}
$auc = Get-PromValue "sa_model_auc"
Test-Step "Prometheus collecte sa_model_auc ($([math]::Round([double]@($auc)[0].value[1], 3)))" { @($auc).Count -ge 1 }
$state = ($rules | Where-Object { $_.name -eq "ModelAUCDegraded" }).state
$aucValue = [double]@($auc)[0].value[1]
Test-Step "ModelAUCDegraded cohérente avec l'AUC (état : $state)" {
    if ($aucValue -lt 0.75) { $state -in @("pending","firing") } else { $state -eq "inactive" } }

Write-Host "`n7. Alertmanager -> webhook -> notifications" -ForegroundColor Cyan
Test-Step "Alertmanager prêt" { (Invoke-WebRequest "http://localhost:9093/-/ready" -UseBasicParsing -TimeoutSec 10).StatusCode -eq 200 }
$tag = "Phase7Test$(Get-Random -Maximum 999999)"
$end = (Get-Date).ToUniversalTime().AddMinutes(2).ToString("yyyy-MM-ddTHH:mm:ssZ")
$alert = "[{`"labels`":{`"alertname`":`"$tag`",`"severity`":`"slack`"},`"annotations`":{`"summary`":`"test`"},`"endsAt`":`"$end`"}]"
Invoke-RestMethod -Method Post "http://localhost:9093/api/v2/alerts" -ContentType "application/json" -Body $alert | Out-Null
$found = 0
for ($i = 0; $i -lt 24 -and $found -eq 0; $i++) {
    Start-Sleep -Seconds 5
    $found = [int](Invoke-Sql "SELECT count(*) FROM notifications WHERE message LIKE '%$tag%'")
}
Test-Step "Alerte de test routée jusqu'à la table notifications" { $found -ge 1 }

Write-Host "`n8. Grafana" -ForegroundColor Cyan
Test-Step "Grafana en bonne santé" { (Invoke-RestMethod "http://localhost:3000/api/health" -TimeoutSec 10).database -eq "ok" }
$ds = Get-Grafana "/api/datasources"
Test-Step "Sources Prometheus et PostgreSQL provisionnées" { ($ds.name -contains "Prometheus") -and ($ds.name -contains "PostgreSQL") }
$dash = Get-Grafana "/api/dashboards/uid/smart-aviation-ml"
Test-Step "Tableau de bord « $($dash.dashboard.title) » ($(@($dash.dashboard.panels).Count) panneaux)" {
    @($dash.dashboard.panels | Where-Object { $_.type -ne "row" }).Count -ge 10 }

Write-Host "`n========================================"
Write-Host "  Resultat : $($script:pass) OK, $($script:fail) FAIL"
Write-Host "========================================`n"
if ($script:fail -gt 0) { exit 1 }
