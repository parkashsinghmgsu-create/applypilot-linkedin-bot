$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

$PythonExe = Join-Path $Root ".venv\Scripts\python.exe"
$LogDir = Join-Path $Root "data"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$WatchdogLog = Join-Path $LogDir "watchdog.log"

Write-Host "Starting ApplyPilot 24/7 watchdog in $Root ..."
Write-Host "Open http://127.0.0.1:8000 in your browser. Press Ctrl+C to stop."

while ($true) {
    $ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    Add-Content -Path $WatchdogLog -Value "[$ts] Launching ApplyPilot server..."
    & $PythonExe (Join-Path $Root "run.py")
    $code = $LASTEXITCODE
    $tsEnd = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    Add-Content -Path $WatchdogLog -Value "[$tsEnd] Server exited with code $code. Restarting in 5s..."
    Write-Warning "Server exited with code $code. Restarting in 5 seconds..."
    Start-Sleep -Seconds 5
}
