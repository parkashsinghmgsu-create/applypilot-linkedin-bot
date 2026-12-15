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

$Port = 8000
$EnvFile = Join-Path $Root ".env"
if (Test-Path $EnvFile) {
    $portLine = Get-Content $EnvFile | Where-Object { $_ -match '^\s*PORT\s*=\s*(\d+)' } | Select-Object -First 1
    if ($portLine -match '(\d+)') {
        $Port = [int]$Matches[1]
    }
}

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

function Clear-PortListener {
    param([int]$TargetPort)
    $conns = Get-NetTCPConnection -LocalPort $TargetPort -State Listen -ErrorAction SilentlyContinue
    foreach ($c in $conns) {
        $ownerPid = $c.OwningProcess
        if ($ownerPid -and $ownerPid -ne $PID) {
            $proc = Get-Process -Id $ownerPid -ErrorAction SilentlyContinue
            Write-WatchdogLog "Clearing stale listener on port $TargetPort (PID $ownerPid, Name=$($proc.ProcessName))..."
            Stop-Process -Id $ownerPid -Force -ErrorAction SilentlyContinue
            Start-Sleep -Milliseconds 500
        }
    }
}

Write-Host "Starting ApplyPilot 24/7 watchdog (PID $PID, port $Port) in $Root ..."
Write-Host "Open http://127.0.0.1:$Port in your browser. Press Ctrl+C (or run .\stop_24_7.ps1) to stop."

$BackoffSeconds = 5

while ($true) {
    Clear-PortListener -TargetPort $Port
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
