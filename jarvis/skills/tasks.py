from __future__ import annotations

import datetime as dt

from jarvis.memory.personal import personal

from .base import Skill, SkillError
from .time_tools import _parse_date

PRIORITIES = ["low", "normal", "high"]


def _due(s: str | None) -> str | None:
    return _parse_date(s, "due").isoformat() if s else None


def fmt_task(t: dict) -> str:
    today = dt.date.today().isoformat()
    flags = []
    if t["due"]:
        flags.append(("OVERDUE " if t["due"] < today and not t["done"] else "") + f"due {t['due']}")
    if t["priority"] != "normal":
        flags.append(t["priority"])
    if t["project"]:
        flags.append(f"#{t['project']}")
    box = "[x]" if t["done"] else "[ ]"
    return f"{box} {t['id']}. {t['title']}" + (f"  ({', '.join(flags)})" if flags else "") + (f"\n      {t['notes']}" if t["notes"] else "")


class AddTask(Skill):
    name = "add_task"
    description = "Add a task/to-do to the user's task list, with optional due date (YYYY-MM-DD, 'today', 'tomorrow'), priority and project."
    keywords = "task todo to-do add need to must deadline assignment project"
    parameters = {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "due": {"type": "string"},
            "priority": {"type": "string", "enum": PRIORITIES, "default": "normal"},
            "project": {"type": "string", "default": ""},
            "notes": {"type": "string", "default": ""},
        },
        "required": ["title"],
    }

    def run(self, title: str, due: str | None = None, priority: str = "normal", project: str = "", notes: str = "") -> str:
        tid = personal(self.ctx.memory).add_task(title, _due(due), priority, project, notes)
        return f"Added task #{tid}: {title}" + (f" (due {_due(due)})" if due else "")


class ListTasks(Skill):
    name = "list_tasks"
    description = "Show the user's tasks/to-dos: open (default), done or all; optionally by project or due within N days. Overdue first."
    keywords = "tasks todo list what do I have to do pending overdue due this week"
    parameters = {
        "type": "object",
        "properties": {
            "status": {"type": "string", "enum": ["open", "done", "all"], "default": "open"},
            "project": {"type": "string", "default": ""},
            "due_within_days": {"type": "integer", "minimum": 0},
        },
    }

    def run(self, status: str = "open", project: str = "", due_within_days: int | None = None) -> str:
        ts = personal(self.ctx.memory).list_tasks(status, project, due_within_days)
        return "\n".join(fmt_task(t) for t in ts[:50]) or "No matching tasks."


def find_task(pd, ref, task_id=None) -> dict:
    """A task from its number or from words in its title. Raises SkillError listing the choices when unclear."""
    if task_id is not None and str(task_id).strip() != "":
        ref = task_id
    text = str(ref if ref is not None else "").strip().lstrip("#")
    if text.isdigit():
        t = pd.get_task(int(text))
        if t:
            return t
    open_tasks = pd.list_tasks("open")
    if not text:
        raise SkillError("which task? Open tasks: " + ("; ".join(f"#{t['id']} {t['title']}" for t in open_tasks[:15]) or "none"))
    words = [w for w in __import__("re").split(r"\W+", text.lower()) if w and w not in ("the", "a", "my", "task", "to", "todo")]
    hits = [t for t in open_tasks if all(w in t["title"].lower() for w in words)] if words else []
    if not hits and words:   # looser: most of the words
        hits = [t for t in open_tasks if sum(w in t["title"].lower() for w in words) >= max(1, len(words) - 1)]
    if len(hits) == 1:
        return hits[0]
    if hits:
        raise SkillError("several tasks match; ask which one: " + "; ".join(f"#{t['id']} {t['title']}" for t in hits[:10]))
    raise SkillError(f"no open task matches '{text}'. Open tasks: "
                     + ("; ".join(f"#{t['id']} {t['title']}" for t in open_tasks[:15]) or "none"))


TASK_REF = {"type": "string", "description": "the task's number, or words from its title (e.g. 'love quote')"}
REMOVE_WORDS = r"\b(remove|delete|clear|cancel|get rid of|take (it|this|that)? ?off|drop)\b"
DONE_WORDS = r"\b(done|finished|completed?|mark(ed)? (it|this|that)? ?(as )?done|tick(ed)? off|i (did|sent|have done))\b"
TASKISH = r"\b(tasks?|to-?dos?|overdue|dashboard|due soon|my list)\b"


class CompleteTask(Skill):
    name = "complete_task"
    description = ("Mark a task as done (it leaves the dashboard's Tasks and Due soon lists). Identify it by its number "
                   "or by words from its title: you do NOT need to list tasks first.")
    keywords = "done finished complete tick check off task did it sent it"
    triggers = DONE_WORDS + r".*" + TASKISH + r"|" + TASKISH + r".*" + DONE_WORDS
    parameters = {"type": "object", "properties": {"task": TASK_REF, "task_id": {"type": "integer"}}}

    def run(self, task: str = "", task_id: int | None = None) -> str:
        pd = personal(self.ctx.memory)
        t = find_task(pd, task, task_id)
        if not pd.complete_task(t["id"]):
            return f"'{t['title']}' was already done."
        return f"Done: {t['title']} (removed from your open tasks)."


class UpdateTask(Skill):
    name = "update_task"
    description = "Change a task's title, due date, priority, project or notes."
    keywords = "change task reschedule postpone move due date priority edit"
    parameters = {
        "type": "object",
        "properties": {
            "task_id": {"type": "integer"}, "title": {"type": "string"}, "due": {"type": "string"},
            "priority": {"type": "string", "enum": PRIORITIES}, "project": {"type": "string"}, "notes": {"type": "string"},
        },
        "required": ["task_id"],
    }

    def run(self, task_id: int, due: str | None = None, **fields) -> str:
        pd = personal(self.ctx.memory)
        if not pd.update_task(task_id, due=_due(due), **fields):
            raise SkillError(f"no task #{task_id}")
        return "Updated: " + fmt_task(pd.get_task(task_id))


class DeleteTask(Skill):
    name = "delete_task"
    description = ("Remove a task from the user's list and from the dashboard (Tasks and Due soon), by its number or by "
                   "words from its title: you do NOT need to list tasks first. Use this when they say remove, delete, "
                   "clear or cancel a task or something shown as OVERDUE. (For a task they actually finished, use "
                   "complete_task.)")
    keywords = "delete remove clear cancel task overdue dashboard get rid of take off list"
    triggers = REMOVE_WORDS + r".*" + TASKISH + r"|" + TASKISH + r".*" + REMOVE_WORDS
    parameters = {"type": "object", "properties": {"task": TASK_REF, "task_id": {"type": "integer"}}}

    def run(self, task: str = "", task_id: int | None = None) -> str:
        pd = personal(self.ctx.memory)
        t = find_task(pd, task, task_id)
        if not pd.delete_task(t["id"]):
            raise SkillError(f"couldn't delete task #{t['id']}")
        return f"Removed the task '{t['title']}'. It's gone from your tasks and from the dashboard."

