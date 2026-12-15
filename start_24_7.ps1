$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

$PythonExe = Join-Path $Root ".venv\Scripts\python.exe"
$RunScript = Join-Path $Root "run.py"
$LogDir = Join-Path $Root "data"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$WatchdogLog = Join-Path $LogDir "watchdog.log"
$PidFile = Join-Path $LogDir "watchdog.pid"

Set-Content -Path $PidFile -Value $PID -Encoding ascii
$env:PYTHONUNBUFFERED = "1"

function Write-WatchdogLog {
    param([string]$Message)
    if (Test-Path $WatchdogLog) {
        $size = (Get-Item $WatchdogLog).Length
        if ($size -gt 5MB) {
            Move-Item -Path $WatchdogLog -Destination "$WatchdogLog.1" -Force
        }
    }
    $ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    Add-Content -Path $WatchdogLog -Value "[$ts] $Message"
}

Write-Host "Starting ApplyPilot 24/7 watchdog (PID $PID) in $Root ..."
Write-Host "Open http://127.0.0.1:8000 in your browser. Press Ctrl+C (or run .\stop_24_7.ps1) to stop."

$BackoffSeconds = 5

while ($true) {
    $startedAt = Get-Date
    Write-WatchdogLog "Launching ApplyPilot server..."
    $exitCode = 1
    try {
        & $PythonExe $RunScript
        if ($null -ne $LASTEXITCODE) {
            $exitCode = [int]$LASTEXITCODE
        } else {
            $exitCode = 0
        }
    } catch {
        Write-WatchdogLog "Watchdog caught exception: $_"
        $exitCode = 1
    }

    $uptimeSeconds = ((Get-Date) - $startedAt).TotalSeconds
    if ($uptimeSeconds -ge 60) {
        $BackoffSeconds = 5
    } else {
        $BackoffSeconds = [Math]::Min(60, $BackoffSeconds * 2)
    }

    Write-WatchdogLog "Server exited (code=$exitCode, uptime=${uptimeSeconds:N1}s). Auto-restarting in ${BackoffSeconds}s..."
    Write-Warning "Server exited with code $exitCode. Auto-restarting in ${BackoffSeconds}s..."
    Start-Sleep -Seconds $BackoffSeconds
}
