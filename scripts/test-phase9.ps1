# ============================================================
#  Smart Aviation — Tests de la Phase 9 (site web React + Nginx)
#  Vérifie : fichiers, tests et build du frontend, tests Python des endpoints du site, conteneur Nginx (pages SPA,
#  proxy /api, WebSocket /ws), prédiction expliquée, tableau de bord, compagnies, administration protégée par jeton,
#  intégration de Grafana.
#  Prérequis : docker compose up -d (services api, web, grafana, postgres, airflow)
#  Usage : powershell -ExecutionPolicy Bypass -File scripts\test-phase9.ps1
# ============================================================

$ErrorActionPreference = "Continue"
$script:pass = 0
$script:fail = 0
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$py = Join-Path $env:USERPROFILE ".venvs\smart-aviation\Scripts\python.exe"
$web = "http://localhost:8085"

function Test-Step([string]$name, [scriptblock]$check) {
    try { $ok = & $check } catch { $ok = $false }
    if ($ok) { Write-Host "  [OK]   $name" -ForegroundColor Green; $script:pass++ }
    else     { Write-Host "  [FAIL] $name" -ForegroundColor Red;   $script:fail++ }
}
function Get-Json([string]$path, [hashtable]$headers = @{}) {
    Invoke-RestMethod -Uri "$web$path" -Headers $headers -TimeoutSec 60
}
function Get-Status([string]$path, [hashtable]$headers = @{}) {
    try { (Invoke-WebRequest -Uri "$web$path" -Headers $headers -UseBasicParsing -TimeoutSec 30).StatusCode }
    catch { [int]$_.Exception.Response.StatusCode }
}

# Jeton d'administration lu dans .env (jamais affiché)
$token = ""
if (Test-Path .env) {
    $line = Get-Content .env | Where-Object { $_ -match '^ADMIN_TOKEN=' } | Select-Object -First 1
    if ($line) { $token = $line.Substring(12).Trim() }
}

Write-Host "`n1. Fichiers de la Phase 9" -ForegroundColor Cyan
foreach ($f in @("web\package.json","web\package-lock.json","web\vite.config.ts","web\Dockerfile","web\nginx.conf",
                 "web\src\App.tsx","web\src\pages\Dashboard.tsx","web\src\pages\Flight.tsx","web\src\pages\Chatbot.tsx",
                 "web\src\pages\AdminMonitoring.tsx","src\api\web.py","src\api\explain.py",
                 "src\orchestration\airflow_client.py","tests\unit\test_web.py","src\api\booking.py","tests\unit\test_booking.py","web\src\pages\Home.tsx","web\src\components\PlaneHero.tsx","src\api\notifier.py","src\ingestion\upcoming_bookings.py","tests\unit\test_notifier.py","src\api\auth.py","web\src\lib\auth.tsx","web\src\pages\Login.tsx","web\src\pages\Account.tsx","tests\unit\test_auth.py")) {
    Test-Step $f { Test-Path (Join-Path $root $f) }
}
Test-Step "ADMIN_TOKEN documenté dans .env.example et défini dans .env" {
    (Select-String -Path .env.example -Pattern '^ADMIN_TOKEN=' -Quiet) -and $token.Length -ge 16 }
Test-Step "node_modules et dist ignorés par git" {
    (git check-ignore web/node_modules 2>$null) -ne $null -and (git check-ignore web/dist 2>$null) -ne $null }

Write-Host "`n2. Frontend (vitest, TypeScript, build Vite)" -ForegroundColor Cyan
Push-Location web
if (-not (Test-Path node_modules)) { npm ci --no-audit --no-fund 2>$null | Out-Null }
Test-Step "Tests vitest (jauge, formats, historique du chat)" { npx vitest run 2>$null | Out-Null; $LASTEXITCODE -eq 0 }
Test-Step "TypeScript strict sans erreur (tsc -b)" { npx tsc -b 2>$null | Out-Null; $LASTEXITCODE -eq 0 }
Test-Step "Build de production (vite build)" { npx vite build 2>$null | Out-Null; $LASTEXITCODE -eq 0 -and (Test-Path dist\index.html) }
Pop-Location

Write-Host "`n3. Backend (tests Python)" -ForegroundColor Cyan
Test-Step "tests/unit/test_web.py + test_booking.py (explication, admin, réservation)" {
    & $py -m pytest tests/unit/test_web.py tests/unit/test_booking.py tests/unit/test_notifier.py tests/unit/test_auth.py -q -p no:cacheprovider 2>$null | Out-Null; $LASTEXITCODE -eq 0 }
Test-Step "flake8 (130 car.)" {
    & $py -m flake8 src tests dags scripts --max-line-length=130 2>$null | Out-Null; $LASTEXITCODE -eq 0 }

Write-Host "`n4. Conteneur Nginx (sa-web, port 8085)" -ForegroundColor Cyan
Test-Step "Conteneur sa-web en marche" { (docker inspect -f "{{.State.Running}}" sa-web 2>$null) -eq "true" }
Test-Step "Santé Nginx (/healthz)" { (Get-Status "/healthz") -eq 200 }
foreach ($p in @("/", "/dashboard", "/flight/AT700", "/chatbot", "/admin/monitoring")) {
    Test-Step "Route SPA $p servie (index.html)" {
        $r = Invoke-WebRequest -Uri "$web$p" -UseBasicParsing -TimeoutSec 30
        $r.StatusCode -eq 200 -and $r.Content -match '<div id="root">' }
}
Test-Step "Proxy /api -> FastAPI (/api/health)" { (Get-Json "/api/health").status -ne $null }
Test-Step "En-têtes de sécurité (nosniff, SAMEORIGIN)" {
    $h = (Invoke-WebRequest -Uri "$web/dashboard" -UseBasicParsing).Headers
    $h["X-Content-Type-Options"] -eq "nosniff" -and $h["X-Frame-Options"] -eq "SAMEORIGIN" }

Write-Host "`n5. Pages : données servies par l'API" -ForegroundColor Cyan
$cfg = Get-Json "/api/web/config"
Test-Step "/web/config : Grafana et administration activée" { $cfg.grafana_dashboard -eq "/d/smart-aviation-ml" -and $cfg.admin_enabled }
$body = '{"flight_iata":"AT700"}'
$pred = Invoke-RestMethod -Uri "$web/api/predict/delay?explain=true" -Method Post -Body $body -ContentType "application/json" -TimeoutSec 120
Test-Step "Fiche vol : probabilité entre 0 et 1" { $pred.probability -ge 0 -and $pred.probability -le 1 }
Test-Step "Fiche vol : explication (1 à 6 variables, libellés français)" {
    $n = @($pred.explanation).Count; $n -ge 1 -and $n -le 6 -and $pred.explanation[0].label -and $pred.explanation[0].effect -ne $null }
$routes = $null
for ($i = 0; $i -lt 40; $i++) {
    $routes = Get-Json "/api/dashboard/routes"
    if (@($routes.routes).Count -gt 0) { break }
    Start-Sleep -Seconds 3
}
Test-Step "Carte : routes prédites avec coordonnées et statut" {
    $r = @($routes.routes)
    $r.Count -gt 0 -and $r[0].dep_lat -ne $null -and $r[0].status -in @("retard_prevu", "a_l_heure_prevu", "inconnu") }
$summary = Get-Json "/api/dashboard/summary"
Test-Step "Compteurs du tableau de bord" { $summary.type -eq "snapshot" -and $summary.counts.vols_du_jour -ge 0 -and
    ($summary.synthetic_schedule -eq ($summary.live.source -ne "airlabs")) }   # simulé <=> pas de relevé AirLabs récent
$air = Get-Json "/api/dashboard/airlines"
Test-Step "Taux de retard par compagnie (noms, taux entre 0 et 1)" {
    $a = @($air.airlines); $a.Count -ge 5 -and $a[0].name -and $a[0].delay_rate -ge 0 -and $a[0].delay_rate -le 1 }
Test-Step "WebSocket /ws via Nginx : instantané reçu" {
    $ws = New-Object System.Net.WebSockets.ClientWebSocket
    $cts = New-Object System.Threading.CancellationTokenSource 20000
    $ws.ConnectAsync([Uri]"ws://localhost:8085/ws", $cts.Token).Wait()
    $buf = New-Object byte[] 262144
    $seg = New-Object System.ArraySegment[byte] -ArgumentList @(,$buf)
    $text = ""
    do {
        $res = $ws.ReceiveAsync($seg, $cts.Token).Result
        $text += [Text.Encoding]::UTF8.GetString($buf, 0, $res.Count)
    } until ($res.EndOfMessage)
    $ws.Dispose()
    ($text | ConvertFrom-Json).type -eq "snapshot" }

$dests = Get-Json "/api/booking/destinations"
Test-Step "Accueil : 39 destinations au départ de CMN" { $dests.hub -eq "CMN" -and @($dests.destinations).Count -eq 39 }
$tomorrow = (Get-Date).AddDays(1).ToString("yyyy-MM-dd")
$homeOffers = Get-Json "/api/booking/offers?dest=CDG&date=$tomorrow"
Test-Step "Accueil : recherche de vols (prix, risque, message de réservation)" {
    @($homeOffers.offers).Count -ge 1 -and $homeOffers.offers[0].price_mad -gt 0 -and $homeOffers.offers[0].book_message -match 'AT|AF' }
Test-Step "Accueil : destination non desservie -> 404" { (Get-Status "/api/booking/offers?dest=XXX") -eq 404 }

function Send-Chat([string]$text) {
    $bytes = [Text.Encoding]::UTF8.GetBytes((@{ user_id = 1; message = $text } | ConvertTo-Json -Compress))
    # PowerShell 5.1 décode en Latin-1 une réponse JSON sans charset : on relit les octets en UTF-8
    $resp = Invoke-WebRequest -Uri "$web/api/chat" -Method Post -Body $bytes -ContentType "application/json; charset=utf-8" `
        -UseBasicParsing -TimeoutSec 200
    [Text.Encoding]::UTF8.GetString($resp.RawContentStream.ToArray()) | ConvertFrom-Json
}
$offer = Send-Chat "Je veux un billet pour Paris demain"
Test-Step "Assistant : demande de billet -> vols proposés (prix, risque)" {
    $offer.model -eq "reservation" -and @($offer.offers).Count -ge 1 -and $offer.offers[0].price_mad -gt 0 }
$booked = $null
$cancelled = $null
if (@($offer.offers).Count -ge 1) { $booked = Send-Chat $offer.offers[0].book_message }
Test-Step "Assistant : réservation confirmée (référence, siège)" {
    $booked.booking.reference -match '^SA-\d{6}$' -and $booked.booking.seat }
if ($booked.booking.reference) { $cancelled = Send-Chat "annuler ma réservation $($booked.booking.reference)" }
Test-Step "Assistant : annulation de la réservation de test" { $cancelled.booking.cancelled -eq $true }
Test-Step "Assistant : question de bagages toujours traitée par le RAG" {
    $r = Send-Chat "Ma valise est arrivée abîmée, que faire ?"; $r.model -ne "reservation" -and $r.response.Length -gt 20 }

Write-Host "`n6. Administration" -ForegroundColor Cyan
Test-Step "Sans jeton : 401" { (Get-Status "/api/admin/check") -eq 401 }
Test-Step "Mauvais jeton : 401" { (Get-Status "/api/admin/check" @{ "X-Admin-Token" = "mauvais" }) -eq 401 }
Test-Step "Bon jeton : 200" { (Get-Status "/api/admin/check" @{ "X-Admin-Token" = $token }) -eq 200 }
$mon = Get-Json "/api/admin/monitoring" @{ "X-Admin-Token" = $token }
Test-Step "Supervision : AUC, dérive et AUC journalière" {
    $mon.auc -gt 0 -and $mon.drift_score -ne $null -and @($mon.daily_auc).Count -ge 1 }
Test-Step "Réentraînement sans jeton refusé" {
    try { Invoke-RestMethod -Uri "$web/api/admin/trigger-retrain" -Method Post -Body '{}' -ContentType "application/json" | Out-Null; $false }
    catch { [int]$_.Exception.Response.StatusCode -eq 401 } }
Test-Step "Suivi d'un run inexistant : 404" {
    (Get-Status "/api/admin/retrain/run_inexistant" @{ "X-Admin-Token" = $token }) -eq 404 }
$cube = Get-Json "/api/analytics/cube?dims=compagnie,meteo_depart&limit=5"
Test-Step "Cube Spark SQL : tranche compagnie x météo (taux entre 0 et 1)" {
    $r = @($cube.rows); $r.Count -gt 0 -and $r[0].compagnie -and $r[0].meteo_depart -and $r[0].taux_retard -le 1 }
Test-Step "Cube : dimension inconnue refusée (422)" { (Get-Status "/api/analytics/cube?dims=pays") -eq 422 }
$quality = Get-Json "/api/quality"
Test-Step "Great Expectations : validations de Silver publiées et conformes en sortie" {
    @($quality.validations).Count -ge 2 -and $quality.all_passed }
$catalog = Get-Json "/api/catalog"
Test-Step "Catalogue : Bronze, Silver, Gold catalogués avec lignage et métadonnées techniques" {
    $layers = @($catalog.datasets | ForEach-Object { $_.layer } | Sort-Object -Unique)
    ("bronze" -in $layers) -and ("silver" -in $layers) -and ("gold" -in $layers) -and @($catalog.lineage).Count -gt 10 -and
    $catalog.technical_scan_at }
Test-Step "RGPD : export et effacement réservés au titulaire du compte (401)" {
    (Get-Status "/api/me/data-export") -eq 401 }
Test-Step "RGPD : registre réservé à l'administrateur (401 sans jeton)" { (Get-Status "/api/admin/rgpd") -eq 401 }
Test-Step "Pages Analyse et Gouvernance servies" {
    (Invoke-WebRequest -UseBasicParsing "$web/analyse").StatusCode -eq 200 -and (Invoke-WebRequest -UseBasicParsing "$web/gouvernance").StatusCode -eq 200 }
$live = Get-Json "/api/live/status"
Test-Step "Vols réels : source annoncée (AirLabs ou simulation) et quota suivi" {
    $live.source -in @("airlabs", "simulation") -and $live.quota.limit -gt 0 -and ($live.quota.used -le $live.quota.limit) }
Test-Step "Vols réels : relevé forcé refusé sans jeton" {
    try { Invoke-RestMethod -Uri "$web/api/admin/live-sync" -Method Post | Out-Null; $false }
    catch { [int]$_.Exception.Response.StatusCode -eq 401 } }
Test-Step "Notifications : envoi refusé sans jeton" {
    try { Invoke-RestMethod -Uri "$web/api/admin/notify-delays" -Method Post | Out-Null; $false }
    catch { [int]$_.Exception.Response.StatusCode -eq 401 } }
docker exec sa-api python -m src.ingestion.upcoming_bookings 2>$null | Out-Null
$notif = Invoke-RestMethod -Uri "$web/api/admin/notify-delays" -Method Post -Headers @{ "X-Admin-Token" = $token } -TimeoutSec 300
Test-Step "Notifications : clients avec un vol dans les 72 h examinés" { $notif.reservations -ge 1 -and $notif.flights -ge 1 }
$again = Invoke-RestMethod -Uri "$web/api/admin/notify-delays" -Method Post -Headers @{ "X-Admin-Token" = $token } -TimeoutSec 300
Test-Step "Notifications : pas de doublon au second envoi" { $again.created -eq 0 }
$mine = Get-Json "/api/passengers/1/notifications"
Test-Step "Notifications : le passager 1 a reçu le risque de son vol" {
    @($mine.notifications).Count -ge 1 -and $mine.notifications[0].niveau -in @("faible", "modere", "eleve") }
# ---- comptes clients (compte de test créé puis supprimé)
function Send-Auth([string]$method, [string]$path, $body, $session) {
    $bytes = $null   # (pas de « $bytes = if … » : PowerShell déroulerait le tableau d'octets)
    if ($null -ne $body) { $bytes = [Text.Encoding]::UTF8.GetBytes(($body | ConvertTo-Json -Compress -Depth 4)) }
    $resp = Invoke-WebRequest -Uri "$web/api$path" -Method $method -Body $bytes -ContentType "application/json; charset=utf-8" `
        -WebSession $session -UseBasicParsing -TimeoutSec 200
    [Text.Encoding]::UTF8.GetString($resp.RawContentStream.ToArray()) | ConvertFrom-Json
}
$mail = "phase9.$([guid]::NewGuid().ToString('N').Substring(0, 8))@exemple.test"
$pw = "Ph9" + [guid]::NewGuid().ToString("N").Substring(0, 10) + "7"
$s1 = New-Object Microsoft.PowerShell.Commands.WebRequestSession
$acc = Send-Auth Post "/auth/register" @{ prenom = "Test"; nom = "Phase9"; email = $mail; password = $pw } $s1
Test-Step "Comptes : inscription et session ouverte" { $acc.id -gt 0 -and (Send-Auth Get "/auth/me" $null $s1).email -eq $mail }
Test-Step "Comptes : e-mail déjà inscrit refusé (409)" {
    try { Send-Auth Post "/auth/register" @{ prenom = "X"; nom = "Y"; email = $mail; password = $pw } (New-Object Microsoft.PowerShell.Commands.WebRequestSession) | Out-Null; $false }
    catch { [int]$_.Exception.Response.StatusCode -eq 409 } }
Test-Step "Comptes : mauvais mot de passe refusé (401)" {
    try { Send-Auth Post "/auth/login" @{ email = $mail; password = "mauvais12345" } (New-Object Microsoft.PowerShell.Commands.WebRequestSession) | Out-Null; $false }
    catch { [int]$_.Exception.Response.StatusCode -eq 401 } }
$prefs = Send-Auth Put "/me/profile" @{ preferences = @{ classe = "BUSINESS"; siege = "couloir" } } $s1
Test-Step "Comptes : préférences enregistrées" { $prefs.preferences.classe -eq "BUSINESS" -and $prefs.preferences.siege -eq "couloir" }
$offer = (Send-Auth Post "/chat" @{ message = "Je veux un billet pour Lisbonne" } $s1).offers[0]
$booked = Send-Auth Post "/chat" @{ message = $offer.book_message } $s1
Test-Step "Comptes : l'assistant réserve avec les préférences (affaires, couloir)" {
    $booked.booking.classe -eq "BUSINESS" -and $booked.booking.seat -match "[CD]$" }
Test-Step "Comptes : « Mes réservations » dans l'assistant" {
    (Send-Auth Post "/chat" @{ message = "Mes réservations" } $s1).response -match [regex]::Escape($booked.booking.reference) }
Test-Step "Comptes : conversation gardée sur le serveur (avec les offres)" {
    $c = (Send-Auth Get "/me/conversation" $null $s1).messages; $c.Count -ge 6 -and $c[1].offers.Count -ge 1 }
Test-Step "Comptes : réservation visible dans Mon espace" {
    @((Send-Auth Get "/me/reservations" $null $s1).reservations | Where-Object { $_.reference -eq $booked.booking.reference }).Count -eq 1 }
Test-Step "Comptes : un visiteur ne lit pas les notifications d'un client (401)" {
    (Get-Status "/api/passengers/$($acc.id)/notifications") -eq 401 }
Test-Step "Comptes : un visiteur ne parle pas au nom d'un client (401)" {
    try { Send-Auth Post "/chat" @{ user_id = $acc.id; message = "bonjour" } (New-Object Microsoft.PowerShell.Commands.WebRequestSession) | Out-Null; $false }
    catch { [int]$_.Exception.Response.StatusCode -eq 401 } }
Send-Auth Post "/auth/logout" @{} $s1 | Out-Null
Test-Step "Comptes : déconnexion" { (Get-Status "/api/auth/me") -eq 401 -and $(try { Send-Auth Get "/auth/me" $null $s1 | Out-Null; $false } catch { $true }) }
"DELETE FROM sessions WHERE passager_id = $($acc.id); DELETE FROM comptes WHERE passager_id = $($acc.id); DELETE FROM conversations WHERE user_id = $($acc.id); DELETE FROM notifications WHERE passager_id = $($acc.id); DELETE FROM reservations WHERE passager_id = $($acc.id); DELETE FROM passagers WHERE id = $($acc.id);" | docker exec -i sa-postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -q' 2>$null | Out-Null

Test-Step "Grafana autorise l'intégration en iframe" {
    (docker inspect -f "{{range .Config.Env}}{{println .}}{{end}}" sa-grafana) -match 'GF_SECURITY_ALLOW_EMBEDDING=true' }

Write-Host "`n========================================" -ForegroundColor Cyan
Write-Host ("  Phase 9 : {0} OK, {1} FAIL" -f $script:pass, $script:fail) -ForegroundColor $(if ($script:fail -eq 0) { "Green" } else { "Red" })
Write-Host "  Site : $web/dashboard" -ForegroundColor Cyan
Write-Host "========================================`n" -ForegroundColor Cyan
exit $script:fail
