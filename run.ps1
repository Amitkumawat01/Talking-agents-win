# Runs Talking-Agents from PowerShell. Keeps Windows awake while it runs.
#   .\run.ps1                 -> dashboard UI  (python main.py ui)
#   .\run.ps1 run --mute      -> any main.py command and flags
$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot
$py = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { Write-Error "Run install.bat first."; exit 1 }
$env:PYTHONUTF8 = "1"
if ($args.Count -eq 0) { & $py main.py ui } else { & $py main.py @args }
exit $LASTEXITCODE
