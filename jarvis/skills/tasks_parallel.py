"""Doing several things at once: start tasks that run side by side, see how they're going, stop one."""
from __future__ import annotations

from jarvis import jobs

from .base import Skill, SkillError


def _jobs(ctx) -> jobs.Jobs:
    app = getattr(ctx, "app", None)
    if app is None:
        raise SkillError("I can only run tasks side by side while I'm running normally (start me with the Tony icon)")
    return jobs.for_app(app)


class StartTasks(Skill):
    name = "start_tasks"
    description = ("Run SEVERAL tasks AT THE SAME TIME, each in the background, each reporting back when it's done "
                   "(with results), while Tony stays free to talk. Use when the user asks for things to be done at "
                   "the same time / in parallel / in the background / meanwhile, or gives clearly independent jobs "
                   "and wants them all going. Each task is ONE full instruction in the user's own words. Never split "
                   "steps that depend on each other ('open X, then screenshot it') into separate tasks.")
    keywords = ("same time parallel simultaneously background meanwhile multitask several tasks at once while you "
                "also do both all together concurrently")
    triggers = (r"\b(at the same time|same time|simultaneous(ly)?|in parallel|parallel|in the background|meanwhile|"
                r"multi-?task|concurrently|all at once|while you(?:'re| are)? (doing|working|busy)|both at once)\b")
    parameters = {"type": "object", "properties": {
        "tasks": {"type": "array", "minItems": 1, "maxItems": 6, "items": {"type": "string"},
                  "description": "each task as one complete instruction, in the user's words"}},
        "required": ["tasks"]}

    def run(self, tasks: list) -> str:
        if jobs.CURRENT.get() is not None:
            raise SkillError("you are already one of the background tasks: do this yourself, step by step")
        items = [" ".join(str(t).split()) for t in (tasks or []) if str(t).strip()]
        if not items:
            raise SkillError("say what each task is")
        from jarvis import channels
        js = _jobs(self.ctx)
        started = [js.start(t, origin=channels.current()) for t in items]
        waiting = max(0, len(js.running()) - js.max_parallel)
        return ("Started " + "; ".join(f"task {j.id}: {j.title}" for j in started) + ". They run side by side "
                f"(up to {js.max_parallel} at once" + (f"; {waiting} wait for a free slot" if waiting else "") + "); each "
                "one messages you when it's done. Say 'how are my tasks going' to check, or 'stop task N'. "
                "(Tell the user this in one or two sentences; don't do the tasks yourself.)")


class TaskStatus(Skill):
    name = "task_status"
    description = "How the background tasks Tony is doing at the same time are going: running, waiting, done (results)."
    keywords = "tasks status how are my tasks going background progress running done what are you working on"
    triggers = (r"\b(how are|status of|progress (of|on)) (my |the |your )?(background )?tasks\b|\bwhat are you (working on|"
                r"doing)\b|\b(background|running|parallel) tasks\b|\btasks (going|running|doing)\b")
    trigger_only = True                 # 'what are my tasks' is the to-do list (list_tasks), not this
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        return _jobs(self.ctx).describe() + "\n(Tell the user this as it is.)"


class StopTask(Skill):
    name = "stop_task"
    description = "Stop a background task Tony is doing (by its number or words from it), or all of them."
    keywords = "stop cancel task background abort halt"
    triggers = r"\b(stop|cancel|abort) (task|the task|all (the )?tasks|my tasks|background)\b"
    trigger_only = True
    parameters = {"type": "object", "properties": {
        "which": {"type": "string", "description": "the task's number, words from it, or 'all'"}}}

    def run(self, which: str = "") -> str:
        hit = _jobs(self.ctx).stop(which)
        if not hit:
            return "No running task matches that. " + _jobs(self.ctx).describe()
        return ("Stopping " + "; ".join(j.label for j in hit) + ": each stops after the step it's on and tells you "
                "what it had done.")
