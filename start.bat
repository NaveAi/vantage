@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul

echo Vantage - starting
echo Vantage - מפעיל
echo.

where python >nul 2>&1
if errorlevel 1 (
  echo Python was not found. Install Python 3.12 and try again.
  echo לא נמצא Python. התקינו Python 3.12 ונסו שוב.
  goto :fail
)

if not exist ".venv\Scripts\python.exe" (
  echo Creating virtual environment...
  echo יוצר סביבה וירטואלית...
  python -m venv .venv
  if errorlevel 1 goto :fail
)

echo Installing Python dependencies...
echo מתקין תלויות...
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto :fail
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :fail

echo.
echo Open http://localhost:8080
echo פתחו את http://localhost:8080
echo.
".venv\Scripts\python.exe" -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8080
if errorlevel 1 goto :fail
goto :eof

:fail
echo.
echo Startup failed. The window stays open so you can read the error.
echo ההפעלה נכשלה. החלון נשאר פתוח כדי שאפשר יהיה לקרוא את השגיאה.
pause
exit /b 1
