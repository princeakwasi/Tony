"""'Make a coloring book': Tony makes the whole KDP-ready book himself (pages, interior PDF, cover PDF, listing),
in the background, and reports back when it's done."""
from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

from jarvis import channels

from .base import Skill, SkillError


# Anything about coloring: these tools are only offered when the request talks about it (see trigger_only)
TRIGGERS = (r"\bcolou?r(ing|ed)?[- ]?(book|pages?|sheets?|pictures?|in)\b|\bcolou?ring\b|\bcolou?r[- ]by[- ]numbers?\b"
            r"|\bactivity (book|pages?)\b|\bkdp\b|\bmazes?\b.*\b(book|pages?|kids)\b|\bprintables?\b|\betsy\b")


JOB_KEY = "coloring:job"


def book_status(memory) -> str:
    """Plain words about the coloring book being made (or the last one)."""
    try:
        st = json.loads(memory.kv_get(JOB_KEY, "") or "{}")
    except (ValueError, AttributeError):
        st = {}
    if not st:
        return ("I'm not making a coloring book right now. Say 'make a coloring book about ...' to start one, or "
                "'design one coloring page' to see a sample first.")
    mins = max(0, int((time.time() - float(st.get("started", time.time()))) // 60))
    if st.get("status") == "running":
        if time.time() - float(st.get("started", 0)) > 3 * 3600:      # Tony was closed mid-way: it isn't running
            return (f"The book about “{st['theme']}” was interrupted (I was closed while making it). Say 'make the "
                    "book again' to start it over.")
        return (f"Yes: I'm making your book about “{st['theme']}” right now ({st.get('step', 'working')}), started "
                f"{mins} minute(s) ago. I'll message you when it's ready.")
    if st.get("status") == "done":
        return (f"It's ready: “{st.get('title') or st['theme']}”, {st.get('pages_done', '')} pages. The files are in "
                f"{st.get('where', 'Documents/Tony Books')}.")
    return (f"The book about “{st['theme']}” stopped: {st.get('step', 'an error')}. Say 'make the book again' and I'll "
            "retry; pages that come out shaded are cleaned now, so it should go through.")


_BOOK = r"(colou?r(ing)?\s*books?|colou?ring|activity books?|the book)"
_HOW = r"(are you|is (it|the book)|how'?s|how is|status|ready|done|finished|working on|still|progress|going|yet)"
STATUS_DIRECT = (rf"^(?!.*\b(make|create|design|draw|start)\b(?!.*\b(are you|how|status|ready|done|finished|yet)\b))"
                 rf".*(\b{_HOW}\b.*\b{_BOOK}\b|\b{_BOOK}\b.*\b{_HOW}\b)")


class ColoringBookStatus(Skill):
    name = "coloring_book_status"
    description = "Whether Tony is making a coloring/activity book right now, how far he is, or what happened to the last one."
    keywords = "coloring book status progress ready done are you designing the book how far"
    direct = STATUS_DIRECT
    trigger_only = True
    triggers = STATUS_DIRECT
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        return book_status(self.ctx.memory)


class MakeColoringBook(Skill):
    name = "make_coloring_book"
    description = ("MAKE a kids' coloring / color-by-number / activity book, start to finish, in the background (10-25 "
                   "min), and report when done. kind: coloring | color_by_number (numbered areas, colour key, answer "
                   "key) | activity (colouring + colour-by-number + mazes + word tracing). format: printable (DEFAULT: "
                   "Letter + A4 PDFs to sell as instant downloads on Etsy/Gumroad, 4 listing pictures, listing text "
                   "with 13 tags, zip) | paperback (Amazon KDP interior + cover PDFs). Do it; don't list steps.")
    keywords = ("coloring colouring book kids children kdp amazon print on demand activity book pages passive income "
                "make create design publish")
    triggers = TRIGGERS
    parameters = {"type": "object", "properties": {
        "theme": {"type": "string", "description": "e.g. 'farm animals', 'cute dinosaurs', 'African animals'"},
        "pictures": {"type": "integer", "minimum": 10, "maximum": 50, "default": 25},
        "age": {"type": "string", "default": "4-8"},
        "kind": {"type": "string", "enum": ["coloring", "color_by_number", "activity"], "default": "activity"},
        "format": {"type": "string", "enum": ["printable", "paperback"], "default": "printable"},
        "style_image": {"type": "string", "description": "path of an example picture to copy the drawing STYLE of "
                                                         "(e.g. a photo the user sent); remembered for next time"}},
        "required": ["theme"]}
    risky = True
    trigger_only = True

    def describe_call(self, args: dict) -> str:
        n = int(args.get("pictures") or 25)
        kind = {"coloring": "coloring", "color_by_number": "colour-by-number",
                "activity": "activity (colouring, colour-by-number, mazes, tracing)"}[args.get("kind") or "activity"]
        fmt = ("printable download (Letter + A4 PDFs, listing pictures and text for Etsy/Gumroad)"
               if (args.get("format") or "printable") == "printable" else "Amazon KDP paperback (interior + cover PDFs)")
        return (f"make a {n}-page {kind} book about “{args.get('theme')}” (ages {args.get('age') or '4-8'}) as a {fmt}: "
                f"AI pictures, 10-25 minutes in the background; files go to Documents/Tony Books")

    def precheck(self, args: dict) -> str | None:
        from jarvis.coloring_book import trademark_in
        hit = trademark_in(args.get("theme", ""))
        if hit:
            return (f"'{hit}' is a trademarked character/brand: Amazon removes such books and can close the KDP "
                    "account. Suggest an original theme instead (e.g. 'friendly dinosaurs').")
        if not getattr(self.ctx, "router", None):
            return "no AI model is available to plan the book"
        if (args.get("kind") or "activity") != "coloring":
            try:
                import numpy  # noqa: F401
            except ImportError:
                return ("colour-by-number pages need the numpy package: tell the user to run  pip install numpy  (or "
                        "update Tony, which installs it), or make a plain coloring book (kind=coloring) now")
        return None

    def _style(self, style_image: str = "") -> str:
        """The example picture to draw like: the one given now (remembered), else the last one the user gave."""
        mem = getattr(self.ctx, "memory", None)
        if style_image and Path(style_image).expanduser().is_file():
            if mem is not None:
                mem.kv_set("coloring:style_image", str(Path(style_image).expanduser()))
            return str(Path(style_image).expanduser())
        saved = mem.kv_get("coloring:style_image", "") if mem is not None else ""
        return saved if saved and Path(saved).is_file() else ""

    def run(self, theme: str, pictures: int = 25, age: str = "4-8", kind: str = "activity",
            format: str = "printable", style_image: str = "") -> str:
        style_image = self._style(style_image)
        from jarvis.coloring_book import BookError, make_book
        slug = re.sub(r"[^A-Za-z0-9]+", "-", theme).strip("-")[:40] or "coloring-book"
        folder = Path.home() / "Documents" / "Tony Books" / slug
        app = getattr(self.ctx, "app", None)
        say = getattr(app, "say", None)
        ch = channels.current()

        mem = getattr(self.ctx, "memory", None)
        state = {"theme": theme, "kind": kind, "format": format, "status": "running", "step": "starting",
                 "started": time.time(), "pictures": int(pictures)}

        def track(**changes):                       # "are you designing the book?" reads this
            state.update(changes)
            if mem is not None:
                try:
                    mem.kv_set(JOB_KEY, json.dumps(state))
                except Exception:
                    pass

        def job():
            track()
            try:
                info = make_book(theme, self.ctx.router, self.ctx.config or {}, folder, pictures, age, kind=kind,
                                 fmt=format, style_image=style_image, progress=lambda m: track(step=m))
            except (BookError, Exception) as e:
                track(status="failed", step=str(e)[:300], ended=time.time())
                msg = f"📕 I couldn't finish the coloring book about “{theme}”: {e}"
                return say(msg, alert=True) if say else None
            track(status="done", ended=time.time(), title=info.get("title", ""),
                  where=info.get("folder", ""), pages_done=info.get("pictures"))
            msg = done_message(info)
            if say:
                say(msg, alert=True)
            send = getattr(ch, "send_file", None)
            if send and type(ch).__name__ == "TelegramChannel":     # on the phone: the files themselves too
                keys = (("letter", "a4", "listing") if info.get("format") == "printable" else ("cover", "interior", "listing"))
                files = [info[k] for k in keys if info.get(k)] + (info.get("images") or [])[:1]
                for f in files:
                    try:
                        send(f, Path(f).name)
                    except Exception:
                        pass

        if say:
            threading.Thread(target=job, daemon=True, name="coloring-book").start()
            styled = " in the style of your example picture" if style_image else ""
            return (f"Started: your {int(pictures)}-page book about “{theme}”{styled}. I'm making it in the "
                    "background (about 10-25 minutes) and I'll message you when the files are ready. You can keep "
                    "using me meanwhile.")
        try:                                                            # no way to report later: do it now
            info = make_book(theme, self.ctx.router, self.ctx.config or {}, folder, pictures, age,
                             progress=channels.progress, kind=kind, fmt=format, style_image=style_image)
        except BookError as e:
            raise SkillError(str(e)) from e
        return done_message(info)


def done_message(info: dict) -> str:
    if info.get("format") == "printable":
        return printable_message(info)
    skipped = (f"\n({len(info['skipped'])} planned picture(s) didn't come out clean and were left out.)"
               if info["skipped"] else "")
    return (f"📕 Your coloring book is ready: “{info['title']}”, {info['pictures']} pictures, {info['pages']} pages.\n"
            f"• Interior (upload as the manuscript): {info['interior']}\n"
            f"• Cover (upload as the cover PDF): {info['cover']}\n"
            f"• Title, description, keywords, settings and the AI-content answer: {info['listing']}\n"
            f"At ${info['price']:.2f} you'd make about ${info['royalty']:.2f} per copy (check KDP's calculator)."
            f"{skipped}\nNext: look through the pages, then upload at kdp.amazon.com (Create > Paperback). When KDP asks "
            "about AI-generated content, answer Yes for images.")


def printable_message(info: dict) -> str:
    skipped = (f"\n({len(info['skipped'])} planned page(s) didn't come out clean and were left out.)"
               if info["skipped"] else "")
    big = (f"\n⚠ {', '.join(info['too_big'])} is over Etsy's 20 MB per file: sell it on Gumroad, or make a shorter book."
           if info.get("too_big") else "")
    answers = f" plus an answer key" if info.get("answers") else ""
    return (f"📕 Your printable book is ready: “{info['title']}”, {info['pictures']} pages{answers}.\n"
            f"• PDFs to sell (upload both): {info['letter']} and {info['a4']}\n"
            f"• The same two in one zip: {info['zip']}\n"
            f"• Listing pictures (upload 1-cover first): {Path(info['images'][0]).parent if info['images'] else ''}\n"
            f"• Title, description, 13 tags, price and the AI note: {info['listing']}{skipped}{big}\n"
            "Next: look through the PDF, then create a digital listing on Etsy (or Gumroad), add the pictures and "
            "the two PDFs, and paste in the listing text.")


class MakeColoringPage(Skill):
    name = "make_coloring_page"
    description = ("DESIGN ONE coloring page (or one colour-by-number page) right now so the user can SEE it: about a "
                   "minute, in their chosen style, and the picture is sent to them. Use for 'design one', 'show me a "
                   "sample', 'let me see one'. For a whole book use make_coloring_book.")
    keywords = "design one coloring page sample show me let me see example picture draw colour by number one page"
    triggers = TRIGGERS
    trigger_only = True
    parameters = {"type": "object", "properties": {
        "subject": {"type": "string", "description": "what to draw, e.g. 'a happy lion cub in a jungle'; empty = Tony picks"},
        "kind": {"type": "string", "enum": ["coloring", "color_by_number"], "default": "coloring"},
        "age": {"type": "string", "default": "4-8"},
        "style_image": {"type": "string", "description": "path of a picture the user sent as the example of the "
                                                         "style they want ('like this'); remembered for later"}}}

    def run(self, subject: str = "", kind: str = "coloring", age: str = "4-8", style_image: str = "") -> str:
        from jarvis.coloring_book import BookError, make_sample

        from .base import report
        channels.progress("drawing your sample page (about a minute)")
        style = MakeColoringBook(self.ctx)._style(style_image)
        try:
            out = make_sample(subject, self.ctx.config or {}, Path.home() / "Documents" / "Tony Books" / "samples",
                              kind=kind, age=age, style_image=style)
        except BookError as e:
            raise SkillError(str(e)) from e
        where = None
        try:
            where = channels.send_file(out["page"], f"Sample page: {out['subject'][:80]}")
            if out["answer"]:
                channels.send_file(out["answer"], "Answer key (how it looks coloured in)")
        except Exception:
            where = None
        what = "colour-by-number page" if kind == "color_by_number" else "coloring page"
        sent = f"I've sent it to you on {where}." if where else f"It's saved at {out['page']}."
        styled = " in the style of your example picture" if style else ""
        return report(f"🎨 Here's a sample {what}{styled}: {out['subject']}. {sent}\n"
                      "Tell me what to change (more or less detail, thicker lines, another animal), or say 'make the "
                      "whole book' and I'll make it in this style.")
