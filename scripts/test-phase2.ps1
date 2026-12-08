# ============================================================
#  Smart Aviation — Tests de la Phase 2 (ingestion)
#  Prérequis : Phase 1 démarrée (docker compose up -d), données chargées
#  (download_bts, load_airports, load_weather_history, bronze_batch all).
#  Usage : powershell -ExecutionPolicy Bypass -File scripts\test-phase2.ps1
# ============================================================

$ErrorActionPreference = "Continue"
$script:pass = 0
$script:fail = 0
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$py = Join-Path $env:USERPROFILE ".venvs\smart-aviation\Scripts\python.exe"
$dvc = Join-Path $env:USERPROFILE ".venvs\smart-aviation\Scripts\dvc.exe"

$cfg = @{}
Get-Content (Join-Path $root ".env") | Where-Object { $_ -match "^\s*([A-Z0-9_]+)=(.*)$" } | ForEach-Object { $cfg[$Matches[1]] = $Matches[2].Trim() }
$pgUser = $cfg["POSTGRES_USER"]; $pgDb = $cfg["POSTGRES_DB"]

function Test-Step([string]$name, [scriptblock]$check) {
    try { $ok = & $check } catch { $ok = $false }
    if ($ok) { Write-Host "  [OK]   $name" -ForegroundColor Green; $script:pass++ }
    else     { Write-Host "  [FAIL] $name" -ForegroundColor Red;   $script:fail++ }
}

function Invoke-Py([string[]]$arguments) {
    & $py @arguments 2>&1 | Out-Null
    return $LASTEXITCODE
}

function Get-TopicSize([string]$topic) {
    $lines = docker exec sa-kafka kafka-get-offsets --bootstrap-server localhost:9092 --topic $topic 2>$null
    $total = 0
    foreach ($l in $lines) { if ($l -match ":(\d+)$") { $total += [int64]$Matches[1] } }
    return $total
}

Write-Host "`n1. Fichiers de la Phase 2" -ForegroundColor Cyan
foreach ($f in @("src\ingestion\common.py","src\ingestion\airlabs_producer.py","src\ingestion\simulator_producer.py",
                 "src\ingestion\weather_producer.py","src\ingestion\debezium_config.json",
                 "src\ingestion\historical\bts_schema.py","src\ingestion\historical\download_bts.py",
                 "src\ingestion\historical\load_airports.py","src\ingestion\historical\load_weather_history.py",
                 "src\ingestion\historical\load_opensky.py","src\ingestion\historical\bronze_batch.py",
                 "scripts\register-debezium.ps1")) {
    Test-Step $f { Test-Path (Join-Path $root $f) }
}
Test-Step "Pas de champ visibility (absent d'Open-Meteo Historical)" {
    -not (Select-String -Path "src\ingestion\weather_producer.py","src\ingestion\historical\*.py" -Pattern '"visibility"' -Quiet)
}

Write-Host "`n2. Tests unitaires et qualite" -ForegroundColor Cyan
Test-Step "pytest tests/unit" { (Invoke-Py @("-m","pytest","tests/unit","-q")) -eq 0 }
Test-Step "flake8 src/ingestion" { (Invoke-Py @("-m","flake8","--max-line-length","130","src/ingestion","tests/unit")) -eq 0 }
Test-Step "bandit src/ingestion (aucun probleme moyen ou eleve)" { (Invoke-Py @("-m","bandit","-q","-r","src/ingestion","-ll")) -eq 0 }

Write-Host "`n3. Debezium CDC (PostgreSQL -> bookings-cdc)" -ForegroundColor Cyan
Test-Step "Kafka Connect repond sur :8083" {
    (Invoke-RestMethod http://localhost:8083/ -TimeoutSec 10).version -ne $null
}
Test-Step "Connecteur pfa-postgres-cdc RUNNING" {
    $s = Invoke-RestMethod http://localhost:8083/connectors/pfa-postgres-cdc/status -TimeoutSec 10
    ($s.connector.state -eq "RUNNING") -and ($s.tasks[0].state -eq "RUNNING")
}
$seat = "T" + (Get-Random -Minimum 10 -Maximum 99)
$before = Get-TopicSize "bookings-cdc"
docker exec sa-postgres psql -U $pgUser -d $pgDb -qc "UPDATE reservations SET siege='$seat' WHERE id=2;" | Out-Null
Start-Sleep -Seconds 5
$cdc = docker exec sa-kafka kafka-console-consumer --bootstrap-server localhost:9092 --topic bookings-cdc --from-beginning --timeout-ms 10000 2>$null
docker exec sa-postgres psql -U $pgUser -d $pgDb -qc "UPDATE reservations SET siege='2C' WHERE id=2;" | Out-Null
Test-Step "UPDATE capture (op=u, siege $seat)" {
    ($cdc | Where-Object { $_ -match "`"siege`":`"$seat`"" -and $_ -match "`"__op`":`"u`"" }).Count -ge 1
}
Test-Step "Nouveau message dans bookings-cdc" { (Get-TopicSize "bookings-cdc") -gt $before }
Test-Step "Colonnes PII exclues (email, telephone)" {
    -not ($cdc | Where-Object { $_ -match "`"email`"|`"telephone`"" })
}

Write-Host "`n4. Producteurs temps reel -> Kafka" -ForegroundColor Cyan
$s0 = Get-TopicSize "sensors"
Test-Step "Simulateur IoT (1 tick)" { (Invoke-Py @("-m","src.ingestion.simulator_producer","--ticks","1","--interval-s","0")) -eq 0 }
Test-Step "Topic sensors : +30 messages" { (Get-TopicSize "sensors") -ge ($s0 + 30) }
$w0 = Get-TopicSize "weather"
Test-Step "Producteur meteo Open-Meteo (--once)" { (Invoke-Py @("-m","src.ingestion.weather_producer","--once")) -eq 0 }
Test-Step "Topic weather : +3 messages (CMN, CDG, ORY)" { (Get-TopicSize "weather") -ge ($w0 + 3) }
$f0 = Get-TopicSize "flights-raw"
Test-Step "AirLabs --replay (fixture, sans quota)" {
    (Invoke-Py @("-m","src.ingestion.airlabs_producer","--replay","tests/fixtures/airlabs_schedules_sample.json")) -eq 0
}
Test-Step "Topic flights-raw : +3 messages" { (Get-TopicSize "flights-raw") -ge ($f0 + 3) }
if ($cfg["AIRLABS_API_KEY"] -eq "your_airlabs_api_key_here") {
    Test-Step "AirLabs sans cle : arret propre (code 2)" { (Invoke-Py @("-m","src.ingestion.airlabs_producer","--once")) -eq 2 }
} else {
    Write-Host "  [INFO] Cle AirLabs presente : appel reel non lance par le test (quota)" -ForegroundColor Yellow
}
if ($cfg["OPENSKY_CLIENT_ID"] -eq "your_opensky_client_id_here") {
    Test-Step "OpenSky sans identifiants : arret propre (code 2)" { (Invoke-Py @("-m","src.ingestion.historical.load_opensky")) -eq 2 }
} else {
    Test-Step "OpenSky : chargement d'hier" { (Invoke-Py @("-m","src.ingestion.historical.load_opensky")) -eq 0 }
}
Test-Step "Archives AirLabs sans cle API" {
    -not (Get-ChildItem "data\raw\airlabs\*.json" -ErrorAction SilentlyContinue | Select-String -Pattern "api_key" -Quiet)
}

Write-Host "`n5. Donnees brutes locales" -ForegroundColor Cyan
Test-Step "CSV BTS dans data/raw/bts" { (Get-ChildItem "data\raw\bts\*.csv").Count -ge 1 }
Test-Step "Meteo horaire Parquet dans data/raw/weather" { (Get-ChildItem "data\raw\weather\*.parquet").Count -ge 1 }
Test-Step "airports.csv : CMN = GMMN, Africa/Casablanca" {
    (Select-String -Path "data\reference\airports.csv" -Pattern "^CMN,GMMN,.*,Africa/Casablanca," -Quiet)
}

Write-Host "`n6. Couche Bronze (Delta Lake sur MinIO)" -ForegroundColor Cyan
$env:MSYS_NO_PATHCONV = "1"
$bronze = docker exec -e PYTHONPATH=/home/jovyan sa-jupyter spark-submit `
    --packages io.delta:delta-spark_2.12:3.1.0,org.apache.hadoop:hadoop-aws:3.3.4 `
    /home/jovyan/src/ingestion/historical/bronze_batch.py check 2>$null | Where-Object { $_ -like "CHECK*" }
foreach ($t in @("ref_airports","bts_flights","weather_hourly")) {
    Test-Step "Table $t non vide" {
        $line = $bronze | Where-Object { $_ -match "^CHECK $t rows=(\d+)" } | Select-Object -First 1
        ($line -match "rows=(\d+)") -and ([int64]$Matches[1] -gt 0)
    }
}
Test-Step "bts_flights partitionnee par year/month" { ($bronze | Where-Object { $_ -match "^CHECK bts_flights rows=\d+ partitions=\[\(\d{4}, \d+\)" }).Count -eq 1 }
Test-Step "bts_flights : heures hhmm, dates et annulations valides" {
    ($bronze | Where-Object { $_ -match "crs_dep_time_not_hhmm=0 null_fl_date=0 cancelled=\d+ null_cancelled=0" }).Count -eq 1
}

Write-Host "`n7. Versionnement DVC" -ForegroundColor Cyan
foreach ($f in @("data\raw\bts.dvc","data\raw\weather.dvc","data\reference.dvc")) {
    Test-Step "$f present" { Test-Path $f }
}
Test-Step "Cache local et remote MinIO synchronises" {
    $out = & $dvc status --cloud 2>&1 | Out-String
    $out -match "in sync|up to date"
}
Test-Step "Aucun fichier de donnees suivi par Git" {
    -not (git ls-files "data" | Where-Object { $_ -match "\.(csv|parquet|json)$" })
}

Write-Host "`n========================================"
Write-Host "  Resultat : $($script:pass) OK, $($script:fail) FAIL"
Write-Host "========================================`n"
if ($script:fail -gt 0) { exit 1 }
