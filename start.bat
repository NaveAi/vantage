@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo [1/6] Looking for Python 3.11+ ...
set "PY="
where py >nul 2>&1 && py -3 -c "import sys; raise SystemExit(0 if sys.version_info>=(3,11) else 1)" >nul 2>&1 && set "PY=py -3"
if not defined PY (
  where python >nul 2>&1 && python -c "import sys; raise SystemExit(0 if sys.version_info>=(3,11) else 1)" >nul 2>&1 && set "PY=python"
)
if not defined PY (
  where python3 >nul 2>&1 && python3 -c "import sys; raise SystemExit(0 if sys.version_info>=(3,11) else 1)" >nul 2>&1 && set "PY=python3"
)
if not defined PY (
  echo ERROR: Python 3.11+ was not found. Install Python 3.12 from python.org and try again.
  pause
  exit /b 1
)
echo     Using %PY%

echo [2/6] Creating the virtual environment ...
if not exist "%~dp0.venv\Scripts\python.exe" (
  %PY% -m venv "%~dp0.venv"
  if errorlevel 1 goto :fail
)
set "VENV_PY=%~dp0.venv\Scripts\python.exe"

echo [3/6] Installing dependencies from requirements.txt ...
"%VENV_PY%" -m pip install --upgrade pip
if errorlevel 1 goto :fail
"%VENV_PY%" -m pip install -r "%~dp0requirements.txt"
if errorlevel 1 goto :fail
"%VENV_PY%" -c "import fastapi,uvicorn,httpx,bs4,PIL,pypdf,dns,multipart,ddgs"
if errorlevel 1 (
  echo ERROR: A required package did not import. See the pip output above.
  goto :fail
)

echo [4/6] Starting Vantage at http://localhost:8080
if not exist "%~dp0data" mkdir "%~dp0data"
set "VANTAGE_DATA=%~dp0data"
start "Vantage" /D "%~dp0" /b "%VENV_PY%" -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8080 > "%~dp0data\vantage-server.log" 2>&1

echo [5/6] Waiting for /api/health ...
set /a TRIES=0
:health
set /a TRIES+=1
if %TRIES% GTR 40 (
  echo ERROR: http://localhost:8080/api/health did not respond.
  echo ----- server log -----
  type "%~dp0data\vantage-server.log"
  goto :fail
)
"%VENV_PY%" -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=2).read()" >nul 2>&1
if errorlevel 1 (
  timeout /t 1 >nul
  goto :health
)

echo [6/6] Opening http://localhost:8080
start "" "http://localhost:8080"
echo.
echo Vantage is running at http://localhost:8080
echo Leave this window open. Close it to stop the server.
echo.
:hold
timeout /t 3 >nul
goto :hold

:fail
echo.
echo Startup failed. This window stays open so you can read the error.
pause
exit /b 1
