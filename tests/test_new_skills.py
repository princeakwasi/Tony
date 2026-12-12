import datetime as dt
from zoneinfo import ZoneInfo

import httpx
import pytest

from jarvis.scheduler import ReminderWatcher
from jarvis.skills import SkillContext, SkillError
from jarvis.skills.code_exec import RunPython
from jarvis.skills.documents import ReadDocument
from jarvis.skills.knowledge import CurrencyConvert, Wikipedia
from jarvis.skills.reminders import CancelReminder, ListReminders, SetReminder, parse_when
from jarvis.skills.system import OpenApp
from jarvis.skills.time_tools import DateCalc, WorldClock, find_zone
from jarvis.skills.weather import Weather


class FakeHTTP:
    """Routes httpx.get by URL substring to canned JSON."""
    def __init__(self, routes):
        self.routes = routes
        self.seen = []

    def __call__(self, url, params=None, **kw):
        self.seen.append((url, params))
        for frag, payload in self.routes.items():
            if frag in url:
                return httpx.Response(200, json=payload, request=httpx.Request("GET", url))
        return httpx.Response(404, request=httpx.Request("GET", url))


@pytest.fixture
def http(monkeypatch):
    def install(routes):
        fake = FakeHTTP(routes)
        monkeypatch.setattr("jarvis.skills._http.httpx.get", fake)
        return fake
    return install


def test_weather(http):
    http({
        "geocoding-api": {"results": [{"name": "Accra", "country": "Ghana", "latitude": 5.6, "longitude": -0.2, "timezone": "Africa/Accra"}]},
        "api.open-meteo.com": {
            "current": {"temperature_2m": 29.1, "apparent_temperature": 33.0, "relative_humidity_2m": 78,
                        "precipitation": 0, "weather_code": 2, "wind_speed_10m": 12},
            "daily": {"time": ["2026-11-05"], "weather_code": [61], "temperature_2m_max": [31],
                      "temperature_2m_min": [24], "precipitation_probability_max": [70]},
        },
    })
    out = Weather(SkillContext()).run(location="Accra", days=1)
    assert "Accra, Ghana now: 29.1°C" in out and "partly cloudy" in out and "light rain" in out and "70%" in out


def test_weather_uses_config_location_or_errors(http):
    from jarvis.skills import weather
    weather._GUESS.clear()
    http({})                                     # no home, and where the connection is can't be told either
    with pytest.raises(SkillError, match="don't know where you are"):
        Weather(SkillContext()).run()
    weather._GUESS.clear()
    http({"geocoding-api": {"results": []}})
    with pytest.raises(SkillError, match="couldn't find"):
        Weather(SkillContext(config={"user": {"location": "Nowhereville"}})).run()


def test_currency(http):
    CurrencyConvert._cache.clear()
    fake = http({"open.er-api.com/v6/latest/USD": {"result": "success", "rates": {"GHS": 15.5}, "time_last_update_utc": "today"}})
    s = CurrencyConvert(SkillContext())
    assert "250.00 USD = 3,875.00 GHS" in s.run(amount=250, from_currency="usd", to_currency="ghs")
    s.run(amount=1, from_currency="USD", to_currency="GHS")
    assert len(fake.seen) == 1  # cached
    with pytest.raises(SkillError):
        s.run(amount=1, from_currency="USD", to_currency="XYZ")


def test_wikipedia(http):
    http({
        "w/api.php": {"query": {"search": [{"title": "Kwame Nkrumah"}, {"title": "Nkrumah Mausoleum"}]}},
        "page/summary/Kwame_Nkrumah": {"title": "Kwame Nkrumah", "extract": "First president of Ghana.",
                                        "content_urls": {"desktop": {"page": "https://en.wikipedia.org/wiki/Kwame_Nkrumah"}}},
    })
    out = Wikipedia(SkillContext()).run(topic="nkrumah")
    assert "First president of Ghana." in out and "Nkrumah Mausoleum" in out


def test_world_clock_offline_lookup():
    assert find_zone("Tokyo").key == "Asia/Tokyo"
    assert find_zone("ghana").key == "Africa/Accra"
    assert find_zone("Europe/Paris").key == "Europe/Paris"
    assert "Asia/Tokyo" in WorldClock(SkillContext()).run(place="tokyo")


def test_date_calc():
    d = DateCalc(SkillContext())
    assert d.run(action="weekday", date="1957-03-06") == "1957-03-06 is a Wednesday"
    assert "2026-03-01" in d.run(action="add", date="2026-01-30", days=30)
    assert d.run(action="diff", date="2026-01-01", other_date="2026-12-25").startswith("358 days (51 weeks 1 days)")
    with pytest.raises(SkillError):
        d.run(action="diff", date="2026-01-01")
    with pytest.raises(SkillError):
        d.run(action="weekday", date="not a date")


def test_parse_when():
    now = dt.datetime(2026, 11, 5, 18, 0, tzinfo=ZoneInfo("Africa/Accra"))
    assert parse_when(20, None, now) == now + dt.timedelta(minutes=20)
    assert parse_when(None, "17:30", now).day == 6  # already past today -> tomorrow
    assert parse_when(None, "19:15", now).hour == 19 and parse_when(None, "19:15", now).day == 5
    assert parse_when(None, "2026-12-01 09:00", now) == dt.datetime(2026, 12, 1, 9, 0, tzinfo=now.tzinfo)
    with pytest.raises(SkillError):
        parse_when(None, None, now)
    with pytest.raises(SkillError):
        parse_when(None, "half past never", now)


def test_reminder_lifecycle_and_watcher(memory):
    ctx = SkillContext(memory=memory)
    assert "Reminder #1" in SetReminder(ctx).run(text="check oven", in_minutes=10)
    assert "check oven" in ListReminders(ctx).run()
    fired = []
    w = ReminderWatcher(memory, fired.append)
    assert w.check() == []
    later = dt.datetime.now().astimezone() + dt.timedelta(minutes=11)
    assert [r["text"] for r in memory.due_reminders(later)] == ["check oven"]
    memory.add_reminder("overdue thing", dt.datetime.now().astimezone() - dt.timedelta(minutes=1))
    w.check()
    assert [r["text"] for r in fired] == ["overdue thing"] and w.check() == []  # fires exactly once
    assert "Cancelled" in CancelReminder(ctx).run(reminder_id=1)
    assert ListReminders(ctx).run() == "No upcoming reminders."
    with pytest.raises(SkillError):
        CancelReminder(ctx).run(reminder_id=1)


def test_run_python(tmp_path):
    s = RunPython(SkillContext(config={"python": {"workdir": str(tmp_path)}}))
    assert s.is_risky({"code": "print(1)"})
    assert s.run(code="print(sum(range(101)))").startswith("5050")
    assert "ZeroDivisionError" in s.run(code="1/0")
    with pytest.raises(SkillError, match="timed out"):
        s.run(code="import time; time.sleep(5)", timeout=1)


def test_read_document_docx_pdf_csv(tmp_path):
    import docx
    from pypdf import PdfWriter

    d = docx.Document()
    d.add_paragraph("Experience: 5 years nursing")
    d.save(tmp_path / "cv.docx")
    w = PdfWriter()
    w.add_blank_page(100, 100)
    w.write(tmp_path / "scan.pdf")
    (tmp_path / "t.csv").write_text("month,total\njan,10\n")

    s = ReadDocument(SkillContext(config={"files": {"allowed_dirs": [str(tmp_path)]}}))
    assert "5 years nursing" in s.run(path="cv.docx")
    pdf = s.run(path="scan.pdf")
    assert "1 pages" in pdf and "OCR" in pdf
    assert "jan | 10" in s.run(path="t.csv")
    with pytest.raises(SkillError):
        s.run(path="/etc/hostname")


def test_open_app_rejects_injection():
    with pytest.raises(SkillError, match="invalid"):
        OpenApp(SkillContext()).run(app="calc; rm -rf ~")
    with pytest.raises(SkillError):
        OpenApp(SkillContext()).run(app="definitely-not-an-installed-app-xyz")
