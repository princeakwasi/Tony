from __future__ import annotations

import datetime as dt
import re

from jarvis.memory.personal import personal

from .base import Skill, SkillError


def _norm_birthday(b: str | None) -> str | None:
    if not b:
        return b
    b = b.strip()
    for fmt, out in (("%Y-%m-%d", "%Y-%m-%d"), ("%m-%d", "%m-%d"), ("%d %B", "%m-%d"), ("%d %b", "%m-%d"),
                     ("%B %d", "%m-%d"), ("%d %B %Y", "%Y-%m-%d"), ("%d/%m/%Y", "%Y-%m-%d")):
        text = b.title() if "%b" in fmt.lower() else b
        if "%Y" not in fmt:  # parse with a leap year so Feb 29 works and no year-less strptime
            text, fmt = f"{text} 2000", f"{fmt} %Y"
        try:
            return dt.datetime.strptime(text, fmt).strftime(out)
        except ValueError:
            continue
    raise SkillError(f"can't read birthday '{b}'; use YYYY-MM-DD or MM-DD")


def fmt_contact(c: dict) -> str:
    bits = [f"email {c['email']}" if c["email"] else "", f"phone {c['phone']}" if c["phone"] else "",
            f"birthday {c['birthday']}" if c["birthday"] else ""]
    return f"{c['name']}: " + ", ".join(b for b in bits if b) + (f"\n  {c['notes']}" if c["notes"] else "")


class SaveContact(Skill):
    name = "save_contact"
    description = "Save or update a person in the user's contacts: email, phone, birthday, notes (how they know them, preferences)."
    keywords = "contact save person phone number email address birthday friend colleague"
    parameters = {
        "type": "object",
        "properties": {
            "name": {"type": "string"}, "email": {"type": "string"}, "phone": {"type": "string"},
            "birthday": {"type": "string", "description": "YYYY-MM-DD or MM-DD"}, "notes": {"type": "string"},
        },
        "required": ["name"],
    }

    def run(self, name: str, email: str | None = None, phone: str | None = None, birthday: str | None = None, notes: str | None = None) -> str:
        if email and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
            raise SkillError(f"'{email}' doesn't look like an email address")
        cid, created = personal(self.ctx.memory).save_contact(name.strip(), email=email, phone=phone,
                                                              birthday=_norm_birthday(birthday), notes=notes)
        return f"{'Saved' if created else 'Updated'} contact {name}."


class FindContact(Skill):
    name = "find_contact"
    description = "Look up a person in the user's contacts to get their email, phone, birthday or notes (e.g. before sending an email)."
    keywords = "contact who is phone number email address of find person"
    parameters = {"type": "object", "properties": {"query": {"type": "string", "description": "name, email or phone fragment"}}, "required": ["query"]}

    def run(self, query: str) -> str:
        cs = personal(self.ctx.memory).find_contacts(query)
        return "\n".join(fmt_contact(c) for c in cs[:20]) or f"No contact matching '{query}'."


class UpcomingBirthdays(Skill):
    name = "upcoming_birthdays"
    description = "List contacts with birthdays in the next N days."
    keywords = "birthday birthdays upcoming celebrate anniversary"
    parameters = {"type": "object", "properties": {"days": {"type": "integer", "minimum": 1, "maximum": 366, "default": 30}}}

    def run(self, days: int = 30) -> str:
        today = dt.date.today()
        out = []
        for c in personal(self.ctx.memory).all_contacts():
            if not c["birthday"]:
                continue
            mm, dd = map(int, c["birthday"][-5:].split("-"))
            for year in (today.year, today.year + 1):
                try:
                    nxt = dt.date(year, mm, dd)
                except ValueError:  # Feb 29 in a non-leap year
                    nxt = dt.date(year, 3, 1)
                if nxt >= today:
                    break
            delta = (nxt - today).days
            if delta <= days:
                age = f", turning {year - int(c['birthday'][:4])}" if len(c["birthday"]) == 10 else ""
                out.append((delta, f"{c['name']}: {nxt:%a %d %b}" + (" (today!)" if delta == 0 else f" (in {delta} days)") + age))
        return "\n".join(s for _, s in sorted(out)) or f"No birthdays in the next {days} days."
