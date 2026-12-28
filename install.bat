@echo off
REM One-time setup for Windows 11: creates .venv, installs dependencies, creates .env.
setlocal
cd /d "%~dp0"

set "PYLAUNCH="
where py >nul 2>nul && set "PYLAUNCH=py -3"
if not defined PYLAUNCH (
  where python >nul 2>nul && set "PYLAUNCH=python"
)
if not defined PYLAUNCH (
  echo [ERROR] Python not found. Install Python 3.12 from https://www.python.org/downloads/windows/
  echo         and tick "Add python.exe to PATH" in the installer.
  exit /b 1
)

%PYLAUNCH% -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)"
if errorlevel 1 (
  echo [ERROR] Python 3.10 or newer is required. Install Python 3.12 from python.org.
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo Creating virtual environment .venv ...
  %PYLAUNCH% -m venv .venv || exit /b 1
)

echo Installing dependencies ...
".venv\Scripts\python.exe" -m pip install --upgrade pip || exit /b 1
".venv\Scripts\python.exe" -m pip install -r requirements.txt || exit /b 1

if /i "%~1"=="--with-test-browser" (
  echo Installing Playwright Chromium for the automated tests ...
  ".venv\Scripts\python.exe" -m playwright install chromium || exit /b 1
)

if not exist ".env" (
  copy ".env.example" ".env" >nul
  echo Created .env - open it with:  notepad .env
)

echo.
echo Done. Next steps:
echo   1. notepad .env          (add your Gemini API keys and the Zencastr room URL)
echo   2. run.bat selftest      (checks the audio bridge with your Chrome)
echo   3. run.bat               (opens the dashboard UI)
endlocal
