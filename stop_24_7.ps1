$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$PidFile = Join-Path $Root "data\watchdog.pid"

if (Test-Path $PidFile) {
    $watchdogPid = (Get-Content $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1).Trim()
    if ($watchdogPid -match '^\d+$') {
        Stop-Process -Id ([int]$watchdogPid) -Force -ErrorAction SilentlyContinue
        Write-Host "Stopped ApplyPilot watchdog (PID $watchdogPid)."
    }
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
}

Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like "*$Root*run.py*" -or $_.CommandLine -like "*uvicorn*app.main:app*" } |
    ForEach-Object {
        Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
        Write-Host "Stopped ApplyPilot server (PID $($_.ProcessId))."
    }

Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue |
    ForEach-Object {
        Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue
        Write-Host "Cleared port 8000 listener (PID $($_.OwningProcess))."
    }
