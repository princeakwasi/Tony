import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("name", ["setup.command", "setup.sh"])
def test_unix_launcher_is_valid_bash_and_executable(name):
    p = ROOT / name
    assert p.exists(), f"{name} missing"
    assert p.stat().st_mode & 0o111, f"{name} is not executable (needed for double-click)"
    bash = shutil.which("bash")
    if bash:
        assert subprocess.run([bash, "-n", str(p)]).returncode == 0, f"{name} has a bash syntax error"


def test_unix_launcher_has_the_key_steps():
    s = (ROOT / "setup.sh").read_text()
    for marker in ("python3", "venv", "pip install", "-e .", "-m jarvis", ".jarvis/env"):
        assert marker in s, f"setup.sh missing step: {marker}"


def test_windows_launcher_has_the_key_steps():
    s = (ROOT / "setup.bat").read_text()
    for marker in ("venv", "pip install", "-e .", "-m jarvis", "GROQ_API_KEY", "pause"):
        assert marker in s, f"setup.bat missing step: {marker}"
