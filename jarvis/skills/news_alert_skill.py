"""'Tell me when there's news about X': a news alert Tony checks every few hours (see jarvis/news_alerts.py)."""
from __future__ import annotations

from jarvis import news_alerts

from .base import Skill, SkillError


class NewsAlert(Skill):
    name = "news_alert"
    description = ("NEWS ALERTS on a topic: 'tell me when there's news about the cedi', 'alert me about Attijariwafa "
                   "news', 'follow news on Ghana elections'. Tony checks the news every few hours (6 unless they say) "
                   "and messages the user each NEW story with its link. Also lists alerts, stops them, or changes how "
                   "often one is checked. For one look at today's headlines use `news`; for a page (not news) use "
                   "watch_page.")
    keywords = "news alert alerts follow topic notify me when news about headlines story stories breaking keep me posted"
    triggers = (r"\bnews\b.{0,40}\b(alert|alerts|follow|keep me posted|notify|tell me|let me know|watch)\b|"
                r"\b(alert|notify|tell|update) me\b.{0,40}\bnews\b|\bfollow\b.{0,30}\bnews\b|\bnews alerts?\b")
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["start", "list", "stop", "change"], "default": "start"},
        "topic": {"type": "string", "description": "what to follow, in the user's words, e.g. 'cedi exchange rate'"},
        "every_hours": {"type": "number", "minimum": 1, "maximum": 72,
                        "description": "how often to check (default 6 hours)"},
        "which": {"type": "string", "description": "stop/change: the alert's id or words from its topic; empty = all"}}}

    def run(self, action: str = "start", topic: str = "", every_hours: float | None = None, which: str = "") -> str:
        mem = self.ctx.memory
        if action == "list":
            return news_alerts.describe(mem)
        if action == "stop":
            gone = news_alerts.stop(mem, which or topic)
            if not gone:
                return "No news alert matches that. " + news_alerts.describe(mem)
            return "Stopped: " + ", ".join(f"“{r['topic']}”" for r in gone) + "."
        if action == "change":
            want = (which or topic).strip().lower()
            hit = [r for r in news_alerts.load(mem) if not want or want == r["id"] or want in r["topic"].lower()]
            if not hit:
                return "No news alert matches that. " + news_alerts.describe(mem)
            if every_hours is None:
                raise SkillError("say how often to check (every_hours)")
            rows = [news_alerts.add(mem, r["topic"], every_hours) for r in hit]
            return "Changed: " + "; ".join(f"“{r['topic']}” is now checked {news_alerts.every(r['every_hours'])}"
                                           for r in rows) + "."
        if not topic.strip():
            raise SkillError("say what news to follow (topic)")
        r = news_alerts.add(mem, topic, every_hours or 6)
        return (f"News alert set: I'll check for news on “{r['topic']}” {news_alerts.every(r['every_hours'])} and "
                "message you each new story with its link (stories already out now aren't sent again). Say 'stop the "
                f"{r['topic']} alert' to end it. (Tell the user exactly this.)")
