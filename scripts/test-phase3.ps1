# ============================================================
#  Smart Aviation — Tests de la Phase 3 (Bronze -> Silver -> Gold)
#  Prérequis : Phases 1 et 2 en place (conteneurs démarrés, Bronze chargé).
#  Durée : ~8 min (relance réelle du pipeline batch et streaming).
#  Usage : powershell -ExecutionPolicy Bypass -File scripts\test-phase3.ps1
# ============================================================

$ErrorActionPreference = "Continue"
$script:pass = 0
$script:fail = 0
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$py = Join-Path $env:USERPROFILE ".venvs\smart-aviation\Scripts\python.exe"
$job = Join-Path $PSScriptRoot "spark-job.ps1"

function Test-Step([string]$name, [scriptblock]$check) {
    try { $ok = & $check } catch { $ok = $false }
    if ($ok) { Write-Host "  [OK]   $name" -ForegroundColor Green; $script:pass++ }
    else     { Write-Host "  [FAIL] $name" -ForegroundColor Red;   $script:fail++ }
}

function Invoke-Job([string[]]$arguments) {
    $out = powershell -ExecutionPolicy Bypass -File $job @arguments 2>&1 | ForEach-Object { "$_" }
    return @{ ok = ($LASTEXITCODE -eq 0); lines = $out }
}

function Get-Inspection {
    $r = Invoke-Job @("src/processing/inspect_layers.py")
    $map = @{}
    foreach ($l in $r.lines) {
        if ($l -match "^INSPECT (\S+) (.*)$") {
            foreach ($kv in ($Matches[2] -split " ")) {
                if ($kv -match "^([^=]+)=(.*)$") { $map["$($Matches[1])"] = $Matches[2] }
            }
        }
    }
    # les clés "rows" de plusieurs tables : on relit table par table
    foreach ($l in $r.lines) { if ($l -match "^INSPECT (\S+) rows=(-?\d+)") { $map["$($Matches[1]).rows"] = [int64]$Matches[2] } }
    return $map
}

Write-Host "`n1. Fichiers de la Phase 3" -ForegroundColor Cyan
foreach ($f in @("src\processing\spark_common.py","src\processing\quality_rules.py","src\processing\schema_validator.py",
                 "src\processing\feature_contract.py","src\processing\bronze_layer.py","src\processing\silver_layer.py",
                 "src\processing\gold_layer.py","src\processing\register_dataset.py","src\processing\inspect_layers.py",
                 "scripts\spark-job.ps1","scripts\spark-tests.ps1")) {
    Test-Step $f { Test-Path (Join-Path $root $f) }
}

Write-Host "`n2. Tests unitaires et qualite (hote)" -ForegroundColor Cyan
Test-Step "pytest tests/unit (Pandera, contrats, MLflow simule)" { & $py -m pytest tests/unit -q 2>&1 | Out-Null; $LASTEXITCODE -eq 0 }
Test-Step "flake8 src tests" { & $py -m flake8 --max-line-length 130 src tests 2>&1 | Out-Null; $LASTEXITCODE -eq 0 }
Test-Step "bandit src/processing" { & $py -m bandit -q -r src/processing -ll 2>&1 | Out-Null; $LASTEXITCODE -eq 0 }

Write-Host "`n3. Tests Spark (conteneur sa-jupyter)" -ForegroundColor Cyan
$spark = powershell -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "spark-tests.ps1") 2>&1 | ForEach-Object { "$_" }
Test-Step "pytest tests/spark : $(($spark | Select-String 'passed|failed' | Select-Object -Last 1))" { $LASTEXITCODE -eq 0 }

Write-Host "`n4. Flux temps reel : Kafka -> Bronze -> Silver" -ForegroundColor Cyan
$before = Get-Inspection
& $py -m src.ingestion.simulator_producer --ticks 1 --interval-s 0 2>&1 | Out-Null
'{"event_id":"test-phase3-invalide","sensor_type":"VIBRATION"}' | docker exec -i sa-kafka kafka-console-producer --bootstrap-server localhost:9092 --topic sensors 2>$null
$bronze = Invoke-Job @("src/processing/bronze_layer.py","--once")
Test-Step "bronze_layer --once (Kafka -> Delta)" { $bronze.ok }
Test-Step "Message incomplet rejete avec alerte SCHEMA_ALERT" { ($bronze.lines | Where-Object { $_ -match "SCHEMA_ALERT topic=sensors" }).Count -ge 1 }
$silverStream = Invoke-Job @("src/processing/silver_layer.py","stream","--once")
Test-Step "silver_layer stream --once (MERGE par micro-batch)" { $silverStream.ok }

Write-Host "`n5. Batch : Silver (2 passages) -> Gold -> MLflow" -ForegroundColor Cyan
$s1 = Invoke-Job @("src/processing/silver_layer.py","batch")
$s2 = Invoke-Job @("src/processing/silver_layer.py","batch")
$c1 = $s1.lines | Where-Object { $_ -like "SILVER*" }; $c2 = $s2.lines | Where-Object { $_ -like "SILVER*" }
Test-Step "Silver batch termine" { $s1.ok -and $s2.ok }
Test-Step "Silver idempotent (memes comptes au 2e passage)" { $c1.Count -eq 2 -and (($c1 -join "|") -eq ($c2 -join "|")) }
$gold = Invoke-Job @("src/processing/gold_layer.py")
Test-Step "Gold features_ml ecrit" { $gold.ok -and ($gold.lines | Where-Object { $_ -match "^GOLD features_ml rows=\d+" }) }
$sha = ($gold.lines | Where-Object { $_ -match "sha256=([0-9a-f]{64})" } | Select-Object -First 1) -replace ".*sha256=", ""
& $py -m src.processing.register_dataset 2>&1 | Out-Null
Test-Step "Manifeste enregistre dans MLflow (tag dataset_sha256)" {
    & $py -m src.processing.register_dataset --verify 2>&1 | Out-Null
    ($sha.Length -eq 64) -and ($LASTEXITCODE -eq 0)
}

Write-Host "`n6. Controles des donnees Silver et Gold" -ForegroundColor Cyan
$m = Get-Inspection
Test-Step "Silver flights_bts : aucune cle en double" { $m["duplicate_keys"] -eq "0" }
Test-Step "Silver flights_bts : toutes les heures prevues converties en UTC" { $m["null_sched_dep_utc"] -eq "0" }
Test-Step "Silver flights_bts : retards negatifs conserves (departs en avance)" { [int64]$m["negative_dep_delay"] -gt 0 }
Test-Step "Quarantaine : seulement des motifs connus" { $m["reasons"] -match "^([a-z_]+(_out_of_range|_not_allowed|_missing|_timezone_unknown):\d+,?)*$" }
Test-Step "Silver sensor_readings : +30 lectures apres le flux" { $m["silver.sensor_readings.rows"] -ge ($before["silver.sensor_readings.rows"] + 30) }
Test-Step "Silver bookings_reservations alimente par le CDC" { $m["silver.bookings_reservations.rows"] -ge 1 }
Test-Step "Gold : aucune feature interdite (aeroport, fuite)" { $m["forbidden_features"] -eq "[]" }
Test-Step "Gold : toutes les features presentes" { $m["missing_features"] -eq "[]" }
Test-Step "Gold : couverture meteo au depart >= 99 %" { [double]::Parse($m["dep_weather_coverage"], [Globalization.CultureInfo]::InvariantCulture) -ge 0.99 }
Test-Step "Gold : delay_minutes jamais negatif" { [double]::Parse($m["min_delay_minutes"], [Globalization.CultureInfo]::InvariantCulture) -ge 0 }
Test-Step "Gold : taux de retard plausible (5-60 %)" {
    $r = [double]::Parse($m["delay_rate"], [Globalization.CultureInfo]::InvariantCulture); ($r -gt 0.05) -and ($r -lt 0.6)
}

Write-Host "`n========================================"
Write-Host "  Resultat : $($script:pass) OK, $($script:fail) FAIL"
Write-Host "========================================`n"
if ($script:fail -gt 0) { exit 1 }
