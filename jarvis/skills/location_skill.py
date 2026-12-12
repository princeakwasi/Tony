"""'Where am I?': the user's current location, from their phone (sent on Telegram) or the laptop (Windows)."""
from __future__ import annotations

from jarvis import location as whereabouts

from .base import Skill, SkillError


class WhereAmI(Skill):
    name = "where_am_i"
    description = ("Where the user is right now: the town from the location they last sent on Telegram, or where the "
                   "laptop is (Windows location). Use for 'where am I', 'what town is this', and before anything "
                   "that needs their current place.")
    keywords = "where am i my location current place town city here gps"
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        if not whereabouts.enabled(self.ctx.config):
            raise SkillError("using the user's location is switched off (user.use_device_location: false)")
        fix = whereabouts.here(self.ctx.config)
        if fix is None:
            home = (self.ctx.config.get("user") or {}).get("location", "")
            why = (whereabouts.OFF_HINT + " " if whereabouts.laptop_problem() == "off" else "")
            raise SkillError(why + "I can't tell where the user is right now. They can send their location on Telegram "
                             "(paperclip > Location)" + (f"; their home town is {home}" if home else ""))
        place = whereabouts.place_name(fix["lat"], fix["lon"])
        near = f"{place} " if place else ""
        acc = fix.get("accuracy")
        within = f", accurate to about {acc / 1000:.1f} km" if acc and acc >= 1000 else (
            f", accurate to about {int(acc)} m" if acc else "")
        return f"{near}({fix['lat']:.4f}, {fix['lon']:.4f}), {whereabouts.describe(fix)}{within}."
