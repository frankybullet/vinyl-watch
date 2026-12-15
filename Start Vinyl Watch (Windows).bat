@echo off
REM Double-click to start Vinyl Watch. Leave the window open while you use it.
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (
  echo Python 3 is not installed. Get it from https://www.python.org/downloads/
  echo During install, tick "Add python.exe to PATH". Then try again.
  pause
  exit /b 1
)
if not exist .venv (
  echo First start: installing what Vinyl Watch needs - takes a minute...
  py -3 -m venv .venv || (pause & exit /b 1)
)
.venv\Scripts\pip install -q -r requirements.txt || (pause & exit /b 1)
.venv\Scripts\python app.py
pause
