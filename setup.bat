@echo off
REM Tony - double-click launcher for Windows.
REM First run: creates a private Python environment, installs Tony, asks for an API key (optional).
REM Every run after: just starts Tony. Safe to double-click any time.
setlocal enabledelayedexpansion
cd /d "%~dp0"

echo ======================================
echo             Starting Tony
echo ======================================
echo.

REM 1. find Python 3
set "PY="
for %%C in (python py) do (
  if not defined PY (
    %%C -c "import sys; exit(0 if sys.version_info>=(3,10) else 1)" >nul 2>&1 && set "PY=%%C"
  )
)
if not defined PY (
  echo Python 3.10+ is not installed.
  echo Install it from https://www.python.org/downloads/ ^(tick "Add Python to PATH"^), then double-click this again.
  pause
  exit /b 1
)

REM 2. create the environment and install Tony on first run
if not exist ".venv\" (
  echo First-time setup - this takes a minute...
  %PY% -m venv .venv || (echo Couldn't create the environment. & pause & exit /b 1)
  ".venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
  echo Installing Tony and its dependencies...
  ".venv\Scripts\python.exe" -m pip install --quiet -e . || (echo Install failed ^(check your internet^). & pause & exit /b 1)
  echo Setup done.
  echo.
)

REM 3. load saved settings (API keys etc.)
set "ENVFILE=%USERPROFILE%\.jarvis\env"
if not exist "%USERPROFILE%\.jarvis\" mkdir "%USERPROFILE%\.jarvis"
if exist "%ENVFILE%" (
  for /f "usebackq tokens=1* delims==" %%A in ("%ENVFILE%") do set "%%A=%%B"
)

REM 4. first run with no model: offer to save a free Groq key
if not defined GROQ_API_KEY if not defined GEMINI_API_KEY (
  where ollama >nul 2>&1 || (
    echo Tony needs an AI model. The quickest is a free Groq key ^(https://console.groq.com/keys^).
    set /p KEY="Paste a Groq API key (or press Enter to skip): "
    if not "!KEY!"=="" (
      echo GROQ_API_KEY=!KEY!>> "%ENVFILE%"
      set "GROQ_API_KEY=!KEY!"
      echo Saved. ^(Stored in %ENVFILE%^)
    )
    echo.
  )
)

REM 5. go
".venv\Scripts\python.exe" -m jarvis
pause
