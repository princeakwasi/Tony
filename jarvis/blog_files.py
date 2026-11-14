"""Blog draft FILES on the computer (the Desktop/Documents 'Blogger' folders): what each one really is, and getting the
new ones into Blogger.

Each file is matched by title against Tony's own drafts, giving its true status: published (with its link), already a
draft in Blogger, or written but still waiting on this computer. Files Tony doesn't know yet are imported as drafts;
the background sync then sends them into Blogger at the safe pace (it never publishes anything).
Reads Tony's own export format (TITLE: / HTML section), plain .txt (first line = title), .html and .docx.
"""
from __future__ import annotations

import html as htmlmod
import json
import re
from pathlib import Path

EXTS = {".txt", ".html", ".htm", ".md", ".docx"}
MAX_FILES = 200


def folders(ctx, extra: str = "") -> list[Path]:
    from jarvis.skills.blog import desktop_dir, documents_dir, export_dir
    cands = [export_dir(ctx), documents_dir() / "Blogger", desktop_dir() / "Blogger",
             documents_dir() / "Desktop" / "Blogger"]
    if extra:
        p = Path(extra).expanduser()
        cands.insert(0, p if p.is_absolute() else documents_dir() / extra)
    out: list[Path] = []
    for c in cands:
        try:
            if c and c.is_dir() and c.resolve() not in [o.resolve() for o in out]:
                out.append(c)
        except OSError:
            continue
    return out


def _paras(text: str) -> str:
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text.replace("\r\n", "\n")) if b.strip()]
    return "\n".join(f"<p>{htmlmod.escape(' '.join(b.split()))}</p>" for b in blocks)


def parse_file(path: Path) -> dict:
    """-> {"title", "html", "labels": [...], "social"}; raises ValueError if it has no usable title/body."""
    ext = path.suffix.lower()
    if ext == ".docx":
        try:
            import docx                                     # python-docx
        except ImportError as e:
            raise ValueError("Word files need python-docx (pip install python-docx)") from e
        d = docx.Document(str(path))
        lines = [p.text for p in d.paragraphs]
        text = "\n\n".join(l for l in lines if l.strip())
        title = next((l.strip() for l in lines if l.strip()), "")
        body = text[len(title):].strip() if text.startswith(title) else text
        return _done(title, _paras(body), [], "")
    raw = path.read_text(encoding="utf-8-sig", errors="replace").replace("\r\n", "\n")
    if ext in (".html", ".htm"):
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(raw, "html.parser")
        title = (soup.title.get_text(strip=True) if soup.title else "") or (
            soup.find(["h1", "h2"]).get_text(strip=True) if soup.find(["h1", "h2"]) else "")
        body = soup.body.decode_contents() if soup.body else raw
        return _done(title or path.stem, body, [], "")
    m = re.search(r"^TITLE:\s*(.+)$", raw, re.M)
    if m:                                                    # Tony's own export
        title = m.group(1).strip()
        labels = [x.strip() for x in (re.search(r"^LABELS:\s*(.*)$", raw, re.M) or [None, ""])[1].split(",") if x.strip()] \
            if re.search(r"^LABELS:", raw, re.M) else []
        social = (re.search(r"^TEASER[^:]*:\s*(.*)$", raw, re.M) or [None, ""])[1].strip() \
            if re.search(r"^TEASER", raw, re.M) else ""
        hm = re.search(r"^HTML \(in Blogger.*?\n=+\n(.*)$", raw, re.S | re.M)
        if hm and hm.group(1).strip():
            return _done(title, hm.group(1).strip(), labels, social)
        tm = re.search(r"POST TEXT.*?\n=+\n(.*?)(?:\n=+\n|$)", raw, re.S)
        return _done(title, _paras(tm.group(1) if tm else raw[m.end():]), labels, social)
    lines = [l for l in raw.split("\n")]
    title = next((l.strip().lstrip("#").strip() for l in lines if l.strip()), "")
    body = raw.split(title, 1)[1] if title and title in raw else raw
    return _done(title, _paras(body), [], "")


def _done(title: str, html: str, labels: list[str], social: str) -> dict:
    title = " ".join((title or "").split())[:200]
    if not title or len(re.sub(r"<[^>]+>", "", html or "").strip()) < 40:
        raise ValueError("no title or almost no text in it")
    return {"title": title, "html": html, "labels": labels[:10], "social": social[:280]}


def _key(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()


def scan(ctx, folder: str = "") -> dict:
    """-> {"folders": [...], "files": [{"file", "title", "state", "post", "data", "error"}]}
    state: published | in_blogger | waiting | new | unreadable | duplicate"""
    from jarvis.memory.personal import personal
    posts = personal(ctx.memory).blog_posts("", limit=2000)
    by_title = {}
    for p in posts:
        by_title.setdefault(_key(p["title"]), p)
    found, seen = [], set()
    dirs = folders(ctx, folder)
    for d in dirs:
        for f in sorted(d.iterdir()):
            if not f.is_file() or f.suffix.lower() not in EXTS or f.name.startswith("~$"):
                continue
            if len(found) >= MAX_FILES:
                break
            row = {"file": str(f), "title": "", "state": "", "post": None, "data": None, "error": ""}
            try:
                data = parse_file(f)
            except (ValueError, OSError) as e:
                row.update(state="unreadable", error=str(e))
                found.append(row)
                continue
            k = _key(data["title"])
            row.update(title=data["title"], data=data)
            if k in seen:
                row["state"] = "duplicate"
            else:
                seen.add(k)
                p = by_title.get(k)
                if p is None:
                    row["state"] = "new"
                else:
                    row["post"] = p
                    row["state"] = ("published" if p.get("status") == "published"
                                    else "in_blogger" if p.get("remote_id") else "waiting")
            found.append(row)
    return {"folders": [str(d) for d in dirs], "files": found}


def import_new(ctx, rows: list[dict]) -> list[dict]:
    """Add the 'new' files as drafts (they then go into Blogger at the safe pace)."""
    from jarvis.memory.personal import personal
    pd = personal(ctx.memory)
    done = []
    for r in rows:
        if r["state"] != "new":
            continue
        d = r["data"]
        pid = pd.add_blog_draft(topic="imported from a file", title=d["title"], html=d["html"],
                                labels=json.dumps(d["labels"]), social=d["social"],
                                warnings=f"imported from {Path(r['file']).name} (not checked for originality)")
        r.update(state="imported", post=pd.get_blog_post(pid))
        done.append(r)
    return done


def report(scan_res: dict, imported: list[dict] | None = None, sync_text: str = "") -> str:
    files = scan_res["files"]
    if not scan_res["folders"]:
        return "I found no Blogger folder on the Desktop or in Documents. Tell me which folder the files are in."
    if not files:
        return "There are no draft files in " + " or ".join(scan_res["folders"]) + "."
    counts: dict[str, int] = {}
    for f in files:
        counts[f["state"]] = counts.get(f["state"], 0) + 1
    words = {"published": "already published", "in_blogger": "already in Blogger as drafts",
             "waiting": "written but still waiting on this computer", "new": "not known to me yet",
             "imported": "just imported", "duplicate": "duplicates of another file", "unreadable": "unreadable"}
    head = (f"I checked {len(files)} file(s) in " + " and ".join(scan_res["folders"]) + ": "
            + ", ".join(f"{n} {words[s]}" for s, n in counts.items()) + ".")
    lines = []
    for f in files[:40]:
        name, p = Path(f["file"]).name, f["post"] or {}
        if f["state"] == "published":
            lines.append(f"- {name}: published{(' — ' + p['url']) if p.get('url') else ''}")
        elif f["state"] == "in_blogger":
            lines.append(f"- {name}: a draft in Blogger (#{p['id']})")
        elif f["state"] == "waiting":
            lines.append(f"- {name}: draft #{p['id']}, not in Blogger yet")
        elif f["state"] == "imported":
            lines.append(f"- {name}: imported as draft #{p['id']}")
        elif f["state"] == "new":
            lines.append(f"- {name}: not imported yet")
        elif f["state"] == "duplicate":
            lines.append(f"- {name}: same post as another file (skipped)")
        else:
            lines.append(f"- {name}: couldn't read it ({f['error']})")
    tail = ("" if len(files) <= 40 else f"\n…and {len(files) - 40} more.")
    nxt = ""
    if counts.get("new") and not imported:
        nxt = f"\nTo put the {counts['new']} new one(s) into Blogger as drafts, say 'import the blog files'."
    return head + "\n" + "\n".join(lines) + tail + nxt + (f"\n{sync_text}" if sync_text else "")
