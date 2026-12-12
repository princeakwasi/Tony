"""Alexa / smart home: 'turn on the living room lights', 'tell the kitchen Echo dinner is ready'."""
from __future__ import annotations

from jarvis import smart_home as sh

from .base import Skill, SkillError


class SmartHome(Skill):
    name = "smart_home"
    description = ("Work the user's ALEXA / smart home: run an Alexa routine ('turn on the living room lights', 'switch "
                   "off the fan'), make their Echo SPEAK a message ('tell the kitchen Echo dinner is ready'), list what "
                   "Tony can control, save a new routine name or their Echo ('living room lights on is lights-on', 'my "
                   "echo is kitchen-echo'), or explain how to connect Alexa (action=setup). Works through the Voice "
                   "Monkey Alexa skill (or Home Assistant).")
    keywords = ("alexa echo smart home lights light lamp fan plug switch turn on off routine announce speaker tv "
                "aircon ac voice monkey home assistant bulb")
    triggers = r"\b(alexa|echo|smart ?home|voice ?monkey|home ?assistant)\b|\b(lights?|lamp|fan|plug|bulb|aircon)\b.{0,20}\b(on|off)\b|\bturn (on|off)\b.{0,30}\b(lights?|lamp|fan|plug|tv|aircon)\b"
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["do", "announce", "list", "save", "setup"], "default": "do",
                   "description": "do = run a routine; announce = an Echo speaks `text`; save = remember a routine "
                                  "name -> Voice Monkey device (routine + device) or their Echo (echo)"},
        "what": {"type": "string", "description": "do: what to do, in the user's words ('living room lights on')"},
        "text": {"type": "string", "description": "announce: what the Echo should say"},
        "routine": {"type": "string", "description": "save: the name the user uses, e.g. 'living room lights on'"},
        "device": {"type": "string", "description": "save: the Voice Monkey device id that starts it, e.g. 'lights-on'"},
        "echo": {"type": "string", "description": "save/announce: the Echo's Voice Monkey speaker id"}}}

    def is_risky(self, args: dict) -> bool:
        return args.get("action", "do") == "do" and bool(sh.RISKY.search(str(args.get("what") or "")))

    def describe_call(self, args: dict) -> str:
        if args.get("action") == "announce":
            return f"make your Echo say “{args.get('text', '')}”"
        return f"Alexa: {args.get('what', 'run a routine')}"

    def run(self, action: str = "do", what: str = "", text: str = "", routine: str = "", device: str = "",
            echo: str = "") -> str:
        cfg = sh.with_saved(self.ctx.config or {}, self.ctx.memory)
        if action == "setup":
            return sh.SETUP + "\n\n(Give the user these steps as they are.)"
        if action == "list":
            return sh.describe(cfg)
        if action == "save":
            if not (routine and device) and not echo:
                raise SkillError("say the routine name and its Voice Monkey device (routine + device), or the Echo (echo)")
            sh.remember(self.ctx.memory, routine, device, echo)
            done = []
            if routine and device:
                done.append(f"“{routine}” now starts Voice Monkey device {device}")
            if echo:
                done.append(f"announcements go to {echo}")
            return "Saved: " + "; ".join(done) + "."
        try:
            if action == "announce":
                if not text.strip():
                    raise SkillError("say what the Echo should say (text)")
                sh.announce(cfg, text, echo)
                return f"Your Echo is saying: “{text}”."
            hit = sh.find_routine(cfg, what)
            if hit is None:
                known = "; ".join(sh.settings(cfg)["routines"]) or "none set up yet"
                raise SkillError(f"I have no Alexa routine for “{what}” (what I can do: {known}). To add one, make a "
                                 "Voice Monkey device and an Alexa routine for it, then tell me its name ("
                                 "action=setup has the steps). Tell the user exactly this.")
            name, target = hit
            via = sh.run_routine(cfg, target)
            return (f"Done: asked {via} to run “{name}”. (I can't see the device itself, so tell the user it was sent, "
                    "not that the light is now on.)")
        except sh.SmartHomeError as e:
            raise SkillError(str(e) + (". Steps: " + sh.SETUP if "Voice Monkey token" in str(e) else "")) from e
