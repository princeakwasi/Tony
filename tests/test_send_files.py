"""'Send me a screenshot here': the picture itself reaches the user (Telegram photo, dashboard image), and files
from the computer can be sent too. Nothing goes to an AI model."""
import json

import httpx
import pytest

from jarvis import channels
from jarvis.skills import SkillContext
from jarvis.skills.base import SkillError

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


class Resp:
    def __init__(self, ok):
        self.ok_ = ok
        self.text = "{}"

    def json(self):
        return {"ok": self.ok_}


class Http:
    def __init__(self, *oks):
        self.oks, self.posts = list(oks), []

    def post(self, url, data=None, files=None, timeout=None):
        self.posts.append((url.rsplit("/", 1)[-1], data, list(files)))
        return Resp(self.oks.pop(0))


def api(http):
    from jarvis.integrations.telegram import TelegramAPI
    return TelegramAPI("T", client=http)


def test_telegram_sends_images_as_photos_and_falls_back_to_a_file(tmp_path):
    shot = tmp_path / "screen.png"
    shot.write_bytes(PNG)
    h = Http(True)
    assert api(h).send_file(5, str(shot), "Your screen") == "photo"
    assert h.posts == [("sendPhoto", {"chat_id": 5, "caption": "Your screen"}, ["photo"])]
    h = Http(False, True)                                       # Telegram refused the photo (e.g. odd size)
    assert api(h).send_file(5, str(shot)) == "file" and [p[0] for p in h.posts] == ["sendPhoto", "sendDocument"]
    doc = tmp_path / "report.pdf"
    doc.write_bytes(b"%PDF")
    h = Http(True)
    assert api(h).send_file(5, str(doc)) == "file" and h.posts[0][0] == "sendDocument"


def test_telegram_refuses_files_over_50mb(tmp_path):
    big = tmp_path / "big.mp4"
    with open(big, "wb") as f:
        f.seek(51 * 2**20)
        f.write(b"\0")
    with pytest.raises(RuntimeError, match="50 MB"):
        api(Http()).send_file(5, str(big))


class Chan:
    def __init__(self):
        self.sent = []

    def confirm(self, d):
        return True

    def ask(self, q, o):
        return None

    def send_file(self, path, caption=""):
        self.sent.append((path, caption))
        return "Telegram"


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    import jarvis.skills.vision as vision
    monkeypatch.setattr(vision, "grab_screen", lambda monitor=1: PNG)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    return SkillContext(config={"python": {"workdir": str(tmp_path / "ws")}, "files": {"allowed_dirs": [str(tmp_path)]}},
                        memory=None, router=None)


def test_send_screenshot_sends_the_picture_not_a_description(ctx):
    from jarvis.skills.sharing import SendScreenshot
    ch = Chan()
    channels.use(ch)
    try:
        out = SendScreenshot(ctx).run()
    finally:
        channels.use(None)
    assert out.startswith("Sent a screenshot of your whole screen to the user on Telegram")
    path, caption = ch.sent[0]
    assert path.endswith(".png") and open(path, "rb").read() == PNG and caption.startswith("Your whole screen at")
    assert not SendScreenshot.risky                              # no AI model sees it: no approval needed


def test_without_a_channel_it_is_saved_and_says_so(ctx):
    from jarvis.skills.sharing import SendScreenshot
    channels.use(None)
    out = SendScreenshot(ctx).run()
    assert "saved it to" in out and "Telegram or the dashboard" in out


def test_send_file_to_me_and_secrets_stay_put(ctx, tmp_path):
    from jarvis.skills.sharing import SendFileToMe
    (tmp_path / "report.pdf").write_bytes(b"%PDF")
    (tmp_path / ".env").write_text("GROQ_API_KEY=secret")
    ch = Chan()
    channels.use(ch)
    try:
        assert SendFileToMe(ctx).run("report.pdf") == "Sent report.pdf to you on Telegram."
        with pytest.raises(SkillError, match="off-limits"):
            SendFileToMe(ctx).run(".env")
    finally:
        channels.use(None)
    assert len(ch.sent) == 1


def test_dashboard_shows_the_screenshot_under_the_reply(memory, embedder, monkeypatch, tmp_path):
    import jarvis.skills.vision as vision
    from conftest import call
    from jarvis.integrations.web import DashboardServer
    from test_web import make_app
    monkeypatch.setattr(vision, "grab_screen", lambda monitor=1: PNG)
    app = make_app(memory, embedder, [call("send_screenshot", "{}"), "Here's your screen."])
    app.cfg["python"] = {"workdir": str(tmp_path)}
    srv = DashboardServer(app, "127.0.0.1", 0)
    srv.start()
    try:
        tid = httpx.post(srv.url + "/api/chat", json={"message": "send me a screenshot"}, timeout=5).json()["turn_id"]
        import time
        for _ in range(50):
            st = httpx.get(srv.url + f"/api/turn?id={tid}", timeout=5).json()
            if st["status"] in ("done", "error"):
                break
            time.sleep(0.1)
        assert st["answer"] == "Here's your screen." and len(st["files"]) == 1 and st["files"][0]["image"]
        img = httpx.get(srv.url + st["files"][0]["url"], timeout=5)
        assert img.status_code == 200 and img.content == PNG and img.headers["content-type"] == "image/png"
        assert httpx.get(srv.url + "/api/file?id=nope", timeout=5).status_code == 404     # only handed-over files
    finally:
        srv.stop()
