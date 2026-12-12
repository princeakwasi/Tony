"""Weather via Open-Meteo (free, no API key)."""
from __future__ import annotations

import json
import time
from typing import Any

from jarvis import location as whereabouts

from ._http import get_json
from .base import Skill, SkillError

WMO = {
    0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "freezing fog",
    51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 56: "freezing drizzle", 57: "freezing drizzle",
    61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "freezing rain",
    71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains",
    80: "light showers", 81: "showers", 82: "violent showers", 85: "snow showers", 86: "heavy snow showers",
    95: "thunderstorm", 96: "thunderstorm with hail", 99: "thunderstorm with heavy hail",
}


def geocode(place: str) -> dict[str, Any]:
    data = get_json("https://geocoding-api.open-meteo.com/v1/search", {"name": place, "count": 1, "format": "json"})
    results = data.get("results") or []
    if not results:
        raise SkillError(f"couldn't find a place called '{place}'")
    return results[0]


def place_label(g: dict[str, Any]) -> str:
    return ", ".join(x for x in (g.get("name"), g.get("admin1"), g.get("country")) if x)


_GUESS: dict[str, Any] = {}       # {"place": ..., "at": ...}: where the internet connection seems to be
GUESS_TTL = 6 * 3600


def guess_location() -> str:
    """The city the internet connection appears to be in (by IP address), or "" if that can't be told.
    Only ever a guess: mobile networks often show the capital rather than the town."""
    if _GUESS and time.time() - _GUESS["at"] < GUESS_TTL:
        return _GUESS["place"]
    place = ""
    for url, keys in (("https://ipapi.co/json/", ("city", "region", "country_name")),
                      ("https://ipwho.is/", ("city", "region", "country"))):
        try:
            d = get_json(url, timeout=6)
        except SkillError:
            continue
        if isinstance(d, dict) and d.get("city") and not d.get("error") and d.get("success", True) is not False:
            place = ", ".join(dict.fromkeys(str(d[k]) for k in keys if d.get(k)))
            break
    _GUESS.update(place=place, at=time.time())
    return place


class Weather(Skill):
    name = "weather"
    description = "Current weather and forecast (temperature, rain, wind) for a city or place. Use for 'will it rain', 'how hot is it'."
    parameters = {
        "type": "object",
        "properties": {
            "location": {"type": "string", "description": "city or place; omit for where the user is right now "
                                                          "(their phone's or the laptop's location, else their home)"},
            "days": {"type": "integer", "minimum": 1, "maximum": 7, "default": 3},
            "remember_as_home": {"type": "boolean", "default": False,
                                 "description": "true when the user says this is where they live / their home city: "
                                                "it's remembered and used whenever they don't name a place"},
        },
    }

    def run(self, location: str = "", days: int = 3, remember_as_home: bool = False) -> str:
        location = (location or "").strip()
        home = (self.ctx.config.get("user") or {}).get("location", "")
        note = ""
        if location and remember_as_home:
            g = geocode(location)           # only a place that exists is remembered
            self._save_home(location)
            note = f"(Saved {place_label(g)} as your home: I'll use it whenever you don't name a place.)"
        elif location:
            g = geocode(location)
        elif (fix := whereabouts.here(self.ctx.config)) is not None:   # where the user is right now
            name = whereabouts.place_name(fix["lat"], fix["lon"]) or f"your location ({fix['lat']:.2f}, {fix['lon']:.2f})"
            g = {"name": name, "latitude": fix["lat"], "longitude": fix["lon"]}
            note = f"(This is {whereabouts.describe(fix)}.)"
        elif home:
            g = geocode(home)
        else:
            guess = guess_location()
            off = whereabouts.OFF_HINT + " " if whereabouts.laptop_problem() == "off" else ""
            if not guess:
                raise SkillError(off + "I don't know where you are yet: ask the user which city or town (or to send "
                                 "their location on Telegram), then call weather with that location and "
                                 "remember_as_home=true so it's remembered")
            g = geocode(guess)
            note = (f"(I don't know where you are, so this is for {place_label(g)}, guessed from your internet "
                    "connection. Say this in your answer, and ask the user to tell you their town if it's wrong: "
                    "then call weather with it and remember_as_home=true. They can also send their location on "
                    "Telegram (paperclip > Location)." + (" " + off.strip() if off else "") + ")")
        out = self._forecast(g, days)
        return out + ("\n" + note if note else "")

    def _save_home(self, location: str) -> None:
        from jarvis.config import set_user_setting
        user = self.ctx.config.get("user")
        if not isinstance(user, dict):
            user = self.ctx.config["user"] = {}
        user["location"] = location          # in use straight away...
        try:
            set_user_setting("user.location", json.dumps(location))   # ...and kept after a restart (quoted: always text)
        except Exception as e:  # noqa: BLE001 - still works for this session
            raise SkillError(f"couldn't save the home location: {e}") from e

    def _forecast(self, g: dict[str, Any], days: int) -> str:
        d = get_json("https://api.open-meteo.com/v1/forecast", {
            "latitude": g["latitude"], "longitude": g["longitude"], "timezone": "auto", "forecast_days": days,
            "current": "temperature_2m,apparent_temperature,relative_humidity_2m,precipitation,weather_code,wind_speed_10m",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
        })
        c = d["current"]
        lines = [
            f"{place_label(g)} now: {c['temperature_2m']}°C (feels {c['apparent_temperature']}°C), "
            f"{WMO.get(c['weather_code'], 'unknown')}, humidity {c['relative_humidity_2m']}%, wind {c['wind_speed_10m']} km/h"
        ]
        dl = d["daily"]
        for i, day in enumerate(dl["time"]):
            rain = dl["precipitation_probability_max"][i]
            lines.append(
                f"{day}: {WMO.get(dl['weather_code'][i], 'unknown')}, {dl['temperature_2m_min'][i]}–{dl['temperature_2m_max'][i]}°C"
                + (f", {rain}% chance of rain" if rain is not None else "")
            )
        return "\n".join(lines)
