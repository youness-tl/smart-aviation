# ============================================================
#  Smart Aviation — Tests de la Phase 4 (modèles ML et DL)
#  Prérequis : Phase 3 en place, modèles entraînés (voir README / prompt Phase 4).
#  Usage : powershell -ExecutionPolicy Bypass -File scripts\test-phase4.ps1
# ============================================================

$ErrorActionPreference = "Continue"
$script:pass = 0
$script:fail = 0
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$py = Join-Path $env:USERPROFILE ".venvs\smart-aviation\Scripts\python.exe"
$dvc = Join-Path $env:USERPROFILE ".venvs\smart-aviation\Scripts\dvc.exe"

function Test-Step([string]$name, [scriptblock]$check) {
    try { $ok = & $check } catch { $ok = $false }
    if ($ok) { Write-Host "  [OK]   $name" -ForegroundColor Green; $script:pass++ }
    else     { Write-Host "  [FAIL] $name" -ForegroundColor Red;   $script:fail++ }
}

Write-Host "`n1. Fichiers de la Phase 4" -ForegroundColor Cyan
foreach ($f in @("src\ml\split.py","src\ml\common.py","src\ml\export_features.py","src\ml\delay_classifier.py",
                 "src\ml\spark_delay_rf.py","src\ml\delay_regressor.py","src\ml\cause_classifier.py",
                 "src\ml\anomaly_detector.py","src\ml\check_registry.py")) {
    Test-Step $f { Test-Path (Join-Path $root $f) }
}

Write-Host "`n2. Tests unitaires et qualite" -ForegroundColor Cyan
Test-Step "pytest tests/unit" { & $py -m pytest tests/unit -q -p no:cacheprovider 2>&1 | Out-Null; $LASTEXITCODE -eq 0 }
Test-Step "flake8 src tests" { & $py -m flake8 --max-line-length 130 src tests 2>&1 | Out-Null; $LASTEXITCODE -eq 0 }
Test-Step "bandit src/ml" { & $py -m bandit -q -r src/ml -ll 2>&1 | Out-Null; $LASTEXITCODE -eq 0 }

Write-Host "`n3. Donnees et modeles versionnes (DVC)" -ForegroundColor Cyan
Test-Step "data/processed/features_ml.dvc (export Gold)" { Test-Path "data\processed\features_ml.dvc" }
Test-Step "models.dvc" { Test-Path "models.dvc" }
foreach ($m in @("delay_classifier.joblib","delay_regressor.joblib","delay_cause.joblib","lstm_autoencoder.keras",
                 "lstm_autoencoder.json")) {
    Test-Step "models\$m" { Test-Path "models\$m" }
}
Test-Step "Cache local et remote MinIO synchronises" { (& $dvc status --cloud 2>&1 | Out-String) -match "in sync|up to date" }
Test-Step "Aucun modele suivi par Git" { -not (git ls-files models | Where-Object { $_ -match "\.(joblib|keras|h5|pkl)$" }) }

Write-Host "`n4. Registre MLflow (Staging, tracabilite, metriques, prediction)" -ForegroundColor Cyan
$lines = & $py -m src.ml.check_registry 2>$null | Where-Object { $_ -like "CHECK *" }
foreach ($l in $lines) {
    $parts = $l -split " ", 4
    $detail = if ($parts.Count -gt 3) { " ($($parts[3]))" } else { "" }
    Test-Step "$($parts[1])$detail" { $parts[2] -eq "OK" }
}
Test-Step "Controle du registre execute" { $lines.Count -ge 15 }

Write-Host "`n========================================"
Write-Host "  Resultat : $($script:pass) OK, $($script:fail) FAIL"
Write-Host "========================================`n"
if ($script:fail -gt 0) { exit 1 }
