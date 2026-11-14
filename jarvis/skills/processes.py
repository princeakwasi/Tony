from __future__ import annotations

import os
import time

from .base import Skill, SkillError

PROTECTED = {"systemd", "init", "launchd", "kernel_task", "csrss.exe", "wininit.exe", "winlogon.exe",
             "services.exe", "lsass.exe", "smss.exe", "system", "explorer.exe", "loginwindow", "windowserver"}


class TopProcesses(Skill):
    name = "top_processes"
    description = "Show which programs are using the most CPU or memory right now: 'why is my laptop slow', 'what's eating my RAM'."
    keywords = "slow laggy processes programs task manager cpu ram memory hog using"
    parameters = {
        "type": "object",
        "properties": {
            "sort_by": {"type": "string", "enum": ["cpu", "memory"], "default": "cpu"},
            "count": {"type": "integer", "minimum": 1, "maximum": 30, "default": 10},
        },
    }

    def run(self, sort_by: str = "cpu", count: int = 10) -> str:
        import psutil

        procs = list(psutil.process_iter(["pid", "name", "memory_info"]))
        for p in procs:  # cpu_percent needs two samples
            try:
                p.cpu_percent(None)
            except psutil.Error:
                pass
        time.sleep(0.5)
        rows = []
        for p in procs:
            try:
                rows.append((p.info["pid"], p.info["name"] or "?", p.cpu_percent(None) / (psutil.cpu_count() or 1),
                             (p.info["memory_info"].rss if p.info["memory_info"] else 0) / 2**20))
            except psutil.Error:
                continue
        rows.sort(key=lambda r: r[2] if sort_by == "cpu" else r[3], reverse=True)
        vm = psutil.virtual_memory()
        head = f"CPU {psutil.cpu_percent():.0f}% | RAM {vm.percent:.0f}% of {vm.total / 2**30:.1f} GB\n"
        return head + "\n".join(f"{pid:>7}  {name[:28]:<28} cpu {cpu:5.1f}%  mem {mem:7.0f} MB" for pid, name, cpu, mem in rows[:count])


class KillProcess(Skill):
    name = "kill_process"
    description = "Close/force-quit a program by process id or name (e.g. a frozen app). Always asks the user first."
    keywords = "kill close quit force frozen not responding stop end task"
    parameters = {
        "type": "object",
        "properties": {"pid": {"type": "integer"}, "name": {"type": "string", "description": "process name, e.g. chrome"}},
    }
    risky = True

    def precheck(self, args: dict) -> str | None:
        from .base import closing_refused
        return closing_refused(self.ctx, "force-close programs")

    def targets(self, pid: int | None, name: str | None):
        import psutil

        if pid is None and not name:
            raise SkillError("give pid or name")
        if pid is not None:
            try:
                procs = [psutil.Process(pid)]
            except psutil.NoSuchProcess as e:
                raise SkillError(f"no process {pid}") from e
        else:
            n = name.lower().removesuffix(".exe")
            procs = [p for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower().removesuffix(".exe") == n]
            if not procs:
                raise SkillError(f"no running process named '{name}'")
        me = os.getpid()
        for p in procs:
            if p.pid in (0, 1, me, os.getppid()) or (p.name() or "").lower() in PROTECTED:
                raise SkillError(f"refusing to kill protected process {p.pid} ({p.name()})")
        return procs

    def describe_call(self, args: dict) -> str:
        try:
            procs = self.targets(args.get("pid"), args.get("name"))
            return "kill " + ", ".join(f"{p.name()} (pid {p.pid})" for p in procs[:8]) + (" ..." if len(procs) > 8 else "")
        except Exception:
            return f"kill {args}"

    def run(self, pid: int | None = None, name: str | None = None) -> str:
        import psutil

        procs = self.targets(pid, name)
        for p in procs:
            try:
                p.terminate()
            except psutil.Error:
                pass
        gone, alive = psutil.wait_procs(procs, timeout=3)
        for p in alive:
            try:
                p.kill()
            except psutil.Error:
                pass
        return f"Stopped {len(procs)} process(es)" + (f"; {len(alive)} had to be force-killed" if alive else "") + "."
