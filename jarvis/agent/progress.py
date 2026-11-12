"""Plain-words progress for what Tony is doing right now ("searching the web for ...", "reading Budget.pdf"), so the
user sees he's working instead of silence."""
from __future__ import annotations

PHRASES = {
    "web_search": "searching the web", "fetch_page": "reading a web page", "browse_web": "opening a web page",
    "read_document": "reading the document", "read_file": "reading the file", "list_dir": "looking in the folder",
    "search_files": "searching your files", "write_file": "writing the file", "move_file": "moving the file",
    "blog_draft": "writing the blog draft", "blog_draft_batch": "writing blog drafts", "blog_publish": "publishing the post",
    "blog_sync_drafts": "sending drafts to Blogger", "make_video": "making the video (this takes a few minutes)",
    "youtube_upload": "uploading to YouTube", "build_app": "starting the app build", "write_app_project": "writing the app's code",
    "calendar_events": "checking your calendar", "add_calendar_event": "adding it to your calendar",
    "weather": "checking the weather", "news": "getting the news", "find_remote_jobs": "searching job sites",
    "validate_idea": "researching the idea", "find_pain_points": "reading what people complain about online",
    "summarize_document": "reading and summarising", "overnight_job": "queueing the job", "learn_about": "adding it to my study list",
    "send_email": "sending the email", "check_email": "checking your email", "daily_briefing": "putting your brief together",
    "set_reminder": "setting the reminder", "add_task": "adding the task", "delete_task": "removing the task",
    "complete_task": "ticking off the task", "remember": "saving that", "create_skill": "writing a new skill",
    "run_python": "running some code", "look_at_screen": "looking at your screen", "browser_tabs": "checking your browser tabs",
    "browser_click": "clicking in the browser", "browser_type": "typing in the browser",
}


def describe(tool: str, args: dict | None = None) -> str:
    args = args or {}
    base = PHRASES.get(tool) or tool.replace("_", " ")
    detail = args.get("query") or args.get("topic") or args.get("path") or args.get("title") or args.get("url") or ""
    detail = str(detail).strip()
    if detail and tool in ("web_search", "read_document", "read_file", "list_dir", "find_remote_jobs", "validate_idea",
                           "blog_draft", "fetch_page", "browse_web", "learn_about"):
        if len(detail) > 60:
            detail = detail[:57] + "…"
        joiner = " for " if tool in ("web_search", "find_remote_jobs") else ": "
        return base + joiner + detail
    return base
