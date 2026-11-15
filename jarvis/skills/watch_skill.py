"""'Keep an eye on X and tell me when Y': a watch Tony keeps on a page until what the user is waiting for appears."""
from __future__ import annotations

from jarvis import watchers

from .base import Skill, SkillError


class WatchPage(Skill):
    name = "watch_page"
    description = ("KEEP WATCHING a page and tell the user when something happens on it: 'keep an eye on the earnings "
                   "page and let me know when AdSense approves it', 'tell me when my school results are out', 'watch "
                   "the comments page for new comments'. Tony checks the page every few hours in his Edge window, "
                   "messages them (with the page's exact words and a screenshot) the moment it happens, and can ring "
                   "them. Also lists or stops watches. Looking once is NOT watching: use this for 'keep an eye on', "
                   "'let me know when', 'monitor'.")
    keywords = ("keep an eye on watch monitor page let me know when tell me when notify me when alert me approved "
                "adsense approval earnings page check every hours until changes appears")
    triggers = (r"\b(keep an eye|keep (watching|checking)|monitor|watch)\b.{0,80}\b(page|site|portal|earnings|adsen[cs]e|"
                r"blog|comments?|results?|let me know|tell me)\b|\b(let me know|tell me|notify me|alert me|message me|"
                r"call me|inform me)\b.{0,20}\b(when|once|as soon as|the moment)\b.{0,80}\b(approv\w*|appears?|changes?|"
                r"shows?|ready|live|reviewed|accepted|rejected|out|posted|available|comes?)\b"
                r"|\b(stop|cancel) watching\b|\bwhat are you watching\b")
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["start", "list", "stop"], "default": "start"},
        "page": {"type": "string", "description": "the page to watch, as the user named it: 'the earnings page' "
                                                  "(Blogger), 'blogger comments', 'school portal', or an address"},
        "until": {"type": "string", "description": "what they're waiting for, in their words, e.g. 'AdSense approves "
                                                   "the blog'"},
        "every_hours": {"type": "number", "default": 3, "minimum": 0.25, "maximum": 48,
                        "description": "how often to check (default every 3 hours)"},
        "call_me": {"type": "boolean", "default": False, "description": "also ring them on Telegram when it happens"},
        "which": {"type": "string", "description": "action=stop: the watch's id, or words from it; empty = all"}}}

    def run(self, action: str = "start", page: str = "", until: str = "", every_hours: float = 3,
            call_me: bool = False, which: str = "") -> str:
        mem = self.ctx.memory
        if action == "list":
            return watchers.describe(mem)
        if action == "stop":
            gone = watchers.stop(mem, which)
            if not gone:
                return "I wasn't watching anything that matches. " + watchers.describe(mem)
            return "Stopped watching: " + "; ".join(f"{w['label']} (waiting for “{w['until']}”)" for w in gone) + "."
        if not page.strip() or not until.strip():
            raise SkillError("I need both the page to watch and what to wait for (e.g. page='the earnings page', "
                             "until='AdSense approves the blog')")
        try:
            label, url = watchers.resolve(self.ctx, page)
        except ValueError as e:
            raise SkillError(str(e)) from e
        w = watchers.new_watch(label, url, until, every_hours, call_me)
        res = watchers.check(self.ctx, w)                # look now, so the user hears what the page says today
        how = f"every {w['every_hours']:g} hours" + (" and ring you" if call_me else "")
        if res["state"] == "login":
            watchers.add(mem, w)
            return (f"I've started watching {label} for “{until}”, but right now it asks me to sign in, so I can't see "
                    f"it yet. Sign in once in my Edge window; I'll check {how}. (Tell the user exactly this.)")
        if res["state"] == "error":
            watchers.add(mem, w)
            return (f"I've started watching {label} for “{until}”, but my first look failed: {res['error']}. I'll keep "
                    f"checking {how}. (Tell the user exactly this.)")
        if res["met"] == "yes":
            return (f"It has already happened: {label} says “{res['evidence']}”. So there's nothing to wait for; I "
                    "didn't start a watch. (Tell the user exactly this.)")
        w["last_status"], w["fp"], w["checks"] = res.get("status") or "", res["fp"], 1
        watchers.add(mem, w)
        now = (f"Right now it says: “{res['status']}”." if res.get("status")
               else f"I read it just now ({res.get('title') or url}); it doesn't show that yet.")
        return (f"I'm now watching {label} ({res.get('url') or url}) for “{until}”. {now} I'll check it {how}, and "
                "the moment it happens I'll message you with the page's exact words and a screenshot. If the status "
                "changes in between (for example to 'needs attention'), I'll tell you that too. Say 'stop watching' "
                "to stop. (Tell the user exactly this.)")
