# run.ps1 — start Candor Bot: load token, pre-flight, run. Ctrl+C to stop.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

# 1) Token: use $env:DISCORD_TOKEN if set, else pull it from Bitwarden.
#    (Change 'candor-bot' below if your Bitwarden item is named differently.)
if (-not $env:DISCORD_TOKEN) {
    Write-Host "DISCORD_TOKEN not set - trying Bitwarden (item 'candor-bot')..." -ForegroundColor Cyan
    try { $env:DISCORD_TOKEN = (bw get password candor-bot) } catch { }
}
if (-not $env:DISCORD_TOKEN) {
    Write-Host 'No token. Set it:  $env:DISCORD_TOKEN = "your-token"' -ForegroundColor Red
    Write-Host "(or store it in Bitwarden as 'candor-bot' and run 'bw unlock' first)"
    exit 1
}

# 2) Pre-flight: config / wordlists / token / intents.
Write-Host "`nPre-flight check..." -ForegroundColor Cyan
python bot.py --check
if ($LASTEXITCODE -ne 0) {
    Write-Host "`nPre-flight reported errors above. Fix them, then re-run .\run.ps1" -ForegroundColor Yellow
    exit 1
}

# 3) Go. New DB tables auto-create on start, so no DB reset is needed to update.
Write-Host "`nStarting Candor Bot (Ctrl+C to stop)..." -ForegroundColor Green
python bot.py
