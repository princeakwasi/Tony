"""Smart home: Tony works the user's Alexa (and Home Assistant, if they run one).

Amazon gives other programs no way to control Alexa devices directly. The standard way around it is Voice Monkey
(voicemonkey.io, a free Alexa skill): in the Alexa app you make a Routine ("when Voice Monkey 'lights-on' is
triggered, turn on the living-room lights"), and Tony triggers it over the internet. Voice Monkey can also make an
Echo SPEAK a message ("announce"). Tony needs its API token (jarvis secret VOICEMONKEY_TOKEN) and, in config
smart_home.routines, which Voice Monkey device starts which routine:

    smart_home:
      echo: kitchen-echo                 # the Voice Monkey speaker that speaks announcements
      routines:
        living room lights on: lights-on
        living room lights off: lights-off

Home Assistant (home-assistant.io), if the user has one: smart_home.home_assistant_url + jarvis secret
HOME_ASSISTANT_TOKEN, then routines can name HA services instead: "fan on: ha:switch.turn_on:switch.bedroom_fan".

None of this was tried against a real Alexa/Voice Monkey account from the build machine (its addresses are set in
smart_home.voice_monkey_url, so a changed endpoint is a config edit)."""
from __future__ import annotations

import logging
import os
import re

import httpx

log = logging.getLogger(__name__)

VOICE_MONKEY = "https://api-v2.voicemonkey.io"
RISKY = re.compile(r"\b(unlock|lock|door|garage|gate|alarm|security|oven|heater|stove)\b", re.I)


class SmartHomeError(RuntimeError):
    pass


KV = "smart_home"                 # what the user told Tony in chat (routine names, their Echo), on top of config


def with_saved(cfg: dict, memory) -> dict:
    """The config with what the user told Tony in chat added (their own words win)."""
    import json
    try:
        saved = json.loads(memory.kv_get(KV, "{}") or "{}") if memory is not None else {}
    except (ValueError, AttributeError):
        saved = {}
    sh = dict((cfg or {}).get("smart_home") or {})
    sh["routines"] = {**(sh.get("routines") or {}), **(saved.get("routines") or {})}
    if saved.get("echo"):
        sh["echo"] = saved["echo"]
    return {**(cfg or {}), "smart_home": sh}


def remember(memory, routine: str = "", target: str = "", echo: str = "") -> None:
    import json
    try:
        saved = json.loads(memory.kv_get(KV, "{}") or "{}")
    except (ValueError, AttributeError):
        saved = {}
    if routine and target:
        saved.setdefault("routines", {})[" ".join(routine.lower().split())] = target.strip()
    if echo:
        saved["echo"] = echo.strip()
    memory.kv_set(KV, json.dumps(saved))


def settings(cfg: dict) -> dict:
    sh = dict((cfg or {}).get("smart_home") or {})
    sh["routines"] = {str(k).strip().lower(): str(v).strip() for k, v in (sh.get("routines") or {}).items() if v}
    return sh


def _words(s: str) -> set[str]:
    stop = {"the", "a", "an", "my", "please", "turn", "switch", "in", "of", "to", "tony", "can", "you"}
    return {w for w in re.findall(r"[a-z0-9]+", (s or "").lower()) if w not in stop}


def find_routine(cfg: dict, what: str) -> tuple[str, str] | None:
    """The configured routine that best matches what the user asked ('lights on in the living room'). -> (name, target)."""
    routines = settings(cfg)["routines"]
    want = _words(what)
    best, score = None, 0.0
    for name, target in routines.items():
        have = _words(name)
        if not have:
            continue
        hit = len(want & have) / len(have)
        on_off = {"on", "off", "open", "close", "start", "stop"}
        if (want & on_off) and (have & on_off) and not (want & have & on_off):
            continue                                           # "lights on" must never run "lights off"
        if hit > score:
            best, score = (name, target), hit
    return best if score >= 0.6 else None


def _vm_token() -> str:
    tok = (os.environ.get("VOICEMONKEY_TOKEN") or "").strip()
    if not tok:
        raise SmartHomeError("I'm not connected to your Alexa yet: it needs a Voice Monkey token (see 'smart home setup')")
    return tok


def _vm(cfg: dict, path: str, params: dict) -> None:
    base = (settings(cfg).get("voice_monkey_url") or VOICE_MONKEY).rstrip("/")
    r = httpx.get(f"{base}/{path}", params={"token": _vm_token(), **params}, timeout=15)
    if r.status_code != 200:
        raise SmartHomeError(f"Voice Monkey answered HTTP {r.status_code}: {r.text[:150]}")
    try:
        body = r.json()
    except ValueError:
        body = {}
    if isinstance(body, dict) and body.get("success") is False:
        raise SmartHomeError(f"Voice Monkey refused it: {str(body.get('error') or body)[:150]}")


def _ha(cfg: dict, domain: str, service: str, entity: str) -> None:
    url = (settings(cfg).get("home_assistant_url") or "").rstrip("/")
    tok = (os.environ.get("HOME_ASSISTANT_TOKEN") or "").strip()
    if not url or not tok:
        raise SmartHomeError("Home Assistant isn't set up (smart_home.home_assistant_url + HOME_ASSISTANT_TOKEN)")
    r = httpx.post(f"{url}/api/services/{domain}/{service}", json={"entity_id": entity}, timeout=15,
                   headers={"Authorization": f"Bearer {tok}"})
    if r.status_code not in (200, 201):
        raise SmartHomeError(f"Home Assistant answered HTTP {r.status_code}: {r.text[:150]}")


def run_routine(cfg: dict, target: str) -> str:
    """Start one routine target: a Voice Monkey device id, or 'ha:domain.service:entity'."""
    if target.startswith("ha:"):
        try:
            _, svc, entity = target.split(":", 2)
            domain, service = svc.split(".", 1)
        except ValueError as e:
            raise SmartHomeError(f"'{target}' isn't 'ha:domain.service:entity'") from e
        _ha(cfg, domain, service, entity)
        return "Home Assistant"
    _vm(cfg, "trigger", {"device": target})
    return "Alexa"


def announce(cfg: dict, text: str, speaker: str = "") -> None:
    device = speaker.strip() or str(settings(cfg).get("echo") or "").strip()
    if not device:
        raise SmartHomeError("I don't know which Echo should speak: set smart_home.echo to its Voice Monkey speaker id")
    _vm(cfg, "announcement", {"device": device, "text": text[:400]})


def describe(cfg: dict) -> str:
    sh = settings(cfg)
    connected = bool(os.environ.get("VOICEMONKEY_TOKEN")) or bool(sh.get("home_assistant_url")
                                                                    and os.environ.get("HOME_ASSISTANT_TOKEN"))
    lines = ["Connected." if connected else "Not connected yet (see 'smart home setup')."]
    if sh["routines"]:
        lines.append("What I can do: " + "; ".join(sh["routines"]))
    else:
        lines.append("No routines set up yet.")
    if sh.get("echo"):
        lines.append(f"Announcements go to: {sh['echo']}")
    return " ".join(lines)


SETUP = """To let Tony work your Alexa (about 10 minutes, once):
1. In the Alexa app: More > Skills & Games, search "Voice Monkey", enable it and link your account.
2. On voicemonkey.io (sign in with Amazon): Dashboard > API: copy your API token. On the laptop run:
   jarvis secret VOICEMONKEY_TOKEN   (and paste it there, not in chat)
3. On voicemonkey.io make a "device" for each thing Tony should do, e.g. lights-on and lights-off.
4. In the Alexa app make a Routine for each: When this happens > Smart Home > Voice Monkey "lights-on" > Action:
   turn on your living-room lights.
5. Tell Tony the names, e.g. "smart home: living room lights on is lights-on". For him to SPEAK on an Echo,
   also tell him your Echo's Voice Monkey speaker name ("my echo is kitchen-echo")."""
