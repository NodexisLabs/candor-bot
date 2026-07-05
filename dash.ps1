# dash.ps1 — run the operator dashboard at http://127.0.0.1:8344. Ctrl+C to stop.
# Run it in its own terminal, alongside the bot. Loads the token (for the
# changelog publish button) the same way run.ps1 does.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
if (-not $env:DISCORD_TOKEN) {
    try { $env:DISCORD_TOKEN = (bw get password candor-bot) } catch { }
}
python -m candorbot.dashboard
