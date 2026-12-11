@echo off
REM Tony - double-click launcher for Windows.
REM First run: creates a private Python environment, installs Tony, puts a "Tony" icon on your Desktop,
REM and asks for an API key if you have none. Every run after: gets the latest updates and starts Tony.
REM Safe to double-click any time (if Tony is already running it just opens his page).
setlocal enabledelayedexpansion
cd /d "%~dp0"
if not defined TONY_BRANCH set "TONY_BRANCH=ccr-bc29123b-wqsgy6"
REM Started by Windows when you sign in (the 'Tony' entry in Startup apps): minimised, no browser tab, no questions.
if /i "%~1"=="/autostart" set "TONY_AUTOSTART=1"
if defined TONY_AUTOSTART set "TONY_NO_BROWSER=1"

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

REM    Just signed in: the Wi-Fi may still be connecting, so give it up to a minute or so before checking for updates.
if defined TONY_AUTOSTART if not defined TONY_UPDATED (
  for /l %%I in (1,1,20) do (
    curl -s -o nul --max-time 3 https://github.com >nul 2>&1 && goto :online
    timeout /t 2 /nobreak >nul
  )
)
:online

REM 2. get the latest updates, then restart with the updated launcher. This whole block is read by Windows
REM    before it runs, so an update that changes this file can't confuse the running copy.
if not defined TONY_UPDATED if exist ".git\" (
  where git >nul 2>&1 && (
    set "OLDHEAD="
    for /f %%H in ('git rev-parse HEAD 2^>nul') do set "OLDHEAD=%%H"
    git pull --ff-only --quiet origin %TONY_BRANCH% >nul 2>&1
    if errorlevel 1 (
      echo ^(Couldn't check for updates right now; starting the version you have.^)
    ) else (
      set "NEWHEAD="
      for /f %%H in ('git rev-parse HEAD 2^>nul') do set "NEWHEAD=%%H"
      if not "!OLDHEAD!"=="!NEWHEAD!" (
        echo Updated Tony to the latest version.
        git diff --name-only !OLDHEAD! !NEWHEAD! | findstr /x /c:"pyproject.toml" >nul && set "TONY_NEED_INSTALL=1"
        set "TONY_UPDATED=1"
        call "%~f0"
        exit /b !errorlevel!
      )
    )
  )
)

REM 3. install on first run (a marker file means "fully installed", so a half-done install re-runs),
REM    and again when an update changed Tony's dependencies
set "READY=.venv\.tony_ready"
set "DOINSTALL="
if not exist "%READY%" set "DOINSTALL=1"
if defined TONY_NEED_INSTALL set "DOINSTALL=1"
if defined DOINSTALL (
  if exist "%READY%" (echo Installing updated dependencies...) else (echo First-time setup - this takes a minute...)
  if not exist ".venv\" (
    %PY% -m venv .venv || (echo Could not create the environment. & pause & exit /b 1)
  )
  ".venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
  ".venv\Scripts\python.exe" -m pip install --quiet -e . || (echo Install failed ^(check your internet^) - double-click again to retry. & pause & exit /b 1)
  echo done> "%READY%"
  echo Setup complete.
  echo.
)
set "VPY=.venv\Scripts\python.exe"

REM 4. a "Tony" icon on the Desktop that runs this launcher (made once; finds the real Desktop, even inside OneDrive)
set "DESK="
for /f "usebackq delims=" %%D in (`powershell -NoProfile -Command "[Environment]::GetFolderPath('Desktop')"`) do set "DESK=%%D"
if defined DESK if not exist "!DESK!\Tony.lnk" (
  powershell -NoProfile -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut('!DESK!\Tony.lnk'); $s.TargetPath='%~f0'; $s.WorkingDirectory='%~dp0'; $s.Description='Start Tony'; $s.Save()" >nul 2>&1
  if exist "!DESK!\Tony.lnk" echo Added a 'Tony' icon to your Desktop: double-click it to start Tony from now on.
)

REM 5. keys: if you dropped an env / env.txt file next to this launcher or on the Desktop, adopt it
set "ENVFILE=%USERPROFILE%\.jarvis\env"
if not exist "%USERPROFILE%\.jarvis\" mkdir "%USERPROFILE%\.jarvis"
if not exist "%ENVFILE%" (
  for %%F in ("%~dp0env" "%~dp0env.txt" "%~dp0.env" "!DESK!\env" "!DESK!\env.txt") do (
    if exist "%%~F" if not exist "%ENVFILE%" (
      copy /y "%%~F" "%ENVFILE%" >nul
      echo Imported your keys from "%%~F"
    )
  )
)

REM 6. no AI key yet: offer to save a free Groq key (Tony reads %USERPROFILE%\.jarvis\env himself)
"%VPY%" -c "import os,sys; from jarvis.config import load_env_file; load_env_file(); sys.exit(0 if any(os.environ.get(k) for k in ('GROQ_API_KEY','GEMINI_API_KEY','OPENROUTER_API_KEY','CEREBRAS_API_KEY','MISTRAL_API_KEY','NVIDIA_API_KEY')) else 1)" >nul 2>&1
if errorlevel 1 if not defined TONY_AUTOSTART (
  echo Tony has no AI model key yet.
  echo The quickest is a free Groq key: https://console.groq.com/keys
  set "KEY="
  set /p "KEY=Paste a Groq API key here and press Enter (or just Enter to skip): "
  if not "!KEY!"=="" (
    "%VPY%" -c "import sys; from jarvis.config import set_env_value; set_env_value('GROQ_API_KEY', sys.argv[1])" "!KEY!"
    echo Saved. Tony will use this from now on.
  )
  echo.
)

REM 7. start Tony in the browser dashboard (this window must stay open: it IS Tony).
REM    Plain text console instead:  .venv\Scripts\python.exe -m jarvis
if defined TONY_AUTOSTART echo Tony is starting by himself - this window is Tony: leave it open or minimised.
if not defined TONY_AUTOSTART echo Opening Tony in your browser...
"%VPY%" -m jarvis dashboard
if %errorlevel%==3 exit /b 0
echo.
echo Tony has stopped. Close this window, or double-click Tony again to start him.
pause
