"""Install, uninstall and list apps with winget, the package manager built into Windows 10/11.

Packages come from Microsoft's community-reviewed winget catalogue (and the Microsoft Store). Every install shows the
exact package (name, id, publisher source) in the approval first. Installs try a per-user install first, which needs no
administrator "Yes" click; programs that can only be installed for the whole computer make Windows ask "Do you want to
allow this app to make changes?" ON THE LAPTOP, and no program can click that for you (Windows forbids it on purpose):
someone has to be there, or Tony has to have been started as administrator.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from typing import Callable

WIN = os.name == "nt"
AGREE = ["--accept-source-agreements", "--disable-interactivity"]


class WingetError(RuntimeError):
    pass


def available() -> bool:
    return bool(shutil.which("winget"))


def run(args: list[str], timeout: float = 1800, runner: Callable | None = None) -> tuple[int, str]:
    runner = runner or subprocess.run
    kw = {"creationflags": 0x08000000} if WIN else {}
    try:
        p = runner(["winget", *args], capture_output=True, text=True, timeout=timeout, encoding="utf-8",
                   errors="replace", **kw)
    except subprocess.TimeoutExpired:
        return 124, "(winget didn't finish in time: usually it's waiting for a Windows 'allow changes?' click)"
    except OSError as e:
        return 127, f"winget couldn't start: {e}"
    return p.returncode, clean((p.stdout or "") + (p.stderr or ""))


def clean(text: str) -> str:
    """winget draws spinners and progress bars with \\r and block characters: keep only the real lines."""
    lines = []
    for raw in (text or "").replace("\r\n", "\n").split("\n"):
        line = raw.split("\r")[-1].rstrip()
        if not line.strip() or re.fullmatch(r"[\s\-\\|/█▒░▓]+", line) or re.search(r"[█▒]{3,}", line):
            continue
        lines.append(line)
    return "\n".join(lines)


def parse_table(text: str) -> list[dict]:
    """winget's table (Name Id Version [Available] [Match] Source) -> rows, cut by the header's column positions."""
    lines = text.splitlines()
    head_i = next((i for i, ln in enumerate(lines) if re.match(r"^\s*Name\s+Id\s+Version", ln)), None)
    if head_i is None:
        return []
    head = lines[head_i]
    cols = [(m.group(0).strip().lower(), m.start()) for m in re.finditer(r"\S+(?: \S+)*", head)]
    rows = []
    for ln in lines[head_i + 1:]:
        if re.fullmatch(r"-+", ln.strip()) or not ln.strip():
            continue
        row = {}
        for k, (name, start) in enumerate(cols):
            end = cols[k + 1][1] if k + 1 < len(cols) else None
            row[name] = ln[start:end].strip() if len(ln) > start else ""
        if row.get("id") and row.get("name"):
            rows.append(row)
    return rows


def search(query: str, runner=None) -> list[dict]:
    code, out = run(["search", query, *AGREE], timeout=120, runner=runner)
    return parse_table(out)


def installed(query: str = "", runner=None) -> list[dict]:
    code, out = run(["list", *([query] if query else []), *AGREE], timeout=120, runner=runner)
    return parse_table(out)


def pick(query: str, rows: list[dict]) -> dict | None:
    """The package the user most likely means: exact name, then name starting with it, then the first result."""
    q = query.strip().lower()
    for test in (lambda r: r["name"].lower() == q, lambda r: r["id"].lower() == q,
                 lambda r: r["name"].lower().startswith(q), lambda r: q in r["name"].lower()):
        hit = [r for r in rows if test(r)]
        if hit:
            winget_first = [r for r in hit if (r.get("source") or "").lower() == "winget"]
            return (winget_first or hit)[0]
    return rows[0] if rows else None


def install(pkg: dict, runner=None) -> tuple[bool, str]:
    """-> (ok, what happened in words)."""
    base = ["install", "--id", pkg["id"], "--exact", "--silent", "--accept-package-agreements", *AGREE]
    if (pkg.get("source") or "").lower() in ("winget", "msstore"):
        base += ["--source", pkg["source"].lower()]
    code, out = run(base + ["--scope", "user"], runner=runner)      # per-user: no administrator click needed
    if code != 0 and not already(out) and re.search(r"scope|No applicable installer", out, re.I):
        code, out = run(base, runner=runner)                         # only a whole-computer installer exists
    if code == 0 or already(out):
        return True, ("it was already installed" if already(out) else "installed")
    return False, failure(code, out)


def uninstall(pkg: dict, runner=None) -> tuple[bool, str]:
    code, out = run(["uninstall", "--id", pkg["id"], "--exact", "--silent", *AGREE], runner=runner)
    if code == 0:
        return True, "uninstalled"
    return False, failure(code, out)


def already(out: str) -> bool:
    return bool(re.search(r"already installed|No available upgrade found|No newer package versions", out, re.I))


def failure(code: int, out: str) -> str:
    tail = "\n".join(out.splitlines()[-6:])
    if code == 124 or re.search(r"cancelled by the user|0x800704c7|elevation", out, re.I):
        return ("Windows asked 'allow this app to make changes?' on the laptop and nobody clicked Yes (no program can "
                "click it: Windows forbids that). Someone at the laptop has to click Yes, or start me as administrator")
    if re.search(r"No package found|No installed package found", out, re.I):
        return "winget couldn't find that package"
    return f"winget said: {tail[-400:]}"
