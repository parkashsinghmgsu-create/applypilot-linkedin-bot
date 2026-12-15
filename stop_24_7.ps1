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
    Where-Object { $_.CommandLine -like "*$Root*run.py*" } |
    ForEach-Object {
        Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
        Write-Host "Stopped ApplyPilot server (PID $($_.ProcessId))."
    }
