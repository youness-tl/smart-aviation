# ============================================================
#  Smart Aviation — Démarrage pour une démonstration
#  Démarre tous les services, attend qu'ils soient prêts, réchauffe l'assistant (LLM) et les prédictions,
#  puis ouvre les pages à montrer dans le navigateur.
#  Usage : powershell -ExecutionPolicy Bypass -File scripts\demo.ps1
#  Option : -NoBrowser (ne pas ouvrir les pages)
# ============================================================
param([switch]$NoBrowser)

$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Write-Step([string]$text) { Write-Host "`n>> $text" -ForegroundColor Cyan }
function Write-Ok([string]$text)   { Write-Host "   [OK]  $text" -ForegroundColor Green }
function Write-Bad([string]$text)  { Write-Host "   [!!]  $text" -ForegroundColor Red }

function Wait-Url([string]$name, [string]$url, [int]$timeoutS = 300) {
    $deadline = (Get-Date).AddSeconds($timeoutS)
    while ((Get-Date) -lt $deadline) {
        try {
            $r = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 10
            if ($r.StatusCode -lt 500) { Write-Ok "$name prêt ($url)"; return $true }
        } catch {
            $code = 0
            if ($_.Exception.Response) { $code = [int]$_.Exception.Response.StatusCode }
            if ($code -ge 300 -and $code -lt 500) { Write-Ok "$name prêt ($url)"; return $true }
        }
        Start-Sleep -Seconds 5
    }
    Write-Bad "$name ne répond pas après $timeoutS s ($url)"
    return $false
}

Write-Step "1. Docker Desktop"
docker info 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Bad "Docker ne répond pas : lancer Docker Desktop, attendre qu'il soit prêt, puis relancer ce script."
    exit 1
}
Write-Ok "Docker répond"

Write-Step "2. Ollama (assistant)"
try {
    $tags = Invoke-RestMethod -Uri "http://localhost:11434/api/tags" -TimeoutSec 5
    Write-Ok ("Ollama répond, modèles : " + (($tags.models | ForEach-Object { $_.name }) -join ", "))
} catch {
    Write-Bad "Ollama ne répond pas : ouvrir l'application Ollama. L'assistant donnera sinon une réponse de secours."
}

Write-Step "3. Démarrage des services (docker compose up -d)"
docker compose up -d 2>&1 | Select-String -Pattern "Error|error" | ForEach-Object { Write-Bad $_ }
docker compose up -d airflow-scheduler 2>$null | Out-Null

Write-Step "4. Attente des services"
$ok = $true
$ok = (Wait-Url "API FastAPI" "http://localhost:8000/health" 420) -and $ok
$ok = (Wait-Url "Site web" "http://localhost:8085/healthz") -and $ok
$ok = (Wait-Url "Grafana" "http://localhost:3000/api/health") -and $ok
$ok = (Wait-Url "MLflow" "http://localhost:5000") -and $ok
$ok = (Wait-Url "Airflow" "http://localhost:8082/health") -and $ok
$ok = (Wait-Url "Prometheus" "http://localhost:9090/-/ready") -and $ok

Write-Step "5. Réchauffage des prédictions et de l'assistant"
try {
    $p = Invoke-RestMethod -Uri "http://localhost:8000/predict/delay?explain=true" -Method Post `
        -Body '{"flight_iata":"AT700"}' -ContentType "application/json" -TimeoutSec 120
    Write-Ok ("Prédiction AT700 : {0:P0} de risque de retard" -f $p.probability)
} catch { Write-Bad "Prédiction impossible : $($_.Exception.Message)"; $ok = $false }

$routes = 0
for ($i = 0; $i -lt 40 -and $routes -eq 0; $i++) {
    try { $routes = @((Invoke-RestMethod -Uri "http://localhost:8000/dashboard/routes" -TimeoutSec 10).routes).Count } catch {}
    if ($routes -eq 0) { Start-Sleep -Seconds 3 }
}
if ($routes -gt 0) { Write-Ok "Carte du tableau de bord : $routes routes prédites" } else { Write-Bad "Routes pas encore calculées (réessayer dans une minute)" }

Write-Host "   ...  premier message à l'assistant (jusqu'à une minute, chargement du modèle)" -ForegroundColor Gray
try {
    $body = [Text.Encoding]::UTF8.GetBytes('{"user_id":1,"message":"Bonjour, quels sont mes droits si mon vol est annulé ?"}')
    $c = Invoke-RestMethod -Uri "http://localhost:8000/chat" -Method Post -Body $body `
        -ContentType "application/json; charset=utf-8" -TimeoutSec 180
    if ($c.model -eq "fallback") { Write-Bad "Assistant en mode secours (Ollama indisponible)" }
    else { Write-Ok ("Assistant prêt (modèle {0}, {1:N0} ms)" -f $c.model, $c.latency_ms) }
} catch { Write-Bad "Assistant : $($_.Exception.Message)" }

Write-Host "   ...  voyages à venir des clients et notifications de risque de retard" -ForegroundColor Gray
docker exec sa-api python -m src.ingestion.booking_simulator --schedule-only --days 15 2>$null | Out-Null   # programme prolongé (idempotent)
docker exec sa-api python -m src.ingestion.upcoming_bookings 2>$null | Out-Null
$token = ""
$line = Get-Content .env | Where-Object { $_ -match '^ADMIN_TOKEN=' } | Select-Object -First 1
if ($line) { $token = $line.Substring(12).Trim() }
try {
    $n = Invoke-RestMethod -Uri "http://localhost:8000/admin/notify-delays" -Method Post -Headers @{ "X-Admin-Token" = $token } -TimeoutSec 300
    Write-Ok ("Notifications : {0} clients avec un vol dans les {1} h, {2} nouvelles notifications" -f $n.reservations, $n.horizon_h, $n.created)
} catch { Write-Bad "Notifications : $($_.Exception.Message)" }

Write-Host "   ...  gouvernance : qualité, cube, catalogue et dashboard Superset" -ForegroundColor Gray
try {
    $q = Invoke-RestMethod -Uri "http://localhost:8000/quality" -TimeoutSec 30
    $nv = @($q.validations).Count
    if ($nv -gt 0) { Write-Ok ("Great Expectations : {0} validations de Silver, sortie conforme : {1}" -f $nv, $q.all_passed) }
    else { Write-Bad "Great Expectations : aucune validation (lancer le DAG dag_daily_pipeline dans Airflow)" }
    $cube = Invoke-RestMethod -Uri "http://localhost:8000/analytics/cube?dims=&min_vols=0&limit=1" -TimeoutSec 30
    Write-Ok ("Cube Spark SQL : {0:N0} vols, taux de retard {1:P1}" -f $cube.rows[0].vols, $cube.rows[0].taux_retard)
} catch { Write-Bad "Cube indisponible : lancer le DAG (tâches cube puis serving)" }
if ((Wait-Url "Superset" "http://localhost:8088/health" 300)) {
    docker exec sa-superset python /app/superset_dashboard.py 2>$null | Select-Object -Last 1 | ForEach-Object { Write-Ok "Superset : $_" }
}

Write-Step "6. Récapitulatif"
docker compose ps --format "table {{.Name}}\t{{.State}}\t{{.Status}}" 2>$null | Select-String -NotMatch "init"
Write-Host ""
Write-Host "  Site web (accueil)  http://localhost:8085" -ForegroundColor White
Write-Host "  API (Swagger) ..... http://localhost:8000/docs"
Write-Host "  Grafana ........... http://localhost:3000"
Write-Host "  Airflow ........... http://localhost:8082"
Write-Host "  MLflow ............ http://localhost:5000"
Write-Host "  Prometheus ........ http://localhost:9090"
Write-Host "  Kafka UI .......... http://localhost:8080"
Write-Host "  Console MinIO ..... http://localhost:9001"
Write-Host "  Superset .......... http://localhost:8088/superset/dashboard/smart-aviation/"
Write-Host "  Analyse (cube) .... http://localhost:8085/analyse"
Write-Host "  Gouvernance ....... http://localhost:8085/gouvernance"
Write-Host "  (identifiants et jeton de la page Supervision : fichier .env)" -ForegroundColor Gray

if (-not $NoBrowser) {
    foreach ($u in @("http://localhost:8085/", "http://localhost:8085/dashboard", "http://localhost:8085/flight/AT700", "http://localhost:8085/chatbot",
                     "http://localhost:8085/admin/monitoring", "http://localhost:8000/docs", "http://localhost:5000",
                     "http://localhost:8082")) {
        Start-Process $u
    }
}

if ($ok) { Write-Host "`n  Tout est prêt pour la démonstration.`n" -ForegroundColor Green; exit 0 }
Write-Host "`n  Certains services ne sont pas prêts : voir les lignes [!!] ci-dessus.`n" -ForegroundColor Yellow
exit 1
