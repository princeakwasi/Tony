from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote, urlparse

import httpx

from jarvis.config import expand

from ._http import UA
from .base import Skill, SkillError

MAX_BYTES = 200 * 2**20


def safe_name(name: str) -> str:
    name = re.sub(r"[^\w.\- ]", "_", unquote(name)).strip(" .") or "download"
    return name[:120]


def unique(path: Path) -> Path:
    if not path.exists():
        return path
    for i in range(1, 1000):
        cand = path.with_name(f"{path.stem} ({i}){path.suffix}")
        if not cand.exists():
            return cand
    raise SkillError("too many files with that name")


class DownloadFile(Skill):
    name = "download_file"
    description = "Download a file from a URL (PDF, image, dataset, etc.) into the user's Jarvis workspace folder."
    keywords = "download save get file pdf dataset url"
    parameters = {
        "type": "object",
        "properties": {"url": {"type": "string"}, "filename": {"type": "string", "description": "optional name to save as"}},
        "required": ["url"],
    }

    def run(self, url: str, filename: str = "") -> str:
        if not url.startswith(("http://", "https://")):
            raise SkillError("url must start with http:// or https://")
        folder = expand(self.ctx.config.get("python", {}).get("workdir", "~/jarvis-workspace"))
        folder.mkdir(parents=True, exist_ok=True)
        dest = unique(folder / safe_name(filename or Path(urlparse(url).path).name))
        tmp = dest.with_name(dest.name + ".part")
        size = 0
        try:
            with httpx.stream("GET", url, headers={"User-Agent": UA}, timeout=60, follow_redirects=True) as r:
                r.raise_for_status()
                wanted_page = any(x.lower().endswith((".html", ".htm"))
                                  for x in (filename, urlparse(url).path, urlparse(str(r.url)).path))
                if "text/html" in r.headers.get("content-type", "").lower() and not wanted_page:
                    raise SkillError("that address is a web page, not a downloadable file, so nothing was saved (a video "
                                     "or music page can't be downloaded this way). Open it with browse_web to find a real "
                                     "file link, or for music use play_music / download_free_music.")
                if int(r.headers.get("content-length") or 0) > MAX_BYTES:
                    raise SkillError(f"file is larger than {MAX_BYTES // 2**20} MB")
                with open(tmp, "wb") as f:
                    for chunk in r.iter_bytes():
                        size += len(chunk)
                        if size > MAX_BYTES:
                            raise SkillError(f"file is larger than {MAX_BYTES // 2**20} MB")
                        f.write(chunk)
            tmp.rename(dest)
        except httpx.HTTPError as e:
            raise SkillError(f"download failed: {e}") from e
        finally:
            tmp.unlink(missing_ok=True)
        return f"Saved {size / 2**20:.2f} MB to {dest}"
