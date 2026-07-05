# restart.ps1 — the "update" button: stop any running bot, then start it fresh
# with the current code. Run this after you (or I) change the code. No DB reset
# needed — new tables auto-create. Use it when you can't find the bot's window.
Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -match 'bot\.py' -and $_.CommandLine -notmatch '--check' } |
    ForEach-Object {
        Write-Host "Stopping running bot (PID $($_.ProcessId))..." -ForegroundColor Yellow
        Stop-Process -Id $_.ProcessId -Force
    }
Start-Sleep -Milliseconds 500
& "$PSScriptRoot\run.ps1"
