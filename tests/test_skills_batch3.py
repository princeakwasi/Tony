import datetime as dt
import io
import subprocess
import sys
from email.message import EmailMessage
from types import SimpleNamespace

import httpx
import pytest

from conftest import ScriptedLLM
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillError
from jarvis.skills import clipboard as clip_mod
from jarvis.skills import email_skills as em
from jarvis.skills.calendar_skill import CalendarEvents
from jarvis.skills.download import DownloadFile, safe_name
from jarvis.skills.media import MediaControl, linux_commands, mac_script
from jarvis.skills.processes import KillProcess, TopProcesses
from jarvis.skills.units import UnitConvert, convert
from jarvis.skills.vision import DescribeImage, LookAtScreen
from jarvis.skills.youtube import YouTubeTranscript, video_id


# ---------- vision ----------
def _png(w=3000, h=2000):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), "red").save(buf, format="PNG")
    return buf.getvalue()


def test_describe_image_sends_downscaled_image(tmp_path):
    (tmp_path / "pic.png").write_bytes(_png())
    llm = ScriptedLLM(["A red rectangle."], label="gemini/flash")
    ctx = SkillContext(config={"files": {"allowed_dirs": [str(tmp_path)]}}, router=Router({"vision": [llm]}))
    assert DescribeImage(ctx).run(path="pic.png") == "A red rectangle."
    content = llm.calls[0]["messages"][0]["content"]
    url = content[1]["image_url"]["url"]
    assert url.startswith("data:image/jpeg;base64,")
    import base64
    from PIL import Image
    assert max(Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))).size) <= 1568


def test_vision_requires_config_and_screen_is_risky(tmp_path):
    ctx = SkillContext(config={"files": {"allowed_dirs": [str(tmp_path)]}}, router=Router({}))
    (tmp_path / "pic.png").write_bytes(_png(10, 10))
    with pytest.raises(SkillError, match="no vision model"):
        DescribeImage(ctx).run(path="pic.png")
    s = LookAtScreen(SkillContext(router=Router({"vision": [ScriptedLLM([], label="gemini/flash")]})))
    assert s.risky and "gemini/flash" in s.describe_call({})


# ---------- email ----------
def _mail(subject, body, sender="Ama <ama@example.com>", html=False):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Date"] = sender, "me@example.com", subject, "Thu, 05 Nov 2026 09:30:00 +0000"
    if html:
        m.set_content("fallback")
        m.add_alternative(f"<html><body><p>{body}</p></body></html>", subtype="html")
        m.get_body(("plain",)).set_content("")  # force html path
    else:
        m.set_content(body)
    return m.as_bytes()


class FakeIMAP:
    boxes = {b"11": _mail("Invoice due", "Please pay by Friday."), b"12": _mail("Lunch?", "Free at 1pm?")}
    last = None

    def __init__(self, host, timeout=None):
        self.host, self.commands, self.readonly = host, [], None
        FakeIMAP.last = self

    def login(self, user, pw):
        if pw != "secret":
            raise em.imaplib.IMAP4.error("auth failed")

    def select(self, box, readonly=False):
        self.readonly = readonly
        return "OK", [b"2"]

    def uid(self, cmd, *args):
        self.commands.append((cmd, args))
        if cmd == "SEARCH":
            if "FROM" in args:
                return "OK", [b"11"]
            return "OK", [b" ".join(self.boxes)]
        if cmd == "FETCH":
            uid = args[0].encode()
            assert "PEEK" in args[1]  # never marks as read
            return ("OK", [(b"hdr", self.boxes[uid])]) if uid in self.boxes else ("OK", [None])

    def logout(self):
        pass


@pytest.fixture
def mail_ctx(monkeypatch):
    monkeypatch.setenv("JARVIS_EMAIL_PASSWORD", "secret")
    monkeypatch.setattr(em.imaplib, "IMAP4_SSL", FakeIMAP)
    return SkillContext(config={"email": {"address": "me@example.com"}})


def test_check_and_read_email(mail_ctx):
    out = em.CheckEmail(mail_ctx).run()
    assert out.index("[12]") < out.index("[11]")  # newest first
    assert "Invoice due" in out and "Please pay by Friday." in out
    assert FakeIMAP.last.readonly is True and FakeIMAP.last.commands[0][1][-1] == "UNSEEN"
    em.CheckEmail(mail_ctx).run(sender="ama", unread_only=False)
    assert FakeIMAP.last.commands[0][1][-2:] == ("FROM", '"ama"')
    full = em.ReadEmail(mail_ctx).run(email_id="11")
    assert "Subject: Invoice due" in full and "Please pay by Friday." in full
    with pytest.raises(SkillError):
        em.ReadEmail(mail_ctx).run(email_id="11; DROP")


def test_email_html_body():
    import email as e
    m = e.message_from_bytes(_mail("x", "Hello <b>there</b>", html=True))
    assert "Hello" in em.body_text(m) and "<b>" not in em.body_text(m)


def test_email_not_configured(monkeypatch):
    monkeypatch.delenv("JARVIS_EMAIL_PASSWORD", raising=False)
    with pytest.raises(SkillError, match="address"):
        em.CheckEmail(SkillContext()).run()
    with pytest.raises(SkillError, match="password"):
        em.CheckEmail(SkillContext(config={"email": {"address": "a@b.co"}})).run()


def test_send_email(mail_ctx, monkeypatch):
    sent = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=None):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *a):
            pass
        def login(self, u, p):
            assert p == "secret"
        def send_message(self, msg):
            sent.append(msg)

    monkeypatch.setattr(em.smtplib, "SMTP_SSL", FakeSMTP)
    s = em.SendEmail(mail_ctx)
    assert s.risky and "Subject: Hi" in s.describe_call({"to": "a@b.co", "subject": "Hi", "body": "Yo"})
    assert s.run(to="a@b.co", subject="Hi", body="Yo", cc="c@d.co") == "Sent to a@b.co, c@d.co."
    assert sent[0]["Cc"] == "c@d.co" and sent[0].get_content().strip() == "Yo"
    with pytest.raises(SkillError, match="invalid"):
        s.run(to="not-an-address", subject="x", body="y")


# ---------- calendar ----------
ICS = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:test
BEGIN:VEVENT
UID:1
DTSTART:{d}T090000Z
DTEND:{d}T093000Z
RRULE:FREQ=DAILY;COUNT=3
SUMMARY:Standup
LOCATION:Zoom
END:VEVENT
BEGIN:VEVENT
UID:2
DTSTART;VALUE=DATE:{d}
SUMMARY:Public holiday
END:VEVENT
END:VCALENDAR
"""


def test_calendar_events_with_recurrence(tmp_path, monkeypatch):
    monkeypatch.delenv("JARVIS_ICS_URLS", raising=False)
    d = dt.date.today()
    f = tmp_path / "cal.ics"
    f.write_text(ICS.format(d=d.strftime("%Y%m%d")))
    out = CalendarEvents(SkillContext(config={"calendar": {"ics_sources": [str(f)]}})).run(days=7)
    assert out.count("Standup @ Zoom") == 3 and "all day  Public holiday" in out
    first_day = out.splitlines()[0]
    assert first_day == d.strftime("%A %d %B")
    assert out.index("Public holiday") < out.index("Standup")  # all-day first


def test_calendar_unconfigured(monkeypatch):
    monkeypatch.delenv("JARVIS_ICS_URLS", raising=False)
    with pytest.raises(SkillError, match="no calendar"):
        CalendarEvents(SkillContext()).run()


# ---------- youtube ----------
@pytest.mark.parametrize("url", ["https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=10", "https://youtu.be/dQw4w9WgXcQ",
                                 "https://youtube.com/shorts/dQw4w9WgXcQ", "dQw4w9WgXcQ"])
def test_video_id(url):
    assert video_id(url) == "dQw4w9WgXcQ"


def test_youtube_transcript(monkeypatch):
    import youtube_transcript_api
    snips = [SimpleNamespace(text=f"line {i}", start=i * 10.0) for i in range(8)]
    monkeypatch.setattr(youtube_transcript_api.YouTubeTranscriptApi, "fetch", lambda self, vid, languages: snips)
    s = YouTubeTranscript(SkillContext())
    assert "line 0 line 1" in s.run(url="https://youtu.be/dQw4w9WgXcQ")
    ts = s.run(url="dQw4w9WgXcQ", timestamps=True)
    assert "[0:00] line 0 line 1 line 2 line 3" in ts and "[0:40]" in ts


# ---------- clipboard / password ----------
@pytest.fixture
def fake_clip(monkeypatch):
    store = {"v": "copied text"}
    fake = SimpleNamespace(copy=lambda t: store.__setitem__("v", t), paste=lambda: store["v"])
    monkeypatch.setattr(clip_mod, "_clip", lambda: fake)
    return store


def test_clipboard_and_password_never_returned(fake_clip):
    assert clip_mod.ReadClipboard(SkillContext()).run() == "copied text"
    clip_mod.CopyToClipboard(SkillContext()).run(text="hello")
    assert fake_clip["v"] == "hello"
    out = clip_mod.GeneratePassword(SkillContext()).run(length=24)
    pw = fake_clip["v"]
    assert len(pw) == 24 and pw not in out
    assert any(c.isupper() for c in pw) and any(c.isdigit() for c in pw) and any(not c.isalnum() for c in pw)


# ---------- media ----------
def test_media_linux_commands(monkeypatch):
    monkeypatch.setattr("jarvis.skills.media.shutil.which", lambda c: "/usr/bin/" + c)
    assert linux_commands("play_pause", None) == [["playerctl", "play-pause"]]
    assert linux_commands("set_volume", 40)[-1] == ["pactl", "set-sink-volume", "@DEFAULT_SINK@", "40%"]
    monkeypatch.setattr("jarvis.skills.media.shutil.which", lambda c: None)
    with pytest.raises(SkillError, match="playerctl"):
        linux_commands("next", None)
    assert "Spotify" in mac_script("next", None) and "volume 30" in mac_script("set_volume", 30)
    with pytest.raises(SkillError, match="level"):
        MediaControl(SkillContext()).run(action="set_volume")


# ---------- processes ----------
def test_top_processes():
    out = TopProcesses(SkillContext()).run(sort_by="memory", count=3)
    assert out.startswith("CPU") and len(out.splitlines()) == 4


def test_kill_process():
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        k = KillProcess(SkillContext())
        assert k.risky and f"pid {p.pid}" in k.describe_call({"pid": p.pid})
        assert "Stopped 1" in k.run(pid=p.pid)
        assert p.wait(timeout=5) is not None
    finally:
        p.kill()
    with pytest.raises(SkillError, match="protected"):
        KillProcess(SkillContext()).run(pid=1)
    with pytest.raises(SkillError, match="no running process"):
        KillProcess(SkillContext()).run(name="no-such-proc-xyz")


# ---------- units ----------
@pytest.mark.parametrize("v,f,t,want", [(100, "celsius", "F", 212), (10, "km", "miles", 6.21371), (1, "gallon", "litres", 3.78541),
                                        (70, "kg", "pounds", 154.324), (1, "GiB", "MB", 1073.74), (60, "mph", "km/h", 96.5606),
                                        (0, "K", "C", -273.15), (2, "cups", "ml", 473.176)])
def test_convert(v, f, t, want):
    assert convert(v, f, t) == pytest.approx(want, rel=1e-4)


def test_convert_errors():
    with pytest.raises(SkillError, match="different kinds"):
        convert(1, "kg", "km")
    with pytest.raises(SkillError, match="unknown unit"):
        convert(1, "florps", "km")
    assert UnitConvert(SkillContext()).run(value=5, from_unit="ft", to_unit="m") == "5 ft = 1.524 m"


# ---------- download ----------
def test_download(tmp_path, monkeypatch):
    def handler(req):
        return httpx.Response(200, content=b"%PDF-1.4 data", headers={"content-length": "13"})
    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr("jarvis.skills.download.httpx.stream", lambda method, url, **kw: client.stream(method, url))
    s = DownloadFile(SkillContext(config={"python": {"workdir": str(tmp_path)}}))
    assert "report.pdf" in s.run(url="https://x.org/files/report.pdf")
    assert "report (1).pdf" in s.run(url="https://x.org/files/report.pdf")
    assert (tmp_path / "report.pdf").read_bytes() == b"%PDF-1.4 data"
    assert not list(tmp_path.glob("*.part"))
    assert safe_name("../../etc/passwd") == "_.._etc_passwd"
