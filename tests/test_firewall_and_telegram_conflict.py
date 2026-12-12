"""A security check that read PowerShell's 'Preparing modules' progress note as 'the firewall is off', and Telegram
listening twice in one Tony ('Conflict: terminated by other getUpdates request')."""
import base64
import threading
import time

from jarvis import repair, safety_audit
from jarvis.integrations import control
from jarvis.integrations import telegram as tg

# exactly what Sir's laptop sent back when every firewall profile was ON
PROGRESS_ONLY = ('[errors]\n#< CLIXML\n<Objs Version="1.1.0.1" xmlns="http://schemas.microsoft.com/powershell/2004/04">'
                 '<Obj S="progress" RefId="0"><TN RefId="0"><T>System.Management.Automation.PSCustomObject</T>'
                 '<T>System.Object</T></TN><MS><I64 N="SourceId">1</I64><PR N="Record"><AV>Preparing modules for '
                 'first use.</AV><AI>0</AI><Nil /><PI>-1</PI><PC>-1</PC><T>Completed</T><SR>-1</SR><SD> </SD></PR>'
                 '</MS></Obj></Objs>')


class App:
    cfg = {}


def test_a_progress_note_is_not_a_firewall_that_is_off():
    run = lambda s: PROGRESS_ONLY if "Firewall" in s else ("1" if "BitLocker" in s else "0" if "Update" in s else "1")
    assert safety_audit._laptop(App(), run=run) == []


def test_a_real_off_profile_is_still_reported_by_name_only():
    run = lambda s: ("Public,Private\n" + PROGRESS_ONLY) if "Firewall" in s else ""
    fw = [p for p in safety_audit._laptop(App(), run=run) if p.id == "sec.firewall_off"]
    assert fw and fw[0].what == "Windows Firewall is OFF for: Private, Public"
    assert "CLIXML" not in fw[0].what
    assert not [p for p in safety_audit._laptop(App(), run=lambda s: "Something went wrong" if "Firewall" in s else "")
                if p.id == "sec.firewall_off"]


def test_clixml_progress_is_dropped_and_real_errors_are_read():
    assert control.clixml_text(PROGRESS_ONLY.replace("[errors]\n", "")) == ""
    err = ('#< CLIXML\n<Objs Version="1.1.0.1"><S S="Error">Get-Thing : not found_x000D__x000A_</S>'
           '<S S="Error">At line:1 char:1_x000D__x000A_</S></Objs>')
    assert control.clixml_text(err) == "Get-Thing : not found\r\nAt line:1 char:1"
    assert control.clixml_text("plain error") == "plain error"


def test_powershell_runs_without_progress_bars(monkeypatch):
    monkeypatch.setattr(control, "WIN", True)
    args = control.shell_cmd("Get-NetFirewallProfile", "powershell")
    script = base64.b64decode(args[-1]).decode("utf-16-le")
    assert script.startswith("$ProgressPreference = 'SilentlyContinue'") and script.endswith("Get-NetFirewallProfile")


def test_run_command_cleans_a_captured_error_stream():
    class P:
        returncode, stdout, stderr = 0, "", PROGRESS_ONLY.replace("[errors]\n", "")
    code, out = control._run("x", "powershell", 5, None, lambda *a, **k: P())
    assert code == 0 and out == ""


# ---------- Telegram: one listener ----------
class SlowAPI:
    """getUpdates waits like a real long poll; counts how many are in flight at once."""
    def __init__(self):
        self.lock, self.now, self.most, self.sent = threading.Lock(), 0, 0, []

    def call(self, method, **p):
        if method == "getUpdates":
            with self.lock:
                self.now += 1
                self.most = max(self.most, self.now)
            time.sleep(0.05)
            with self.lock:
                self.now -= 1
            return []
        if method == "getMe":
            return {"username": "tony_bot"}
        if method == "sendMessage":
            self.sent.append(p)
        return {"message_id": 1}


class BotApp:
    cfg = {"telegram": {"allowed_user_ids": [1]}}


def bot(tmp_path, api=None):
    return tg.TelegramBot(BotApp(), api or SlowAPI(), state_path=str(tmp_path / "tg.json"))


def test_starting_twice_listens_once(tmp_path):
    b = bot(tmp_path)
    try:
        b.start()
        b.start()                     # e.g. the self-repair "starting" it while start-up was about to
        time.sleep(0.4)
        assert b.api.most == 1
        assert sum(t.name == "telegram-poll" and t.is_alive() for t in threading.enumerate()) == 1
    finally:
        b.stop()


def test_it_can_start_again_after_stopping(tmp_path):
    b = bot(tmp_path)
    b.start()
    b.stop()
    for t in b._threads:
        t.join(2)
    b.start()                         # used to "start" with the stop flag still set: nothing listened
    try:
        assert b._running and any(t.is_alive() for t in b._threads)
    finally:
        b.stop()


class ConflictAPI(SlowAPI):
    def __init__(self, conflicts):
        super().__init__()
        self.left = conflicts

    def call(self, method, **p):
        if method == "getUpdates" and self.left > 0:
            self.left -= 1
            raise RuntimeError("Telegram getUpdates failed: Conflict: terminated by other getUpdates request; make "
                               "sure that only one bot instance is running")
        return super().call(method, **p)


def test_one_cut_off_is_a_restart_overlap_not_a_problem(tmp_path, monkeypatch):
    b = bot(tmp_path, ConflictAPI(1))
    monkeypatch.setattr(b._stop, "wait", lambda s=None: False)
    b._stop.clear()
    calls = [0]
    real = b.poll_once

    def once(timeout=30):
        calls[0] += 1
        if calls[0] > 3:
            b._stop.set()
        return real(timeout=0)
    b.poll_once = once
    b._poller()
    assert b.last_error == ""


def test_cut_off_again_and_again_says_what_to_do(tmp_path, monkeypatch):
    b = bot(tmp_path, ConflictAPI(10))
    monkeypatch.setattr(b._stop, "wait", lambda s=None: False)
    calls = [0]
    real = b.poll_once

    def once(timeout=30):
        calls[0] += 1
        if calls[0] > 6:
            b._stop.set()
        return real(timeout=0)
    b.poll_once = once
    b._poller()
    assert "another program is reading my Telegram messages" in b.last_error and "/revoke" in b.last_error


def test_another_tony_on_this_computer_is_left_to_listen(tmp_path, monkeypatch):
    (tmp_path / "tg.json").write_text('{"pid": 4242, "paired": [], "pair_code": "123456"}')

    class Proc:
        def __init__(self, pid):
            assert pid == 4242

        def cmdline(self):
            return ["C:\\Tony\\.venv\\Scripts\\python.exe", "-m", "jarvis", "dashboard"]
    monkeypatch.setattr("psutil.Process", Proc)
    b = bot(tmp_path)
    b.start()
    assert not b._running and not b._threads and "other window" in b.last_error
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "x")
    assert repair._telegram() == []           # not "stopped": the other window has it


def test_a_dead_or_unrelated_process_is_not_an_owner(tmp_path, monkeypatch):
    (tmp_path / "tg.json").write_text('{"pid": 4242}')

    def gone(pid):
        raise ProcessLookupError(pid)
    monkeypatch.setattr("psutil.Process", gone)
    assert tg.other_owner(tmp_path / "tg.json") == 0

    class Notepad:
        def __init__(self, pid):
            pass

        def cmdline(self):
            return ["notepad.exe"]
    monkeypatch.setattr("psutil.Process", Notepad)
    assert tg.other_owner(tmp_path / "tg.json") == 0
