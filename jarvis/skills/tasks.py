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


class CompleteTask(Skill):
    name = "complete_task"
    description = "Mark a task as done by its number."
    keywords = "done finished complete tick check off task"
    parameters = {"type": "object", "properties": {"task_id": {"type": "integer"}}, "required": ["task_id"]}

    def run(self, task_id: int) -> str:
        pd = personal(self.ctx.memory)
        t = pd.get_task(task_id)
        if not t:
            raise SkillError(f"no task #{task_id}")
        if not pd.complete_task(task_id):
            return f"Task #{task_id} was already done."
        return f"Done: {t['title']}"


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
    description = "Permanently delete a task by its number (use complete_task for finished tasks)."
    keywords = "delete remove task"
    parameters = {"type": "object", "properties": {"task_id": {"type": "integer"}}, "required": ["task_id"]}
    risky = True

    def run(self, task_id: int) -> str:
        if not personal(self.ctx.memory).delete_task(task_id):
            raise SkillError(f"no task #{task_id}")
        return f"Deleted task #{task_id}."
