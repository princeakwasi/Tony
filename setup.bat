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

REM 1. find Python 3.10+ (prefer the official 'py' launcher over the Microsoft Store 'python' stub)
set "PY="
for %%C in (py python) do (
  if not defined PY (
    %%C -c "import sys; sys.exit(0 if sys.version_info>=(3,10) else 1)" >nul 2>&1 && set "PY=%%C"
  )
)
if not defined PY (
  echo Python 3.10 or newer is not installed.
  echo Install it from https://www.python.org/downloads/ ^(tick "Add Python to PATH"^), then double-click this again.
  pause
  exit /b 1
)

REM 2. set up on first run; a marker file means "fully installed" so a half-done install re-runs
set "READY=.venv\.tony_ready"
if not exist "%READY%" (
  echo First-time setup - this takes a minute...
  if not exist ".venv\" (
    %PY% -m venv .venv || (echo Could not create the environment. & pause & exit /b 1)
  )
  ".venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
  echo Installing Tony and its dependencies...
  ".venv\Scripts\python.exe" -m pip install --quiet -e . || (echo Install failed ^(check your internet^) - double-click again to retry. & pause & exit /b 1)
  echo done > "%READY%"
  echo Setup complete.
  echo.
)

REM 3. load saved settings (API keys etc.)
set "ENVFILE=%USERPROFILE%\.jarvis\env"
if not exist "%USERPROFILE%\.jarvis\" mkdir "%USERPROFILE%\.jarvis"

REM 3a. if the official env file is missing, adopt one you may have dropped next to
REM     setup.bat or on the Desktop (named env, env.txt or .env). Saves you hunting for the path.
if not exist "%ENVFILE%" (
  for %%F in ("%~dp0env" "%~dp0env.txt" "%~dp0.env" "%USERPROFILE%\Desktop\env" "%USERPROFILE%\Desktop\env.txt") do (
    if exist "%%~F" if not exist "%ENVFILE%" (
      copy /y "%%~F" "%ENVFILE%" >nul
      echo Imported your keys from "%%~F"
    )
  )
)

if exist "%ENVFILE%" (
  for /f "usebackq eol=# tokens=1* delims==" %%A in ("%ENVFILE%") do set "%%A=%%B"
)

REM 4. still no cloud model configured: offer to save a free key right here
if not defined GROQ_API_KEY if not defined GEMINI_API_KEY if not defined OPENROUTER_API_KEY (
  echo Tony has no AI model key yet.
  echo The quickest is a free Groq key: https://console.groq.com/keys
  set /p "KEY=Paste a Groq API key here and press Enter (or just Enter to skip): "
  if not "!KEY!"=="" (
    >>"%ENVFILE%" echo GROQ_API_KEY=!KEY!
    set "GROQ_API_KEY=!KEY!"
    echo Saved. Tony will use this from now on.
  )
  echo.
)

REM 5. start Tony in the browser dashboard (this window must stay open; it runs Tony).
REM    For the plain text console instead, use: -m jarvis   (and for your phone: -m jarvis --telegram)
echo Opening Tony in your browser...
".venv\Scripts\python.exe" -m jarvis dashboard
echo.
echo Tony has stopped. Close this window, or double-click setup.bat to start again.
pause
