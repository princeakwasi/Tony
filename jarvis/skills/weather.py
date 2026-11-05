"""Weather via Open-Meteo (free, no API key)."""
from __future__ import annotations

from typing import Any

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


class Weather(Skill):
    name = "weather"
    description = "Current weather and forecast (temperature, rain, wind) for a city or place. Use for 'will it rain', 'how hot is it'."
    parameters = {
        "type": "object",
        "properties": {
            "location": {"type": "string", "description": "city or place; omit to use the user's home location"},
            "days": {"type": "integer", "minimum": 1, "maximum": 7, "default": 3},
        },
    }

    def run(self, location: str = "", days: int = 3) -> str:
        location = location or self.ctx.config.get("user", {}).get("location", "")
        if not location:
            raise SkillError("no location given and no user.location in config; ask the user where")
        g = geocode(location)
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
