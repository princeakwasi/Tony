"""'He should be able to run every command I tell him to run in cmd'. What broke, on Windows:
- every Command Prompt command with "quotes" (any path under C:\\Users\\Akwasi Boateng needs them): Python passed it
  as an argument list and escaped the quotes as \\", which cmd.exe doesn't understand;
- a command that starts a program (start notepad, a server, winget's helpers) kept the output pipe open, so Tony
  waited until it closed, past the timeout, sometimes forever; a Yes/No prompt waited for typing until the timeout;
- every 'as administrator' command: the space in the user name split the script's path, and the failure was then
  reported as "the 'allow changes?' click wasn't allowed";
- several lines: cmd /c ran only the first."""
import base64
import os
import time
from pathlib import Path

import pytest

from jarvis.integrations import control


def ps_script(args) -> str:
    return base64.b64decode(args[args.index("-EncodedCommand") + 1]).decode("utf-16-le")


# ---- how a command is handed to Windows ----
@pytest.mark.parametrize("cmd", ['dir "C:\\Users\\Akwasi Boateng\\Desktop"', 'echo "hi" && dir | findstr /i "x"',
                                 'for %i in (a b) do @echo %i', 'type "C:\\a b\\c.txt" > "%USERPROFILE%\\out.txt"'])
def test_command_prompt_gets_the_command_exactly_as_typed(monkeypatch, cmd):
    monkeypatch.setattr(control, "WIN", True)
    line = control.shell_cmd(cmd, "cmd")
    assert line == f'cmd.exe /d /s /c "{cmd}"' and '\\"' not in line          # /s: cmd strips only the outer quotes


def test_powershell_gets_it_encoded_so_quotes_cant_break(monkeypatch):
    monkeypatch.setattr(control, "WIN", True)
    cmd = 'Get-ChildItem "C:\\Users\\Akwasi Boateng" | Where-Object { $_.Name -like "*.txt" }'
    args = control.shell_cmd(cmd, "powershell")
    assert ps_script(args).endswith(cmd) and "UTF8" in ps_script(args) and "-NonInteractive" in args


def test_several_lines_run_as_one_batch_script(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "WIN", True)
    called = control._lines_as_script("cd \\temp\r\ndir\n\necho done", "cmd", tmp_path)
    bat = tmp_path / "tony-commands.cmd"
    assert called == f'call "{bat}"'
    assert bat.read_bytes() == b"@echo off\r\ncd \\temp\r\ndir\r\necho done\r\n"
    assert control._lines_as_script("dir", "cmd", tmp_path) == "dir"
    assert control._lines_as_script("a\nb", "powershell", tmp_path) == "a\nb"


def test_output_in_any_windows_encoding_is_read(monkeypatch):
    assert control._decode("héllo".encode("utf-16"), "powershell") == "héllo"       # PowerShell's *> files
    assert control._decode("héllo".encode("utf-8-sig"), "cmd") == "héllo"
    assert control._decode(b"plain", "cmd") == "plain"


def test_a_visible_window_gets_the_command_as_typed_too(monkeypatch):
    monkeypatch.setattr(control, "WIN", True)
    started = []
    monkeypatch.setattr(control.subprocess, "Popen", lambda args, **k: started.append(args))
    monkeypatch.setattr(control.subprocess, "CREATE_NEW_CONSOLE", 16, raising=False)
    control.open_visible('dir "C:\\a b"', "cmd")
    assert started == ['cmd.exe /s /k "dir "C:\\a b""']


# ---- as administrator, for a user name with a space ----
@pytest.fixture
def admin(monkeypatch, tmp_path):
    home = tmp_path / "Akwasi Boateng"
    home.mkdir()
    work = home / "AppData" / "Local" / "Temp" / "tony-admin-1"
    monkeypatch.setattr(control, "WIN", True)
    monkeypatch.setattr(control, "is_admin", lambda: False)
    monkeypatch.setattr(control.Path, "home", lambda: home)
    real = control.tempfile.mkdtemp
    monkeypatch.setattr(control.tempfile, "mkdtemp", lambda prefix="": (work.mkdir(parents=True), str(work))[1]
                        if prefix == "tony-admin-" else real(prefix=prefix))
    return home, work


class Elevated:
    """Plays Windows: runs the launcher, writes what the elevated command printed."""
    def __init__(self, work, output=None, code=0, err=""):
        self.work, self.output, self.code, self.err, self.launcher = work, output, code, err, ""

    def __call__(self, args, **k):
        self.launcher = ps_script(args)
        if self.output is not None:
            (self.work / "out.txt").write_bytes(self.output)
        return type("R", (), {"returncode": self.code, "stdout": "", "stderr": self.err})()


def test_admin_cmd_quotes_every_path_and_runs_in_the_home_folder(admin):
    home, work = admin
    r = Elevated(work, b"Windows Resource Protection did not find any integrity violations.")
    code, out = control.run_as_admin('sfc /scannow', "cmd", runner=r)
    assert code == 0 and "integrity violations" in out
    assert "Start-Process cmd.exe -Verb RunAs" in r.launcher
    assert f'''/d /s /c "cd /d "{home}" && (sfc /scannow) > "{work / 'out.txt'}" 2>&1"''' in r.launcher
    assert not work.exists()                                              # its scratch folder is cleaned up


def test_admin_powershell_script_path_is_quoted(admin):
    home, work = admin
    r = Elevated(work, "Done ✓".encode("utf-16"))
    code, out = control.run_as_admin("Get-Service", "powershell", runner=r)
    assert out == "Done ✓"
    assert f'''-File "{work / 'run.ps1'}"''' in r.launcher


def test_a_refused_click_and_a_failure_are_told_apart(admin):
    home, work = admin
    no = Elevated(work, None, 1, "Start-Process : This command cannot be run due to the error: The operation was "
                                 "canceled by the user.")
    assert control.run_as_admin("sfc /scannow", "cmd", runner=no)[0] == 1223
    broken = Elevated(work, None, 1, "Start-Process : The system cannot find the file specified.")
    code, out = control.run_as_admin("sfc /scannow", "cmd", runner=broken)
    assert code == 1 and "didn't run as administrator" in out and "cannot find the file" in out


# ---- real runs (here: sh; the same file-based waiting is used on Windows) ----
def test_a_program_the_command_starts_never_holds_tony_up():
    t = time.monotonic()
    code, out = control.run_command("(sleep 30 &) ; echo started", "cmd", 20)
    assert code == 0 and out == "started" and time.monotonic() - t < 5


def test_a_prompt_gets_no_input_at_once_instead_of_hanging():
    t = time.monotonic()
    code, out = control.run_command("read answer; echo got:$answer", "cmd", 20)
    assert out == "got:" and time.monotonic() - t < 5


def test_at_the_timeout_the_command_and_what_it_started_are_stopped(tmp_path):
    pidf = tmp_path / "pid"
    t = time.monotonic()
    code, out = control.run_command(f"sleep 60 & echo $! > {pidf}; echo partial; wait", "cmd", 1)
    assert code == 124 and "partial" in out and "so I stopped it" in out and time.monotonic() - t < 10
    time.sleep(0.3)
    assert not alive(int(pidf.read_text()))


def alive(pid: int) -> bool:
    """Running (a killed process nobody has reaped yet is a zombie: dead, just not cleared away)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def test_errors_and_exit_codes_come_back():
    assert control.run_command("echo oops >&2; exit 3", "cmd", 10) == (3, "[errors]\noops")
