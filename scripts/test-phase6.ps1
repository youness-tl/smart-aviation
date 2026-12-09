# ============================================================
#  Smart Aviation — Tests de la Phase 6 (API FastAPI, RAG, segmentation)
#  Prérequis : Ollama lancé sous Windows (modèle qwen3.5:4b) ; docker compose up -d --build api ; simulateur de réservations, segmentation et
#              build_serving exécutés (voir le prompt Phase 6).
#  Usage : powershell -ExecutionPolicy Bypass -File scripts\test-phase6.ps1
# ============================================================

$ErrorActionPreference = "Continue"
$script:pass = 0
$script:fail = 0
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$py = Join-Path $env:USERPROFILE ".venvs\smart-aviation\Scripts\python.exe"
$api = "http://localhost:8000"

function Test-Step([string]$name, [scriptblock]$check) {
    try { $ok = & $check } catch { $ok = $false }
    if ($ok) { Write-Host "  [OK]   $name" -ForegroundColor Green; $script:pass++ }
    else     { Write-Host "  [FAIL] $name" -ForegroundColor Red;   $script:fail++ }
}
function Invoke-Api([string]$path, $body) {
    $json = $body | ConvertTo-Json -Depth 6 -Compress
    Invoke-RestMethod -Method Post -Uri "$api$path" -ContentType "application/json; charset=utf-8" `
        -Body ([Text.Encoding]::UTF8.GetBytes($json)) -TimeoutSec 180
}
function Get-Status([string]$path, $body) {
    try { Invoke-Api $path $body | Out-Null; 200 } catch { [int]$_.Exception.Response.StatusCode }
}
function Invoke-Sql([string]$sql) {
    # SQL passé par l'entrée standard : PowerShell 5.1 altère les guillemets des arguments de docker exec
    $sql | docker exec -i sa-postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tA' 2>$null
}

Write-Host "`n1. Fichiers de la Phase 6" -ForegroundColor Cyan
foreach ($f in @("src\api\main.py","src\api\config.py","src\api\db.py","src\api\schemas.py","src\api\model_loader.py",
                 "src\api\features.py","src\api\rag_service.py","src\rag\embeddings.py","src\rag\indexer.py",
                 "src\ingestion\booking_simulator.py","src\ml\passenger_segmentation.py","src\serving\build_serving.py",
                 "docker\api\Dockerfile","docker\api\requirements-api.txt",".dockerignore","tests\unit\test_api.py")) {
    Test-Step $f { Test-Path (Join-Path $root $f) }
}
Test-Step "Base de connaissances (>= 10 documents)" { (Get-ChildItem docs\knowledge\*.md).Count -ge 10 }

Write-Host "`n2. Tests unitaires et qualite" -ForegroundColor Cyan
Test-Step "pytest tests/unit" { & $py -m pytest tests/unit -q -p no:cacheprovider 2>&1 | Out-Null; $LASTEXITCODE -eq 0 }
Test-Step "flake8 src tests dags" { & $py -m flake8 --max-line-length 130 src tests dags 2>&1 | Out-Null; $LASTEXITCODE -eq 0 }
Test-Step "bandit src/api src/rag src/serving" {
    & $py -m bandit -q -r src/api src/rag src/serving -ll 2>&1 | Out-Null; $LASTEXITCODE -eq 0 }

Write-Host "`n3. Conteneurs" -ForegroundColor Cyan
Test-Step "sa-api en marche" { (docker inspect -f "{{.State.Running}}" sa-api 2>$null) -eq "true" }
Test-Step "sa-api healthy" { (docker inspect -f "{{.State.Health.Status}}" sa-api 2>$null) -eq "healthy" }
$llm = (Invoke-RestMethod "$api/health" -TimeoutSec 120).llm_model
Test-Step "Ollama joignable depuis sa-api, modele $llm present" {
    $tags = docker exec sa-api python -c "import urllib.request,json,os; print(json.load(urllib.request.urlopen(os.environ['OLLAMA_URL']+'/api/tags', timeout=10)))" 2>$null
    ($tags | Out-String) -match [regex]::Escape($llm) }
Test-Step "API sans secret dans l'image" { -not (docker exec sa-api ls /app/.env 2>$null) }

Write-Host "`n4. Donnees simulees, segmentation, couche de service" -ForegroundColor Cyan
Test-Step "Passagers simules dans PostgreSQL (>= 500)" { [int](Invoke-Sql "SELECT count(*) FROM passagers WHERE email LIKE '%@sim.example.com'") -ge 500 }
Test-Step "Programme des vols a venir (>= 200)" { [int](Invoke-Sql "SELECT count(*) FROM vols WHERE heure_dep > now()") -ge 200 }
Test-Step "Segments charges (passenger_segments)" { [int](Invoke-Sql "SELECT count(*) FROM passenger_segments") -ge 500 }
Test-Step "3 recommandations par passager" { [int](Invoke-Sql "SELECT max(rank) FROM passenger_recommendations") -eq 3 }
Test-Step "Tables serving (aeroports, routes, compagnies, trafic)" {
    [int](Invoke-Sql "SELECT LEAST((SELECT count(*) FROM serving_origin_stats),(SELECT count(*) FROM serving_route_stats),(SELECT count(*) FROM serving_airline_stats),(SELECT count(*) FROM serving_traffic))") -ge 10 }
$seg = Get-Content data\processed\metrics\segmentation.json -Raw -Encoding UTF8 | ConvertFrom-Json
Test-Step "K-Means : silhouette > 0.3 (k=$($seg.segmentation.k), $([math]::Round($seg.segmentation.silhouette,3)))" { $seg.segmentation.silhouette -gt 0.3 }
Test-Step "K-Means retrouve en partie les profils (ARI $([math]::Round($seg.segmentation.adjusted_rand_vs_simulator,3)) > 0.2)" {
    $seg.segmentation.adjusted_rand_vs_simulator -gt 0.2 }
Test-Step "ALS bat la popularite (hit@3 $([math]::Round($seg.als.hit_rate_at_3,3)) vs $([math]::Round($seg.als.popularity_hit_rate_at_3,3)))" {
    $seg.als.hit_rate_at_3 -gt $seg.als.popularity_hit_rate_at_3 }
Test-Step "Index RAG (embeddings >= 20 morceaux)" { [int](Invoke-Sql "SELECT count(*) FROM embeddings") -ge 20 }

Write-Host "`n5. Endpoints" -ForegroundColor Cyan
$h = Invoke-RestMethod "$api/health" -TimeoutSec 120
Test-Step "GET /health : ok, modele v$($h.model_version) $($h.model_stage)" { $h.status -eq "ok" -and $h.database }
$next = (Invoke-Sql "SELECT numero_vol FROM vols WHERE heure_dep > now() + interval '2 hours' ORDER BY heure_dep LIMIT 1").Trim()
$p = Invoke-Api "/predict/delay" @{ flight_iata = $next }
Test-Step "POST /predict/delay $next (proba $($p.probability), source $($p.schedule_source))" {
    $p.probability -ge 0 -and $p.probability -le 1 -and $p.schedule_source -eq "postgres" -and $p.model_version }
$q = Invoke-Api "/predict/delay" @{ flight_iata = "AA100"; dep_iata = "JFK"; arr_iata = "LAX"; sched_dep_utc = (Get-Date).ToUniversalTime().AddDays(1).ToString("yyyy-MM-ddTHH:00:00Z") }
Test-Step "POST /predict/delay JFK->LAX (features BTS completes : $($q.missing_features.Count) manquante(s))" {
    $q.probability -ge 0 -and $q.schedule_source -eq "request" -and $q.missing_features.Count -eq 0 }
Test-Step "Vol inconnu -> 404" { (Get-Status "/predict/delay" @{ flight_iata = "ZZ999" }) -eq 404 }
Test-Step "Numero de vol invalide -> 422" { (Get-Status "/predict/delay" @{ flight_iata = "bad!" }) -eq 422 }
Test-Step "Prediction journalisee (table predictions)" { [int](Invoke-Sql "SELECT count(*) FROM predictions WHERE created_at > now() - interval '10 minutes'") -ge 2 }
$t0 = [DateTime]::UtcNow
$normal = 0..29 | ForEach-Object { $ts = $t0.AddMinutes(2 * $_).ToString("o")
    @{type="TEMPERATURE";value=85.0;timestamp=$ts}, @{type="VIBRATION";value=70.0;timestamp=$ts}, @{type="PRESSION";value=3.0;timestamp=$ts} } |
    ForEach-Object { $_ }
$a = Invoke-Api "/predict/anomaly" @{ aircraft_id = "AIRCRAFT_001"; sensor_readings = $normal }
Test-Step "POST /predict/anomaly normal (erreur $($a.reconstruction_error) < seuil $($a.threshold))" { -not $a.is_anomaly -and $a.alert_level -eq "NONE" }
$normal[-2].value = 150.0
$b = Invoke-Api "/predict/anomaly" @{ aircraft_id = "AIRCRAFT_001"; sensor_readings = $normal }
Test-Step "POST /predict/anomaly vibration 150 Hz -> HIGH" { $b.is_anomaly -and $b.alert_level -eq "HIGH" }
$uid = [int](Invoke-Sql "SELECT min(passager_id) FROM passenger_segments")
$prof = Invoke-RestMethod "$api/passengers/$uid"
Test-Step "GET /passengers/$uid (segment $($prof.segment), $($prof.recommendations.Count) recos)" { $prof.segment -and $prof.recommendations.Count -eq 3 -and $prof.synthetic_data }
$c = Invoke-Api "/chat" @{ user_id = $uid; message = "Mon vol $next est-il retardé ?" }
Test-Step "POST /chat vol (modele $($c.model), $([math]::Round($c.latency_ms/1000,1)) s)" { $c.response.Length -gt 20 -and $c.flights.Count -eq 1 }
Test-Step "Chat : LLM Ollama utilise (pas le secours)" { $c.model -eq $llm }
$d = Invoke-Api "/chat" @{ user_id = $uid; message = "Ma valise est arrivée abîmée, que dois-je faire ?" }
Test-Step "POST /chat bagages : source $($d.sources[0].source)" { $d.sources[0].source -like "02_bagages*" }
Test-Step "Conversation enregistree" { [int](Invoke-Sql "SELECT count(*) FROM conversations WHERE user_id = $uid") -ge 4 }
$m = Invoke-WebRequest "$api/metrics" -UseBasicParsing -TimeoutSec 30
Test-Step "GET /metrics (format Prometheus)" { $m.Content -match "sa_predictions_total" -and $m.Content -match "sa_api_request_seconds_bucket" }
Test-Step "Documentation OpenAPI (/docs)" { (Invoke-WebRequest "$api/docs" -UseBasicParsing -TimeoutSec 30).StatusCode -eq 200 }

Write-Host "`n========================================"
Write-Host "  Resultat : $($script:pass) OK, $($script:fail) FAIL"
Write-Host "========================================`n"
if ($script:fail -gt 0) { exit 1 }
