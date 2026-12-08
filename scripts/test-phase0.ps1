# ============================================================
#  Smart Aviation — Tests de la Phase 0 (environnement Git + DVC)
#  Usage (depuis la racine du projet) :
#    powershell -ExecutionPolicy Bypass -File scripts\test-phase0.ps1
#  Aucun accès réseau : le test DVC utilise un remote local temporaire.
# ============================================================

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$script:pass = 0
$script:fail = 0
$script:warn = 0

function Test-Step([string]$name, [scriptblock]$check) {
    try { $ok = [bool](& $check) } catch { $ok = $false }
    if ($ok) { Write-Host "  [OK]   $name" -ForegroundColor Green; $script:pass++ }
    else     { Write-Host "  [FAIL] $name" -ForegroundColor Red;   $script:fail++ }
}

function Write-Warn([string]$msg) {
    Write-Host "  [WARN] $msg" -ForegroundColor Yellow
    $script:warn++
}

function Test-Ignored([string]$path) {
    git check-ignore -q $path 2>$null
    return $LASTEXITCODE -eq 0
}

# ------------------------------------------------------------
Write-Host "`n1. Outils installes" -ForegroundColor Cyan
Test-Step "git disponible" { (Get-Command git -ErrorAction Stop) }
Test-Step "dvc disponible" { (Get-Command dvc -ErrorAction Stop) }
Test-Step "dvc supporte S3 (dvc-s3)" { (dvc doctor 2>&1 | Out-String) -match "s3 \(" }
# Environnement virtuel hors OneDrive (sinon ~2 Go de paquets seraient synchronisés)
$venv = if ($env:SA_VENV) { $env:SA_VENV } else { "$env:USERPROFILE\.venvs\smart-aviation" }
$python = "$venv\Scripts\python.exe"
Test-Step "environnement virtuel present ($venv)" { Test-Path $python }
Test-Step "environnement virtuel hors de OneDrive" { $venv -notmatch "OneDrive" }
Test-Step "Python 3.11 ou 3.12 dans l'environnement (TensorFlow 2.16 ne supporte pas 3.13+)" {
    (& $python --version 2>&1) -match "^Python 3\.1[12]\."
}
Test-Step "pip check : aucune dependance cassee" {
    & $python -m pip check *> $null
    $LASTEXITCODE -eq 0
}
Test-Step "paquets du projet importables (pyspark, delta, kafka, mlflow, tensorflow, pandas...)" {
    & $python -c "import pyspark, delta, kafka, mlflow, mlflow.store.db.utils, boto3, dvc, fastapi, pandas, pyarrow, sklearn, tensorflow, pandera, great_expectations, evidently, timezonefinder" *> $null
    $LASTEXITCODE -eq 0
}

# ------------------------------------------------------------
Write-Host "`n2. Structure des dossiers" -ForegroundColor Cyan
$dirs = "dags", "src/ingestion/historical", "src/processing", "src/ml", "src/api", "src/monitoring",
        "data/raw/bts", "data/raw/weather", "data/raw/opensky", "data/reference",
        "models", "reports", "tests/unit", "tests/integration", "tests/e2e", ".github/workflows", "scripts"
foreach ($d in $dirs) { Test-Step "dossier $d" { Test-Path $d -PathType Container } }

$pkgs = "src", "src/ingestion", "src/ingestion/historical", "src/processing", "src/ml", "src/api",
        "src/monitoring", "tests", "tests/unit", "tests/integration", "tests/e2e"
Test-Step "__init__.py dans les $($pkgs.Count) packages Python" {
    @($pkgs | Where-Object { -not (Test-Path "$_/__init__.py") }).Count -eq 0
}
Test-Step "packages importables (import src.ingestion.historical)" {
    & $python -c "import src.ingestion.historical, src.processing, src.ml, src.api, src.monitoring" 2>$null
    $LASTEXITCODE -eq 0
}

# ------------------------------------------------------------
Write-Host "`n3. Depot Git" -ForegroundColor Cyan
Test-Step "depot Git initialise" { (git rev-parse --is-inside-work-tree 2>$null) -eq "true" }
Test-Step "au moins un commit" { [int](git rev-list --count HEAD 2>$null) -ge 1 }
Test-Step "arbre de travail propre (rien d'oublie dans un commit)" { -not (git status --porcelain) }

# ------------------------------------------------------------
Write-Host "`n4. Regles .gitignore" -ForegroundColor Cyan
$ignored = ".env", "data/raw/bts/x.csv", "data/raw/weather/x.parquet", "data/raw/opensky/x.json",
           "data/reference/airports.csv", "data/x.csv", "models/m.pkl", "models/m.h5",
           "src/__pycache__/x.pyc", ".dvc/config.local", "mlruns/0/meta.yaml", "reports/drift.html"
foreach ($p in $ignored) { Test-Step "ignore : $p" { Test-Ignored $p } }

$kept = "data/raw/bts.dvc", "data/raw/weather.dvc", "data/reference.dvc", "data/raw/.gitignore",
        "dvc.yaml", "dvc.lock", "requirements.txt", "src/ml/train.py", ".dvc/config"
foreach ($p in $kept) { Test-Step "suivi par Git : $p" { -not (Test-Ignored $p) } }

# ------------------------------------------------------------
Write-Host "`n5. Configuration DVC" -ForegroundColor Cyan
Test-Step "DVC initialise (.dvc/config)" { Test-Path ".dvc/config" }
Test-Step "remote par defaut = minio" { (dvc remote default 2>$null) -eq "minio" }
Test-Step "remote minio -> s3://dvc-store/" { (dvc remote list 2>$null | Out-String) -match "minio\s+s3://dvc-store/?" }
Test-Step "endpoint MinIO = http://localhost:9000" { (dvc config remote.minio.endpointurl 2>$null) -eq "http://localhost:9000" }
Test-Step "identifiants dans .dvc/config.local" { (Get-Content ".dvc/config.local" -Raw) -match "access_key_id" }
Test-Step "aucun identifiant dans .dvc/config (commite)" { (Get-Content ".dvc/config" -Raw) -notmatch "access_key|secret" }

# ------------------------------------------------------------
Write-Host "`n6. Secrets" -ForegroundColor Cyan
Test-Step ".env non suivi par Git" { -not (git ls-files .env) }
Test-Step ".dvc/config.local non suivi par Git" { -not (git ls-files .dvc/config.local) }
Test-Step "aucun mot de passe dans les fichiers commites" {
    -not (git grep -n -I -E "minioadmin123|aviation_pass|redis_pass|secret_access_key *= *[^ ]" HEAD -- . ":(exclude)scripts/test-phase0.ps1" 2>$null)
}
Test-Step ".env contient les cles attendues" {
    $envTxt = Get-Content ".env" -Raw
    ($envTxt -match "AIRLABS_API_KEY=") -and ($envTxt -match "OPENSKY_CLIENT_ID=") -and ($envTxt -match "OPENSKY_CLIENT_SECRET=")
}

# ------------------------------------------------------------
Write-Host "`n7. requirements.txt" -ForegroundColor Cyan
$reqs = Get-Content requirements.txt | ForEach-Object { $_.Trim() } | Where-Object { $_ -and -not $_.StartsWith("#") }
Test-Step "toutes les lignes en version exacte (nom==version)" {
    @($reqs | Where-Object { $_ -notmatch "^[A-Za-z0-9_.\-]+(\[[A-Za-z0-9_,\-]+\])?==[0-9][A-Za-z0-9.]*$" }).Count -eq 0
}
Test-Step "aucun paquet en double" {
    $names = $reqs | ForEach-Object { ($_ -split "==")[0].ToLower() }
    ($names | Select-Object -Unique).Count -eq $names.Count
}
Test-Step "apache-airflow absent (tourne dans Docker, pas sous Windows)" {
    -not ($reqs | Where-Object { $_ -match "^apache-airflow==" })
}
$need = "pyspark", "delta-spark", "kafka-python", "mlflow", "setuptools", "sqlalchemy", "dvc", "dvc-s3", "boto3", "botocore", "fastapi",
        "uvicorn", "pandas", "pyarrow", "scikit-learn", "tensorflow", "pandera", "great-expectations",
        "evidently", "requests", "timezonefinder", "pytest", "flake8", "bandit"
$have = $reqs | ForEach-Object { ($_ -split "==")[0].ToLower() }
foreach ($n in $need) { Test-Step "contient $n" { $have -contains $n } }

# ------------------------------------------------------------
Write-Host "`n8. Aller-retour DVC (copie temporaire, remote local)" -ForegroundColor Cyan
$tmp = Join-Path ([System.IO.Path]::GetTempPath()) ("sa-phase0-" + [guid]::NewGuid().ToString("N").Substring(0, 8))
$remote = "$tmp-remote"
try {
    git clone -q $root $tmp 2>$null
    Push-Location $tmp
    Test-Step "le clone ne contient pas les secrets (.env, config.local)" { -not (Test-Path ".env") -and -not (Test-Path ".dvc/config.local") }

    New-Item -ItemType Directory -Force $remote | Out-Null
    dvc remote add -q --local -d localtest $remote 2>$null
    dvc config --local core.analytics false 2>$null

    Test-Step "aucun fichier suivi par Git dans les dossiers geres par DVC" {
        -not (git ls-files data/raw/bts data/raw/weather data/raw/opensky data/raw/airlabs data/reference)
    }
    foreach ($d in "data/raw/bts", "data/sample") { New-Item -ItemType Directory -Force $d | Out-Null }

    $csv = "data/sample/airports_sample.csv"  # hors des dossiers suivis en entier par DVC
    "iata_code,ident,latitude_deg,longitude_deg`nCMN,GMMN,33.3675,-7.5899`nCDG,LFPG,49.0097,2.5479" |
        Set-Content $csv -Encoding utf8
    $hashBefore = (Get-FileHash $csv).Hash

    dvc add -q $csv 2>$null
    Test-Step "dvc add fichier : $csv.dvc cree" { Test-Path "$csv.dvc" }
    Test-Step "dvc add fichier : CSV ignore par Git, .dvc suivi" { (Test-Ignored $csv) -and -not (Test-Ignored "$csv.dvc") }

    dvc push -q 2>$null
    Test-Step "dvc push vers le remote" { $LASTEXITCODE -eq 0 -and (Get-ChildItem $remote -Recurse -File).Count -ge 1 }

    Remove-Item $csv -Force
    Remove-Item ".dvc/cache" -Recurse -Force -ErrorAction SilentlyContinue
    dvc pull -q 2>$null
    Test-Step "dvc pull restaure le fichier identique" { (Test-Path $csv) -and (Get-FileHash $csv).Hash -eq $hashBefore }

    # Commande du prompt Phase 2 : dvc add sur un dossier entier
    "FL_DATE,OP_CARRIER,ORIGIN,DEST,DEP_DELAY`n2024-01-15,AA,ORD,JFK,-4" | Set-Content "data/raw/bts/2024_01.csv" -Encoding utf8
    $out = dvc add data/raw/bts 2>&1 | Out-String
    Test-Step "dvc add dossier : data/raw/bts (commande du prompt Phase 2)" { $LASTEXITCODE -eq 0 -and (Test-Path "data/raw/bts.dvc") }
    if ($LASTEXITCODE -ne 0) { Write-Host "         dvc : $(($out -split "`n" | Where-Object { $_ -match 'ERROR' } | Select-Object -First 1).Trim())" -ForegroundColor DarkGray }
}
finally {
    Pop-Location
    Remove-Item $tmp, $remote -Recurse -Force -ErrorAction SilentlyContinue
}

# ------------------------------------------------------------
Write-Host "`n========================================"
$color = if ($script:fail -eq 0) { "Green" } else { "Red" }
Write-Host "  Resultat : $script:pass OK / $script:fail FAIL / $script:warn WARN" -ForegroundColor $color
Write-Host "========================================`n"
if ($script:fail -gt 0) { exit 1 }
