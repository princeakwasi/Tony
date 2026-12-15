"""'Can you hear me?' / 'are you listening?' / 'stop listening' / 'start listening': his own ears (jarvis/ears.py)."""
from __future__ import annotations

from .base import Skill, SkillError

TRIGGERS = (r"\b(can|do|could) you (hear|listen)\b|\bare you (listening|hearing)\b|\b(stop|start|resume|pause|keep)\s+listening\b"
            r"|\bhey tony\b[^.?!\n]{0,40}\b(work|hear|respond)\w*|\b(mute|unmute)\b|\bmic(rophone)?\b[^.?!\n]{0,30}\b(on|off|work\w*)\b")


class VoiceListening(Skill):
    name = "voice_listening"
    description = ("Whether you can hear the user's voice through the laptop's microphone by yourself (they say 'Hey Tony' "
                   "or just your name, with no browser and no Space bar), and muting or resuming it: action='status' "
                   "(are you listening? can you hear me?), 'pause' (stop listening), 'resume' (start listening again).")
    keywords = ("listening hear me microphone mic hey tony wake word voice mute unmute stop listening start listening "
                "can you hear me are you listening ears")
    triggers = TRIGGERS
    direct = r"\b(can you hear me|are you (listening|hearing me)|do you hear me)\b"
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["status", "pause", "resume"], "default": "status"}}}

    def run(self, action: str = "status") -> str:
        from jarvis import ears
        e = ears.current()
        if e is None:
            if ears.settings(self.ctx.config or {})["enabled"]:
                return "I'm not listening through the microphone yet; I may still be starting. Ask me again in a minute."
            return ("I'm not listening through the microphone by myself: that is switched off in my settings "
                    "(voice.listen.enabled). The dashboard page can listen while it's open.")
        if action == "pause":
            e.mute(60 * 24 * 365)
            return "Okay, I've stopped listening. Say \"start listening\" here (or use the Hey Tony switch on the dashboard) and I'll hear you again."
        if action == "resume":
            e.unmute()
            return f"Done, I'm listening again: just say \"Hey {e.name}\"."
        st = e.status()
        if st["muted"]:
            return "No: I'm muted. Say \"start listening\" and I'll hear you again."
        if st["state"] in ("listening", "busy"):
            return (f"Yes. I'm listening through the microphone right now: say \"Hey {e.name}\" or just \"{e.name}\" from "
                    "wherever you are, no dashboard or Space bar needed. What you say is only checked on this computer "
                    "until you call me.")
        if st["state"] == "setting up":
            return f"Not quite yet: I'm getting my ears ready ({st['note'] or 'one moment'})."
        raise SkillError(f"I can't hear you at the moment ({st['state']}): {st['note'] or 'no reason given'}")
