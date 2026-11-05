"""Unit conversion via factor-to-base tables (offline, no deps)."""
from __future__ import annotations

from .base import Skill, SkillError

# category -> {unit: factor to base unit}
TABLES: dict[str, dict[str, float]] = {
    "length": {"m": 1, "km": 1000, "cm": 0.01, "mm": 0.001, "mi": 1609.344, "yd": 0.9144, "ft": 0.3048, "in": 0.0254, "nmi": 1852},
    "mass": {"kg": 1, "g": 0.001, "mg": 1e-6, "t": 1000, "lb": 0.45359237, "oz": 0.028349523125, "st": 6.35029318},
    "volume": {"l": 1, "ml": 0.001, "m3": 1000, "gal": 3.785411784, "qt": 0.946352946, "pt": 0.473176473,
               "cup": 0.2365882365, "floz": 0.0295735295625, "tbsp": 0.01478676478125, "tsp": 0.00492892159375, "ukgal": 4.54609},
    "area": {"m2": 1, "km2": 1e6, "cm2": 1e-4, "ha": 1e4, "acre": 4046.8564224, "ft2": 0.09290304, "mi2": 2589988.110336},
    "speed": {"m/s": 1, "km/h": 1 / 3.6, "mph": 0.44704, "knot": 0.514444},
    "time": {"s": 1, "ms": 0.001, "min": 60, "h": 3600, "day": 86400, "week": 604800, "year": 31557600},
    "data": {"b": 1, "kb": 1e3, "mb": 1e6, "gb": 1e9, "tb": 1e12, "kib": 1024, "mib": 1024**2, "gib": 1024**3, "tib": 1024**4, "bit": 0.125},
    "energy": {"j": 1, "kj": 1000, "cal": 4.184, "kcal": 4184, "wh": 3600, "kwh": 3.6e6},
    "pressure": {"pa": 1, "kpa": 1000, "bar": 1e5, "psi": 6894.757, "atm": 101325, "mmhg": 133.322},
}
ALIASES = {
    "meter": "m", "metre": "m", "meters": "m", "metres": "m", "kilometer": "km", "kilometre": "km", "kilometers": "km", "kms": "km",
    "centimeter": "cm", "centimeters": "cm", "millimeter": "mm", "mile": "mi", "miles": "mi", "yard": "yd", "yards": "yd",
    "foot": "ft", "feet": "ft", "inch": "in", "inches": "in", "kilogram": "kg", "kilograms": "kg", "kilo": "kg", "kilos": "kg",
    "gram": "g", "grams": "g", "tonne": "t", "tonnes": "t", "pound": "lb", "pounds": "lb", "lbs": "lb", "ounce": "oz", "ounces": "oz",
    "stone": "st", "liter": "l", "litre": "l", "liters": "l", "litres": "l", "milliliter": "ml", "millilitre": "ml",
    "gallon": "gal", "gallons": "gal", "cups": "cup", "tablespoon": "tbsp", "teaspoon": "tsp", "fl oz": "floz",
    "hectare": "ha", "hectares": "ha", "acres": "acre", "sq ft": "ft2", "square feet": "ft2", "sqm": "m2", "square meters": "m2",
    "kph": "km/h", "kmh": "km/h", "knots": "knot", "second": "s", "seconds": "s", "minute": "min", "minutes": "min",
    "hour": "h", "hours": "h", "hr": "h", "days": "day", "weeks": "week", "years": "year",
    "byte": "b", "bytes": "b", "kilobyte": "kb", "megabyte": "mb", "gigabyte": "gb", "terabyte": "tb",
    "calorie": "cal", "calories": "cal", "kilocalorie": "kcal", "kilocalories": "kcal",
    "celsius": "c", "°c": "c", "fahrenheit": "f", "°f": "f", "kelvin": "k",
}
TEMPS = {"c", "f", "k"}


def norm(u: str) -> str:
    u = u.strip().lower()
    return ALIASES.get(u, u)


def to_c(v: float, u: str) -> float:
    return {"c": v, "f": (v - 32) * 5 / 9, "k": v - 273.15}[u]


def from_c(v: float, u: str) -> float:
    return {"c": v, "f": v * 9 / 5 + 32, "k": v + 273.15}[u]


def convert(value: float, frm: str, to: str) -> float:
    f, t = norm(frm), norm(to)
    if f in TEMPS and t in TEMPS:
        return from_c(to_c(value, f), t)
    for table in TABLES.values():
        if f in table and t in table:
            return value * table[f] / table[t]
    known_f = f in TEMPS or any(f in tb for tb in TABLES.values())
    known_t = t in TEMPS or any(t in tb for tb in TABLES.values())
    if not known_f or not known_t:
        raise SkillError(f"unknown unit '{frm if not known_f else to}'")
    raise SkillError(f"can't convert {frm} to {to}: different kinds of quantity")


class UnitConvert(Skill):
    name = "unit_convert"
    description = "Convert between units: length, weight, volume, area, speed, time, data size, energy, pressure, temperature (°C/°F/K)."
    keywords = "convert units km miles kg pounds celsius fahrenheit litres gallons feet inches cooking"
    parameters = {
        "type": "object",
        "properties": {"value": {"type": "number"}, "from_unit": {"type": "string"}, "to_unit": {"type": "string"}},
        "required": ["value", "from_unit", "to_unit"],
    }

    def run(self, value: float, from_unit: str, to_unit: str) -> str:
        r = convert(value, from_unit, to_unit)
        return f"{value:g} {from_unit} = {r:.6g} {to_unit}"
