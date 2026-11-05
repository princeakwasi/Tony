#!/usr/bin/env bash
# Tony — double-click launcher for macOS and Linux.
# First run: creates a private Python environment, installs Tony, asks for an API key (optional).
# Every run after: just starts Tony. Safe to double-click any time.
cd "$(dirname "$0")" || exit 1

echo "======================================"
echo "            Starting Tony"
echo "======================================"
echo

# 1. find Python 3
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
  read -r -p "Press Enter to close."
  exit 1
fi

# 2. set up on first run; a marker file means "fully installed" so a half-done install re-runs
if [ ! -f ".venv/.tony_ready" ]; then
  echo "First-time setup — this takes a minute..."
  [ -d ".venv" ] || "$PY" -m venv .venv || { echo "Couldn't create the environment."; read -r -p "Press Enter to close."; exit 1; }
  ./.venv/bin/python -m pip install --quiet --upgrade pip
  echo "Installing Tony and its dependencies..."
  ./.venv/bin/python -m pip install --quiet -e . || { echo "Install failed (check your internet) — double-click again to retry."; read -r -p "Press Enter to close."; exit 1; }
  touch ".venv/.tony_ready"
  echo "Setup complete."
  echo
fi
VENV_PY="./.venv/bin/python"

# 3. load saved settings (API keys etc.)
ENVFILE="$HOME/.jarvis/env"
mkdir -p "$HOME/.jarvis"
if [ -f "$ENVFILE" ]; then
  set -a; . "$ENVFILE"; set +a
fi

# 4. first run with no model configured: offer to save a free Groq key, else fall back to offline
if [ -z "$GROQ_API_KEY" ] && [ -z "$GEMINI_API_KEY" ] && ! command -v ollama >/dev/null 2>&1; then
  echo "Tony needs an AI model. The quickest is a free Groq key (https://console.groq.com/keys)."
  read -r -p "Paste a Groq API key (or press Enter to skip and use offline Ollama later): " KEY
  if [ -n "$KEY" ]; then
    echo "GROQ_API_KEY=$KEY" >> "$ENVFILE"
    chmod 600 "$ENVFILE"
    export GROQ_API_KEY="$KEY"
    echo "Saved. (Stored in $ENVFILE)"
  fi
  echo
fi

# 5. start Tony in the browser dashboard (keep this window open; it runs Tony).
#    For the plain text console instead, use: -m jarvis   (and for your phone: -m jarvis --telegram)
echo "Opening Tony in your browser..."
"$VENV_PY" -m jarvis dashboard
echo
echo "Tony has stopped. Close this window, or double-click setup.command to start again."
