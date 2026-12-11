#!/usr/bin/env bash
# Tony: double-click launcher for macOS and Linux.
# First run: creates a private Python environment, installs Tony, puts a "Tony" icon on your Desktop,
# and asks for an API key if you have none. Every run after: gets the latest updates and starts Tony.
# Safe to double-click any time (if Tony is already running it just opens his page).
cd "$(dirname "$0")" || exit 1
TONY_DIR="$(pwd)"
UPDATE_BRANCH="${TONY_BRANCH:-ccr-bc29123b-wqsgy6}"   # the branch Tony's updates are published on

# --autostart: started by the Mac at login (Tony's LaunchAgent): no browser tab, no questions, wait for the internet
if [ "$1" = "--autostart" ]; then export TONY_AUTOSTART=1; fi
if [ "$TONY_AUTOSTART" = 1 ]; then
  export TONY_NO_BROWSER=1
  for _ in $(seq 1 30); do
    curl -s --max-time 3 -o /dev/null https://github.com 2>/dev/null && break
    sleep 2
  done
fi

echo "======================================"
echo "            Starting Tony"
echo "======================================"
echo

pause_exit() { [ "$TONY_AUTOSTART" = 1 ] || read -r -p "Press Enter to close."; exit "${1:-1}"; }

# 1. find Python 3.10+
PY=""
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; exit(0 if sys.version_info>=(3,10) else 1)' 2>/dev/null; then
    PY="$c"; break
  fi
done
if [ -z "$PY" ]; then
  echo "Python 3.10 or newer wasn't found (macOS's built-in Python is often too old)."
  echo "  macOS: install from https://www.python.org/downloads/  (or run: brew install python)"
  echo "  Linux: install python3 (3.10+) with your package manager"
  echo "Then double-click this again."
  pause_exit 1
fi

# 2. get the latest updates (skipped quietly if offline or not a git checkout)
NEED_INSTALL="${TONY_NEED_INSTALL:-0}"
if [ -z "$TONY_UPDATED" ] && [ -d .git ] && command -v git >/dev/null 2>&1; then
  OLD=$(git rev-parse HEAD 2>/dev/null)
  if git pull --ff-only --quiet origin "$UPDATE_BRANCH" 2>/dev/null; then
    NEW=$(git rev-parse HEAD 2>/dev/null)
    if [ "$OLD" != "$NEW" ]; then
      echo "Updated Tony to the latest version."
      git diff --name-only "$OLD" "$NEW" | grep -q '^pyproject.toml$' && NEED_INSTALL=1
      # restart with the freshly updated launcher (this file may have changed)
      TONY_UPDATED=1 TONY_NEED_INSTALL="$NEED_INSTALL" exec ./setup.command
    fi
  else
    echo "(Couldn't check for updates right now; starting the version you have.)"
  fi
fi

# 3. install on first run (a marker file means "fully installed", so a half-done install re-runs),
#    and again when an update changed Tony's dependencies
if [ ! -f ".venv/.tony_ready" ] || [ "$NEED_INSTALL" = 1 ]; then
  [ -f ".venv/.tony_ready" ] && echo "Installing updated dependencies..." || echo "First-time setup: this takes a minute..."
  [ -d ".venv" ] || "$PY" -m venv .venv || { echo "Couldn't create the environment."; pause_exit 1; }
  ./.venv/bin/python -m pip install --quiet --upgrade pip
  ./.venv/bin/python -m pip install --quiet -e . || { echo "Install failed (check your internet). Double-click again to retry."; pause_exit 1; }
  touch ".venv/.tony_ready"
  echo "Setup complete."
  echo
fi
VENV_PY="./.venv/bin/python"

# 4. a "Tony" icon on the Desktop that runs this launcher (made once)
DESK="$HOME/Desktop"
if [ -d "$DESK" ] && [ ! -e "$DESK/Tony.command" ] && [ "$TONY_DIR" != "$DESK" ]; then
  printf '#!/usr/bin/env bash\ncd "%s" && exec ./setup.command\n' "$TONY_DIR" > "$DESK/Tony.command"
  chmod +x "$DESK/Tony.command"
  echo "Added a 'Tony' icon to your Desktop: double-click it to start Tony from now on."
fi

# 5. no AI key yet: offer to save a free Groq key (Tony reads ~/.jarvis/env himself, so no need to load it here)
mkdir -p "$HOME/.jarvis"
if [ "$TONY_AUTOSTART" != 1 ] && ! "$VENV_PY" -c 'import os,sys; from jarvis.config import load_env_file; load_env_file(); sys.exit(0 if any(os.environ.get(k) for k in ("GROQ_API_KEY","GEMINI_API_KEY","OPENROUTER_API_KEY")) else 1)' 2>/dev/null \
   && ! command -v ollama >/dev/null 2>&1; then
  echo "Tony needs an AI model. The quickest is a free Groq key (https://console.groq.com/keys)."
  read -r -p "Paste a Groq API key (or press Enter to skip): " KEY
  if [ -n "$KEY" ]; then
    "$VENV_PY" -c 'import sys; from jarvis.config import set_env_value; set_env_value("GROQ_API_KEY", sys.argv[1])' "$KEY"
    echo "Saved in $HOME/.jarvis/env"
  fi
  echo
fi

# 6. start Tony in the browser dashboard (keep this window open: it IS Tony).
#    Plain text console instead:  .venv/bin/python -m jarvis
echo "Opening Tony in your browser..."
"$VENV_PY" -m jarvis dashboard
[ $? -eq 3 ] && exit 0   # Tony was already running: his page has been opened, nothing more to do
echo
echo "Tony has stopped. Close this window, or double-click Tony again to restart."
