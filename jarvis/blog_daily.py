"""Daily blog job: pick today's top trending topics, draft posts, notify the user to approve.

Runs inside the Jarvis REPL at blog.daily_draft_time, or standalone from cron / Task Scheduler:
    jarvis blog-daily"""
from __future__ import annotations

import logging
import re

from jarvis.notify import desktop_notify
from jarvis.skills.base import SkillError
from jarvis.skills.blog import BlogDraftPost, BlogFindTopics

log = logging.getLogger(__name__)


def run_daily(ctx, notify=desktop_notify) -> list[str]:
    from jarvis.config import assistant_name
    name = assistant_name(ctx.config)
    cfg = ctx.config.get("blog", {})
    n = int(cfg.get("drafts_per_day", 1))
    region = cfg.get("region", "both")
    results = []
    try:
        topics = BlogFindTopics(ctx).topics(region, count=n + 3)  # spares in case a topic has no readable sources
        from jarvis.skills.blog import remember_topics
        remember_topics(ctx, topics)
    except SkillError as e:
        results.append(f"Couldn't find topics: {e}")
        notify(f"{name} blog", results[-1])
        return results
    drafter = BlogDraftPost(ctx)
    for t in topics:
        if len([r for r in results if r.startswith("Draft #")]) >= n:
            break
        try:
            out = drafter.run(topic=t["title"])
            results.append(out.splitlines()[0])
        except SkillError as e:
            log.warning("draft failed for %s: %s", t["title"], e)
    ready = [r for r in results if r.startswith("Draft #")]
    if ready:
        ids = ", ".join(re.findall(r"#(\d+)", " ".join(ready)))
        notify(f"{name}: blog draft ready", f"{ready[0][:150]} - open {name} and say 'review draft {ids.split(',')[0]}'")
    else:
        notify(f"{name} blog", "No draft today: couldn't read sources for the trending topics.")
    return results


def main(config_path=None) -> int:
    from jarvis.app import build_app

    app = build_app(config_path, learn=False)
    from jarvis.skills.base import SkillContext
    ctx = SkillContext(config=app.cfg, memory=app.memory, router=app.router)
    for line in run_daily(ctx):
        print(line)
    return 0
