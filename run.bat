@echo off
REM Runs Talking-Agents. Keeps Windows awake while it runs.
REM   run.bat                  -> dashboard UI  (python main.py ui)
REM   run.bat run --mute       -> any main.py command and flags
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo [ERROR] Run install.bat first.
  exit /b 1
)
set PYTHONUTF8=1
if "%~1"=="" (
  ".venv\Scripts\python.exe" main.py ui
) else (
  ".venv\Scripts\python.exe" main.py %*
)
exit /b %errorlevel%
