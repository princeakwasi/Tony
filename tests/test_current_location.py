"""Weather for where the user is right now: the location they send on Telegram, else the laptop's Windows location,
else their home town, else a stated guess."""
import subprocess
import time

import httpx
import pytest

from jarvis import location
from jarvis.skills import SkillContext, SkillError
from jarvis.skills.location_skill import WhereAmI
from jarvis.skills.weather import Weather

FORECAST = {
    "current": {"temperature_2m": 27.0, "apparent_temperature": 30.0, "relative_humidity_2m": 80,
                "precipitation": 0, "weather_code": 3, "wind_speed_10m": 9},
    "daily": {"time": ["2026-12-12"], "weather_code": [80], "temperature_2m_max": [30],
              "temperature_2m_min": [22], "precipitation_probability_max": [40]},
}
KUMASI = {"city": "Kumasi", "principalSubdivision": "Ashanti Region", "countryName": "Ghana"}


@pytest.fixture
def web(monkeypatch):
    seen = []

    def install(routes):
        def get(url, params=None, **kw):
            seen.append((url, params))
            for frag, payload in routes.items():
                if frag in url:
                    return httpx.Response(200, json=payload, request=httpx.Request("GET", url))
            return httpx.Response(404, request=httpx.Request("GET", url))
        monkeypatch.setattr("jarvis.skills._http.httpx.get", get)
        return seen
    return install


class FakeRun:
    """Stands in for running PowerShell: replies with one Windows Location line."""
    def __init__(self, out):
        self.out, self.calls = out, []

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw))
        return subprocess.CompletedProcess(cmd, 0, stdout=self.out, stderr="")


def on_windows(monkeypatch, out):
    fake = FakeRun(out)
    monkeypatch.setattr(location, "IS_WINDOWS", True)
    monkeypatch.setattr(location, "laptop", lambda run=fake, _real=location.laptop: _real(run=run))
    return fake


def test_windows_location_is_read_hidden_and_cached(monkeypatch):
    fake = FakeRun("noise\nOK 6.6885 -1.6244 150\n")
    monkeypatch.setattr(location, "IS_WINDOWS", True)
    fix = location.laptop(run=fake)
    assert fix == {"lat": 6.6885, "lon": -1.6244, "accuracy": 150.0, "source": "laptop"}
    cmd, kw = fake.calls[0]
    assert cmd[0] == "powershell" and "GeoCoordinateWatcher" in cmd[-1] and kw["creationflags"] == 0x08000000
    assert location.laptop(run=fake) == fix and len(fake.calls) == 1           # asked once per 10 minutes


def test_windows_location_switched_off_is_told_apart(monkeypatch):
    monkeypatch.setattr(location, "IS_WINDOWS", True)
    assert location.laptop(run=FakeRun("DENIED\n")) is None and location.laptop_problem() == "off"
    location._LAPTOP.clear()
    assert location.laptop(run=FakeRun("UNKNOWN NoData\n")) is None and location.laptop_problem() == "unknown"
    location._LAPTOP.clear()

    def broken(cmd, **kw):
        raise FileNotFoundError("powershell")
    assert location.laptop(run=broken) is None and location.laptop_problem() == "failed"


def test_not_windows_never_runs_anything():
    def boom(*a, **k):
        raise AssertionError("ran a command")
    assert location.laptop(run=boom) is None


def test_weather_with_no_place_uses_the_laptops_location(monkeypatch, web):
    on_windows(monkeypatch, "OK 6.6885 -1.6244 150\n")
    seen = web({"bigdatacloud": KUMASI, "api.open-meteo.com": FORECAST})
    out = Weather(SkillContext(config={"user": {"location": "Accra"}})).run(days=1)
    assert out.startswith("Kumasi, Ashanti Region, Ghana now: 27.0°C")              # where I am, not my home town
    assert "where the laptop is, from Windows location" in out
    forecast = [p for u, p in seen if "open-meteo" in u][0]
    assert (forecast["latitude"], forecast["longitude"]) == (6.6885, -1.6244)
    assert not any("geocoding-api" in u for u, _ in seen)                          # no town-name lookup needed


def test_a_location_sent_from_the_phone_comes_first_while_recent(monkeypatch, web):
    on_windows(monkeypatch, "OK 5.6037 -0.1870 100\n")                              # the laptop is in Accra
    location.save_phone(4.8960, -1.7550, time.time() - 3600)                         # I'm in Takoradi
    web({"bigdatacloud": {"city": "Sekondi-Takoradi", "principalSubdivision": "Western Region", "countryName": "Ghana"},
         "api.open-meteo.com": FORECAST})
    out = Weather(SkillContext(config={})).run(days=1)
    assert out.startswith("Sekondi-Takoradi") and "from the location you sent on Telegram 60 min ago" in out
    location.save_phone(4.8960, -1.7550, time.time() - 7 * 3600)                     # too old now: the laptop
    assert location.here({})["source"] == "laptop"


def test_naming_the_place_still_wins_and_it_can_be_switched_off(monkeypatch, web):
    on_windows(monkeypatch, "OK 6.6885 -1.6244 150\n")
    web({"geocoding-api": {"results": [{"name": "Tamale", "country": "Ghana", "latitude": 9.4, "longitude": -0.8}]},
         "api.open-meteo.com": FORECAST})
    assert Weather(SkillContext(config={})).run(location="Tamale", days=1).startswith("Tamale, Ghana now")
    assert location.here({"user": {"use_device_location": False}}) is None


def test_location_off_in_windows_says_how_to_turn_it_on(monkeypatch, web):
    on_windows(monkeypatch, "DENIED\n")
    web({})
    with pytest.raises(SkillError) as e:
        Weather(SkillContext(config={})).run()
    assert "Privacy & security > Location" in str(e.value) and "Telegram" in str(e.value)


def test_no_town_name_service_still_gives_the_weather(monkeypatch, web):
    on_windows(monkeypatch, "OK 6.6885 -1.6244 150\n")
    web({"api.open-meteo.com": FORECAST})
    assert Weather(SkillContext(config={})).run(days=1).startswith("your location (6.69, -1.62) now")


def test_where_am_i(monkeypatch, web):
    on_windows(monkeypatch, "OK 6.6885 -1.6244 2500\n")
    web({"bigdatacloud": KUMASI})
    out = WhereAmI(SkillContext(config={})).run()
    assert out.startswith("Kumasi, Ashanti Region, Ghana (6.6885, -1.6244)") and "about 2.5 km" in out
    location._LAPTOP.clear()
    on_windows(monkeypatch, "UNKNOWN\n")
    with pytest.raises(SkillError, match="send their location on Telegram"):
        WhereAmI(SkillContext(config={"user": {"location": "Accra"}})).run()


def test_morning_brief_weather_uses_the_current_location(monkeypatch, web):
    from jarvis import morning_brief
    on_windows(monkeypatch, "OK 6.6885 -1.6244 150\n")
    web({"bigdatacloud": KUMASI, "api.open-meteo.com": FORECAST})
    import datetime as dt
    sections = morning_brief._sections(SkillContext(config={}), dt.datetime(2026, 12, 12, 7), 0)
    text = sections["weather"]()
    assert text.startswith("Kumasi") and "(" not in text.splitlines()[-1][:1]


# ---------- Telegram ----------
def test_telegram_location_is_saved_and_answered_with_the_weather(monkeypatch, web, tmp_path, memory, embedder):
    from test_telegram import FakeAPI, ME
    from jarvis.integrations.telegram import TelegramBot

    class App:
        cfg = {"telegram": {"allowed_user_ids": [ME]}}
    web({"bigdatacloud": KUMASI, "api.open-meteo.com": FORECAST})
    api = FakeAPI()
    bot = TelegramBot(App(), api, state_path=str(tmp_path / "tg.json"))
    now = time.time()
    bot.handle_update({"update_id": 1, "message": {"message_id": 1, "chat": {"id": ME, "type": "private"},
                       "from": {"id": ME}, "date": now, "location": {"latitude": 6.6885, "longitude": -1.6244}}})
    while bot.work_once(timeout=0.05):
        pass
    said = api.texts()[-1]
    assert said.startswith("📍 Got it: you're in Kumasi, Ashanti Region, Ghana") and "27.0°C" in said
    assert location.phone()["lat"] == 6.6885
    # sharing it live: the moving position updates quietly
    bot.handle_update({"update_id": 2, "edited_message": {"message_id": 1, "chat": {"id": ME, "type": "private"},
                       "from": {"id": ME}, "date": now, "edit_date": now + 60,
                       "location": {"latitude": 6.70, "longitude": -1.63}}})
    assert location.phone()["lat"] == 6.70 and len(api.texts()) == 1
    # a stranger's location is ignored
    bot.handle_update({"update_id": 3, "edited_message": {"message_id": 5, "chat": {"id": 999, "type": "private"},
                       "from": {"id": 999}, "date": now, "location": {"latitude": 1.0, "longitude": 1.0}}})
    assert location.phone()["lat"] == 6.70
