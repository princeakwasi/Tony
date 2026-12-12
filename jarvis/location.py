"""Where the user is right now, for the weather and anything else that means 'here': the location they last sent from
their phone on Telegram (while it's recent), else where the laptop is according to Windows Location. Neither ->
None, and callers fall back to the home town they were told, then a guess from the internet connection."""
from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
import time
from typing import Any, Callable

from jarvis.config import user_config_path

log = logging.getLogger(__name__)

PHONE_FRESH = 6 * 3600      # a location sent from the phone counts as "where you are" for this long
LAPTOP_TTL = 10 * 60        # a laptop doesn't move fast: ask Windows at most this often (failures too)
IS_WINDOWS = os.name == "nt"

# Windows Location through .NET's GeoCoordinateWatcher (part of Windows PowerShell 5.1: nothing to install). It
# prints one line: "OK <lat> <lon> <accuracy in metres>", "DENIED" (location is off for desktop apps) or "UNKNOWN".
PS_SCRIPT = r"""
$ProgressPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Device
$w = New-Object System.Device.Location.GeoCoordinateWatcher([System.Device.Location.GeoPositionAccuracy]::High)
$null = $w.TryStart($false, [TimeSpan]::FromSeconds(10))
$end = (Get-Date).AddSeconds(10)
while ($w.Permission -ne 'Denied' -and $w.Position.Location.IsUnknown -and (Get-Date) -lt $end) { Start-Sleep -Milliseconds 250 }
$l = $w.Position.Location
$c = [cultureinfo]::InvariantCulture
if ($w.Permission -eq 'Denied') { 'DENIED' }
elseif ($l.IsUnknown) { 'UNKNOWN ' + $w.Status }
else { 'OK ' + $l.Latitude.ToString($c) + ' ' + $l.Longitude.ToString($c) + ' ' + $l.HorizontalAccuracy.ToString($c) }
$w.Stop(); $w.Dispose()
"""

_LAPTOP: dict[str, Any] = {}     # {"at": time, "fix": {...} | None, "why": "off" | "unknown" | "failed" | ""}
_NAMES: dict[tuple[float, float], str] = {}
_lock = threading.Lock()

OFF_HINT = ("Windows location is off, so I can't tell where the laptop is: turn on Settings > Privacy & security > "
            "Location, and 'Let desktop apps access your location' on the same page.")


def enabled(cfg: dict | None) -> bool:
    return (((cfg or {}).get("user") or {}).get("use_device_location", True)) is not False


# ---- the phone (a location sent on Telegram) ------------------------------------------------------
def _phone_file():
    return user_config_path().parent / "phone_location.json"


def save_phone(lat: float, lon: float, at: float | None = None) -> None:
    p = _phone_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"lat": float(lat), "lon": float(lon), "at": float(at or time.time())}), encoding="utf-8")
    os.replace(tmp, p)


def phone(max_age: float = PHONE_FRESH) -> dict | None:
    try:
        d = json.loads(_phone_file().read_text(encoding="utf-8"))
        lat, lon, at = float(d["lat"]), float(d["lon"]), float(d["at"])
    except Exception:
        return None
    if time.time() - at > max_age:
        return None
    return {"lat": lat, "lon": lon, "at": at, "source": "phone"}


# ---- the laptop (Windows Location) -----------------------------------------------------------------
def laptop(run: Callable[..., Any] = subprocess.run) -> dict | None:
    """Where Windows says the laptop is (from nearby Wi-Fi networks, or GPS if it has one), or None."""
    if not IS_WINDOWS:
        return None
    with _lock:
        if _LAPTOP and time.time() - _LAPTOP["at"] < LAPTOP_TTL:
            return _LAPTOP["fix"]
        fix, why = None, "failed"
        try:
            p = run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", PS_SCRIPT],
                    capture_output=True, text=True, timeout=25, creationflags=0x08000000)   # CREATE_NO_WINDOW
            lines = [ln.strip() for ln in (p.stdout or "").splitlines() if ln.strip()]
            last = lines[-1] if lines else ""
            if last.startswith("OK "):
                lat, lon, acc = (float(x) for x in last.split()[1:4])
                if -90 <= lat <= 90 and -180 <= lon <= 180 and (lat, lon) != (0.0, 0.0):
                    fix, why = {"lat": lat, "lon": lon, "accuracy": acc, "source": "laptop"}, ""
            elif last == "DENIED":
                why = "off"
            elif last.startswith("UNKNOWN"):
                why = "unknown"
            else:
                log.info("windows location: unexpected reply %r %r", last[:120], (p.stderr or "")[:200])
        except Exception as e:  # noqa: BLE001 - no location is a normal answer
            log.info("windows location: couldn't ask: %s", e)
        _LAPTOP.update(at=time.time(), fix=fix, why=why)
        return fix


def laptop_problem() -> str:
    """Why the last Windows Location check gave nothing: "off", "unknown", "failed" or ""."""
    return _LAPTOP.get("why", "") if _LAPTOP else ""


# ---- together ------------------------------------------------------------------------------------
def here(cfg: dict | None) -> dict | None:
    """The best current location: the phone's (if sent recently), else the laptop's. None if neither is known."""
    if not enabled(cfg):
        return None
    return phone() or laptop()


def place_name(lat: float, lon: float) -> str:
    """'Kumasi, Ashanti, Ghana' for a position, or "" if no service could say."""
    from jarvis.skills._http import get_json
    from jarvis.skills.base import SkillError
    key = (round(lat, 2), round(lon, 2))
    if key in _NAMES:
        return _NAMES[key]
    name = ""
    try:
        d = get_json("https://api.bigdatacloud.net/data/reverse-geocode-client",
                     {"latitude": lat, "longitude": lon, "localityLanguage": "en"}, timeout=8)
        parts = (d.get("city") or d.get("locality"), d.get("principalSubdivision"), d.get("countryName"))
        name = ", ".join(dict.fromkeys(str(x) for x in parts if x))
    except (SkillError, AttributeError):
        pass
    if not name:
        try:
            d = get_json("https://nominatim.openstreetmap.org/reverse",
                         {"lat": lat, "lon": lon, "format": "jsonv2", "zoom": 10, "accept-language": "en"}, timeout=8)
            a = (d or {}).get("address") or {}
            parts = (a.get("city") or a.get("town") or a.get("village") or a.get("county"), a.get("state"), a.get("country"))
            name = ", ".join(dict.fromkeys(str(x) for x in parts if x))
        except (SkillError, AttributeError):
            pass
    if name:
        _NAMES[key] = name
    return name


def describe(fix: dict) -> str:
    """Where a position came from, in words: 'from the location you sent on Telegram 2 h ago'."""
    if fix.get("source") == "phone":
        mins = max(0, int((time.time() - fix.get("at", time.time())) // 60))
        ago = "just now" if mins < 2 else f"{mins} min ago" if mins < 90 else f"{round(mins / 60)} h ago"
        return f"from the location you sent on Telegram {ago}"
    return "where the laptop is, from Windows location"
