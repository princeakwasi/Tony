"""'Back up your memory to the cloud': Tony copies his personal data folder (~/.jarvis) into one dated .zip, in a
cloud-synced folder on this computer (OneDrive, Google Drive for desktop, Dropbox) or wherever the user says.

Copying never moves or changes anything in ~/.jarvis (the selfguard rules are about moving, deleting and overwriting).
The memory database is copied with SQLite's own backup, so a copy taken while Tony is running is complete and
consistent, never caught half-way through a write.

Left out on purpose:
- the API keys and Google sign-in (env, google_token.json, google_client_secret.json) unless the user asks for them:
  a cloud folder is the wrong place for keys by default;
- the Edge/browser profiles (hundreds of MB, files Edge keeps locked, and the website sign-ins themselves), Piper
  voices and the app-builder toolchain (downloaded again by themselves), and logs.
"""
from __future__ import annotations

import datetime as dt
import os
import sqlite3
import string
import tempfile
import zipfile
from pathlib import Path

SECRETS = {"env", "google_token.json", "google_client_secret.json"}
SKIP_DIRS = {"edge-profile", "browser-profile", "piper", "toolchain", "logs", "__pycache__"}
SKIP_SUFFIXES = (".db-wal", ".db-shm", ".db-journal", ".sqlite-wal", ".sqlite-shm", ".tmp", ".lock")
DB_SUFFIXES = (".db", ".sqlite", ".sqlite3")
MAX_FILE = 200 * 2**20
FOLDER = "Tony backups"


def data_dir() -> Path:
    return Path("~/.jarvis").expanduser()


def _google_drives() -> list[Path]:
    """Google Drive for desktop: a drive letter (G:) or a folder, each with 'My Drive' inside."""
    out = [Path.home() / "Google Drive" / "My Drive", Path.home() / "My Drive", Path.home() / "Google Drive"]
    if os.name == "nt":
        out = [Path(f"{d}:/My Drive") for d in string.ascii_uppercase[3:]] + out
    out = [p / "My Drive" for p in _cloud_storage("GoogleDrive-")] + out     # Mac: ~/Library/CloudStorage
    return out


def _cloud_storage(prefix: str) -> list[Path]:
    """macOS keeps cloud apps' folders in ~/Library/CloudStorage (OneDrive-Personal, GoogleDrive-me@x.com...)."""
    base = Path.home() / "Library" / "CloudStorage"
    try:
        return sorted(p for p in base.iterdir() if p.name.startswith(prefix))
    except OSError:
        return []


def icloud_drive() -> Path:
    return Path.home() / "Library" / "Mobile Documents" / "com~apple~CloudDocs"


def cloud_folders() -> list[tuple[str, Path]]:
    """The cloud-synced folders on this computer: [(name, folder)], most usual first. Saving into one IS putting it in
    the cloud: that app uploads it by itself."""
    env = os.environ
    cands = [("OneDrive", env.get("OneDriveConsumer") or ""), ("OneDrive", env.get("OneDrive") or ""),
             ("OneDrive", env.get("OneDriveCommercial") or ""), ("OneDrive", str(Path.home() / "OneDrive"))]
    cands += [("OneDrive", str(p)) for p in _cloud_storage("OneDrive")]
    cands += [("Google Drive", str(p)) for p in _google_drives()]
    cands += [("Dropbox", str(p)) for p in _cloud_storage("Dropbox")] + [("Dropbox", str(Path.home() / "Dropbox"))]
    cands += [("iCloud Drive", str(icloud_drive()))]
    out: list[tuple[str, Path]] = []
    for name, p in cands:
        if not p:
            continue
        try:
            q = Path(p)
            if q.is_dir() and q.resolve() not in [o.resolve() for _, o in out]:
                out.append((name, q))
        except OSError:
            continue
    return out


def destination(where: str = "") -> tuple[str, Path, bool]:
    """'onedrive' / 'google drive' / 'dropbox' / 'the cloud' / '' / a folder -> (what to call it, folder, is_cloud).
    Raises ValueError when they named a cloud that isn't set up on this computer."""
    w = (where or "").strip().strip('"')
    low = w.lower()
    clouds = cloud_folders()
    for key, name in (("onedrive", "OneDrive"), ("one drive", "OneDrive"), ("google", "Google Drive"),
                      ("gdrive", "Google Drive"), ("dropbox", "Dropbox"), ("icloud", "iCloud Drive"),
                      ("i cloud", "iCloud Drive")):
        if key in low:
            hit = next((p for n, p in clouds if n == name), None)
            if hit is None:
                raise ValueError(f"{name} isn't set up on this computer (no {name} folder found), so I can't put the "
                                 "backup there. " + _have(clouds))
            return name, hit / FOLDER, True
    if not w or low in ("cloud", "the cloud", "my cloud", "online", "cloud drive", "cloud storage"):
        if clouds:
            return clouds[0][0], clouds[0][1] / FOLDER, True
        if low:
            raise ValueError("there's no cloud-synced folder on this computer (OneDrive, Google Drive for desktop or "
                             "Dropbox), so I can't put it in the cloud. Name another folder (a USB stick, Documents) "
                             "or set one of those apps up")
        from jarvis.skills.blog import documents_dir
        return "Documents", documents_dir() / FOLDER, False
    p = Path(os.path.expandvars(w)).expanduser()
    if not p.is_absolute():
        from jarvis.skills.blog import documents_dir
        p = documents_dir() / p
    named = next((n for n, c in clouds if c.resolve() in [p.resolve(), *p.resolve().parents]), "")
    return named or str(p), p, bool(named)


def _have(clouds) -> str:
    return ("Cloud folders I can use: " + ", ".join(f"{n} ({p})" for n, p in clouds) + ".") if clouds else \
        "There's no cloud folder on this computer at all (OneDrive, Google Drive for desktop, Dropbox or iCloud Drive)."


def _snapshot(db: Path, out: Path) -> None:
    """A consistent copy of a live SQLite database (SQLite's own backup: safe while Tony is writing to it)."""
    src = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(str(out))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def plan(data: Path, include_keys: bool = False) -> tuple[list[Path], list[str]]:
    """-> (the files to copy, what's left out and why)."""
    files, left = [], []
    if not data.is_dir():
        return files, left
    for root, dirs, names in os.walk(data):          # skipped folders are never even walked (the Edge profile is huge)
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(names):
            p = Path(root) / name
            rel = p.relative_to(data)
            if name.endswith(SKIP_SUFFIXES) or (len(rel.parts) == 1 and name in SECRETS and not include_keys):
                continue
            try:
                if not p.is_file():
                    continue
                if p.stat().st_size > MAX_FILE:
                    left.append(f"{rel} (over 200 MB)")
                    continue
            except OSError:
                continue
            files.append(p)
    if not include_keys and any((data / s).exists() for s in SECRETS):
        left.insert(0, "your API keys and Google sign-in (env, google_token.json): kept off the cloud unless you "
                       "ask for them")
    if any((data / d).exists() for d in ("edge-profile", "browser-profile")):
        left.append("the Edge window's website sign-ins (huge, locked while Edge runs; sign in again after a restore)")
    return files, left


def make(dest: Path, include_keys: bool = False, data: Path | None = None, db: Path | None = None) -> dict:
    """Write Tony-memory-<date>.zip into `dest`. -> {"path", "size", "files", "left_out"}"""
    data = data or data_dir()
    from jarvis import selfguard
    if data.resolve() in [dest.resolve(), *dest.resolve().parents]:
        raise ValueError("a backup inside the memory folder itself isn't a backup: pick another folder")
    if selfguard.reason(dest, data=data.resolve(), contains=False):
        raise ValueError(f"{dest} is part of my own install: pick another folder for the backup")
    files, left = plan(data, include_keys)
    dbs = [f for f in files if f.suffix.lower() in DB_SUFFIXES]
    if db is not None and db.is_file() and db.resolve() not in [f.resolve() for f in dbs]:
        dbs.append(db)                                   # memory kept outside ~/.jarvis (memory.db_path)
    if not files and not dbs:
        raise ValueError(f"there's nothing to back up: {data} is empty or missing")
    dest.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y-%m-%d-%H%M")
    out = dest / f"Tony-memory-{stamp}.zip"
    n = 1
    while out.exists():
        n += 1
        out = dest / f"Tony-memory-{stamp}-{n}.zip"
    part = out.with_name(out.name + ".part")
    count = 0
    with tempfile.TemporaryDirectory() as tmp:
        try:
            with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
                for f in files:
                    if f in dbs:
                        continue
                    try:
                        z.write(f, (Path(".jarvis") / f.relative_to(data)).as_posix())
                        count += 1
                    except OSError as e:                 # a file another program holds open
                        left.append(f"{f.relative_to(data)} (couldn't read it: {e.strerror or e})")
                for i, d in enumerate(dbs):
                    snap = Path(tmp) / f"{i}-{d.name}"
                    try:
                        arc = Path(".jarvis") / d.relative_to(data)
                    except ValueError:
                        arc = Path(".jarvis") / d.name
                    try:
                        _snapshot(d, snap)
                    except sqlite3.Error:                # not a database after all: copy it as it is
                        snap = d
                    z.write(snap, arc.as_posix())
                    count += 1
                z.writestr("RESTORE.txt", RESTORE)
            part.replace(out)
        finally:
            if part.exists():
                part.unlink()
    return {"path": out, "size": out.stat().st_size, "files": count, "left_out": left}


RESTORE = """Tony's memory backup.

To restore: close Tony, then unzip this file into your user folder (Windows: C:\\Users\\<you>\\, Mac: /Users/<you>/), so its .jarvis folder
replaces the one there (keep the old one aside first if you're unsure), then start Tony again.
If the keys weren't included, your existing env file stays as it is; on a new computer, Tony asks for the keys.
"""


def human(n: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} bytes"
