# ============================================================
#  Enregistre (ou met à jour) le connecteur Debezium PostgreSQL
#  Les ${VARIABLES} de src/ingestion/debezium_config.json sont
#  remplacées par les valeurs de .env : aucun mot de passe commité.
#  Usage : powershell -ExecutionPolicy Bypass -File scripts\register-debezium.ps1
# ============================================================
$root = Split-Path -Parent $PSScriptRoot
$cfg = @{}
Get-Content (Join-Path $root ".env") | Where-Object { $_ -match "^\s*([A-Z0-9_]+)=(.*)$" } | ForEach-Object { $cfg[$Matches[1]] = $Matches[2].Trim() }

$json = Get-Content (Join-Path $root "src\ingestion\debezium_config.json") -Raw
$json = [regex]::Replace($json, '\$\{([A-Z0-9_]+)\}', { param($m) $cfg[$m.Groups[1].Value] })
$conn = $json | ConvertFrom-Json

$url = "http://localhost:8083/connectors/$($conn.name)/config"
$body = $conn.config | ConvertTo-Json -Depth 5
$r = Invoke-RestMethod -Uri $url -Method Put -Body $body -ContentType "application/json"
Write-Host "Connecteur $($conn.name) enregistre ($($r.config.'table.include.list'))"
Start-Sleep -Seconds 5
$s = Invoke-RestMethod "http://localhost:8083/connectors/$($conn.name)/status"
Write-Host "Etat : connecteur $($s.connector.state), tache $($s.tasks[0].state)"
if ($s.tasks[0].state -ne "RUNNING") { Write-Host $s.tasks[0].trace; exit 1 }
