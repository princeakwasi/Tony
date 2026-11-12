"""'Make a coloring book': Tony makes the whole KDP-ready book himself (pages, interior PDF, cover PDF, listing),
in the background, and reports back when it's done."""
from __future__ import annotations

import re
import threading
from pathlib import Path

from jarvis import channels

from .base import Skill, SkillError


class MakeColoringBook(Skill):
    name = "make_coloring_book"
    description = ("MAKE a children's coloring book for Amazon KDP, start to finish: plans the pages, draws each one as "
                   "clean black line art, builds the print-ready interior PDF (8.5x11, 300 DPI) and the cover PDF at "
                   "KDP's exact size, and writes the listing (title, description, 7 keywords, categories, AI "
                   "disclosure, price). Runs in the background (10-25 min) and reports when done. Do it, don't just "
                   "describe the steps.")
    keywords = ("coloring colouring book kids children kdp amazon print on demand activity book pages passive income "
                "make create design publish")
    triggers = r"\bcolou?ring (book|pages?)\b|\bactivity book\b|\bkdp\b"
    parameters = {"type": "object", "properties": {
        "theme": {"type": "string", "description": "e.g. 'farm animals', 'cute dinosaurs', 'African animals'"},
        "pictures": {"type": "integer", "minimum": 10, "maximum": 50, "default": 25},
        "age": {"type": "string", "default": "4-8"}}, "required": ["theme"]}
    risky = True

    def describe_call(self, args: dict) -> str:
        n = int(args.get("pictures") or 25)
        return (f"make a {n}-picture coloring book about “{args.get('theme')}” (ages {args.get('age') or '4-8'}): about "
                f"{n + 1} AI pictures and 10-25 minutes in the background; files go to Documents/Tony Books")

    def precheck(self, args: dict) -> str | None:
        from jarvis.coloring_book import trademark_in
        hit = trademark_in(args.get("theme", ""))
        if hit:
            return (f"'{hit}' is a trademarked character/brand: Amazon removes such books and can close the KDP "
                    "account. Suggest an original theme instead (e.g. 'friendly dinosaurs').")
        if not getattr(self.ctx, "router", None):
            return "no AI model is available to plan the book"
        return None

    def run(self, theme: str, pictures: int = 25, age: str = "4-8") -> str:
        from jarvis.coloring_book import BookError, make_book
        slug = re.sub(r"[^A-Za-z0-9]+", "-", theme).strip("-")[:40] or "coloring-book"
        folder = Path.home() / "Documents" / "Tony Books" / slug
        app = getattr(self.ctx, "app", None)
        say = getattr(app, "say", None)
        ch = channels.current()

        def job():
            try:
                info = make_book(theme, self.ctx.router, self.ctx.config or {}, folder, pictures, age)
            except (BookError, Exception) as e:
                msg = f"📕 I couldn't finish the coloring book about “{theme}”: {e}"
                return say(msg, alert=True) if say else None
            msg = done_message(info)
            if say:
                say(msg, alert=True)
            send = getattr(ch, "send_file", None)
            if send and type(ch).__name__ == "TelegramChannel":     # on the phone: the files themselves too
                for f in ("cover", "interior", "listing"):
                    try:
                        send(info[f], Path(info[f]).name)
                    except Exception:
                        pass

        if say:
            threading.Thread(target=job, daemon=True, name="coloring-book").start()
            return (f"Started: your {int(pictures)}-picture coloring book about “{theme}”. I'm drawing it in the "
                    "background (about 10-25 minutes) and I'll message you when the files are ready. You can keep "
                    "using me meanwhile.")
        try:                                                            # no way to report later: do it now
            info = make_book(theme, self.ctx.router, self.ctx.config or {}, folder, pictures, age,
                             progress=channels.progress)
        except BookError as e:
            raise SkillError(str(e)) from e
        return done_message(info)


def done_message(info: dict) -> str:
    skipped = (f"\n({len(info['skipped'])} planned picture(s) didn't come out clean and were left out.)"
               if info["skipped"] else "")
    return (f"📕 Your coloring book is ready: “{info['title']}”, {info['pictures']} pictures, {info['pages']} pages.\n"
            f"• Interior (upload as the manuscript): {info['interior']}\n"
            f"• Cover (upload as the cover PDF): {info['cover']}\n"
            f"• Title, description, keywords, settings and the AI-content answer: {info['listing']}\n"
            f"At ${info['price']:.2f} you'd make about ${info['royalty']:.2f} per copy (check KDP's calculator)."
            f"{skipped}\nNext: look through the pages, then upload at kdp.amazon.com (Create > Paperback). When KDP asks "
            "about AI-generated content, answer Yes for images.")
