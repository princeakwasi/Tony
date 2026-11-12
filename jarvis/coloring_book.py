"""Children's coloring books, ready for Amazon KDP (paperback): Tony plans the pages, draws each as clean black line art,
and builds the print-ready interior PDF, a cover PDF at KDP's exact size (spine from the page count), and the listing.

KDP paperback specs used (Amazon's published requirements):
- trim 8.5 x 11 in, black ink on white paper, no bleed inside; 300 DPI; margins here are 0.5 in all round (above
  KDP's minimums: 0.375 in inside for 24-150 pages, 0.25 in outside)
- every picture has a blank back page (single-sided: markers don't bleed through); at least 24 pages, even count
- cover: width = 0.125 + 8.5 + spine + 8.5 + 0.125 in, height = 0.125 + 11 + 0.125 in, spine = pages x 0.002252 in
  (white paper); no spine text under 80 pages; the barcode area on the back (bottom right) is left empty
"""
from __future__ import annotations

import datetime as dt
import io
import json
import re
from pathlib import Path
from typing import Callable

DPI = 300
TRIM_W, TRIM_H = 8.5, 11.0
BLEED = 0.125
MARGIN = 0.5
SPINE_PER_PAGE = 0.002252          # inches per page, white paper
MIN_PICTURES, MAX_PICTURES = 10, 50

# Characters and brands KDP removes books for (and accounts get closed over): never draw them.
TRADEMARKS = re.compile(
    r"\b(disney|pixar|marvel|dc comics|spider-?man|batman|superman|avengers|frozen|elsa|mickey|minnie|pokemon|pok[eé]mon|"
    r"pikachu|paw patrol|peppa pig|bluey|cocomelon|minecraft|roblox|fortnite|super mario|mario|sonic|barbie|hello kitty|"
    r"my little pony|transformers|lego|hot wheels|sesame street|teletubbies|star wars|harry potter|naruto|dragon ball|"
    r"bluey|gabby'?s dollhouse|thomas the tank|spongebob)\b", re.I)


class BookError(RuntimeError):
    pass


def px(inches: float) -> int:
    return round(inches * DPI)


def trademark_in(theme: str) -> str | None:
    m = TRADEMARKS.search(theme or "")
    return m.group(0) if m else None


# ---- plan ----------------------------------------------------------------------------------------------------

PLAN = """Plan a children's coloring book.
Theme: {theme}
Ages: {age}
Pages: exactly {n} pictures. Each page is ONE cute main character doing something, in its own scene that fits
the theme, written as one line, e.g. "a happy lion cub standing in a jungle with palm trees, big leaves and hanging
vines" or "a smiling elephant splashing in a river with reeds, lily pads and a rainbow". Every page a different
character or action and a different scene. No text in the pictures. No characters from films, TV, games or brands;
original ones only.
{extra}Write the shop listing too: honest, no claims you can't back (no "bestselling", no "award-winning").
Reply with JSON only:
{{"title": "max 60 chars", "subtitle": "max 120 chars, e.g. 'Fun and Easy Coloring Pages for Kids Ages 4-8'",
  "pages": ["subject 1", "subject 2", ...],
  "description": "120-200 words for the Amazon page, plain text, mention the page count ({n} single-sided pictures)",
  "keywords": ["7 search phrases buyers type, each under 50 characters"],
  "categories": ["2 Amazon book categories that fit"],
  "tags": ["13 Etsy tags, each 20 characters or fewer"],
  "maze_titles": ["for activity books: {n} short maze titles like 'Help the lion get home'"],
  "words": ["for activity books: 15 short theme words for tracing, 3-8 letters each"]}}"""


KIND_NOTE = {"coloring": "", "color_by_number": "Each picture will become a colour-by-number page: pick subjects with "
               "a few big, clear parts (e.g. a fish, a house, a flower).\n",
             "activity": "This is an activity book: pages rotate between colouring, colour-by-number, mazes and word "
                         "tracing. Pick subjects with a few big, clear parts.\n"}


def plan_book(router, theme: str, n: int, age: str, kind: str = "coloring") -> dict:
    from jarvis.skills.research import writer_role
    raw = router.chat(writer_role(router), [{"role": "user", "content": PLAN.format(
        theme=theme, n=n, age=age, extra=KIND_NOTE.get(kind, ""))}],
                      json_mode=True, temperature=0.7, max_wait=120, skip_local=True).content
    m = re.search(r"\{.*\}", raw or "", re.S)
    try:
        plan = json.loads(m.group(0)) if m else {}
    except ValueError:
        plan = {}
    pages = [str(p).strip() for p in plan.get("pages") or [] if str(p).strip() and not trademark_in(str(p))]
    pages = list(dict.fromkeys(pages))[:n]
    if len(pages) < MIN_PICTURES:
        raise BookError("the AI couldn't plan enough pages for this theme; try a broader theme")
    title = str(plan.get("title") or theme.title())[:60]
    if trademark_in(title):
        title = f"{theme.title()} Coloring Book"[:60]
    return {"title": title, "subtitle": str(plan.get("subtitle") or "Coloring Book for Kids")[:120], "pages": pages,
            "description": str(plan.get("description") or "")[:4000],
            "keywords": [str(k)[:50] for k in (plan.get("keywords") or [])][:7],
            "categories": [str(c) for c in (plan.get("categories") or [])][:2],
            "tags": [str(t)[:20] for t in (plan.get("tags") or []) if str(t).strip()][:13],
            "maze_titles": [str(t)[:40] for t in (plan.get("maze_titles") or [])],
            "words": [w for w in (re.sub(r"[^A-Za-z]", "", str(x)) for x in (plan.get("words") or [])) if 2 < len(w) <= 10]}


# ---- pictures -> clean line art ------------------------------------------------------------------------------

# The house style (from the user's example: a cute lion in a jungle scene that fills the page)
STYLE = ("Cute kawaii cartoon style: a big friendly character with large shiny eyes and a happy smile, in the middle of "
         "the page, with its scene drawn all around it so the picture fills the whole portrait page edge to edge. "
         "Clean bold black outlines of even, medium thickness; every shape closed so it can be coloured; large areas "
         "to colour. {detail}")
DETAIL = {"young": "Only a few big background elements (ages 2-4).",
          "kids": "A rich but uncluttered background: trees, big leaves, plants, ground, a few small details.",
          "older": "A detailed background with more small elements to colour (ages 8-12)."}
LINE_ART = ("Black and white children's coloring book page: {subject}. " + STYLE +
            " Pure white inside every shape: no shading, no grey, no hatching, no solid black areas except tiny eyes "
            "and nose, no text, no letters, no border, no watermark.")
FLAT_COLOUR = ("Children's colour-by-number picture: {subject}. " + STYLE +
               " Filled with 5 to 8 bright FLAT colours (no gradients, no shading, no texture), bold black outlines "
               "between the colour areas, no text, no letters, no border.")
COVER = ("Bright, colourful children's book cover illustration: {theme}. " + STYLE.format(detail=DETAIL["kids"]) +
         " Bright flat colours, no text, no letters.")


def detail_for(age: str) -> str:
    a = str(age)
    if any(x in a for x in ("2-4", "3-5", "toddler", "2-", "3-")):
        return DETAIL["young"]
    if any(x in a for x in ("8-12", "9-", "10", "11", "12", "teen")):
        return DETAIL["older"]
    return DETAIL["kids"]


def draw(subject: str, seed: int, cfg: dict, style: str = "line") -> bytes:
    """One picture from the configured providers (Gemini, then free Pollinations, then the offline model).
    cfg["_style_ref"]: an example picture whose style Gemini copies; cfg["_detail"]: how busy the scene is."""
    from jarvis import video_maker as vm
    prompt = (FLAT_COLOUR if style == "colour" else LINE_ART).format(subject=subject,
                                                                   detail=cfg.get("_detail") or DETAIL["kids"])
    errors = []
    for prov in vm.picture_order(cfg):
        try:
            if prov == "gemini":
                return vm.image_gemini(prompt, 768, 1024, cfg.get("gemini_image_model", "gemini-2.5-flash-image"),
                                       ref=cfg.get("_style_ref"))
            if prov == "pollinations":
                return vm.image_pollinations(prompt, 1020, 1360, seed)
            if prov == "local":
                return vm.image_local(prompt, 768, 1024, seed, cfg)
        except Exception as e:
            errors.append(f"{prov}: {str(e)[:80]}")
    raise BookError("no picture service answered (" + "; ".join(errors) + ")")


def extract_lines(img):
    """Keep only real lines: pixels clearly darker than the paper right around them. Even grey shading (AI pictures
    often add it) isn't a line and disappears; big solid black areas become outlines you can colour; small black
    details (pupils, noses) stay solid. -> 'L' image, 0 = line"""
    from PIL import Image, ImageChops, ImageFilter, ImageOps
    img = ImageOps.autocontrast(img.convert("L"), cutoff=1).filter(ImageFilter.MedianFilter(3))   # no JPEG specks
    k = max(9, (min(img.size) // 90) | 1)
    paper = img.filter(ImageFilter.MaxFilter(k))                  # the lightest nearby value: the paper there
    lines = ImageChops.subtract(paper, img).point(lambda v: 0 if v > 45 else 255, "L")
    # solid black: small blobs stay filled, big areas stay outlines (found on a quarter-size copy: fast)
    dark = img.point(lambda v: 0 if v < 60 else 255, "L")
    small = dark.resize((max(1, dark.width // 4), max(1, dark.height // 4)), Image.NEAREST)
    big = small.filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.MinFilter(9))      # opening: only big dark areas
    big = big.resize(dark.size, Image.NEAREST)
    blobs = ImageChops.lighter(dark, ImageOps.invert(big))       # dark AND not part of a big area
    return ImageChops.darker(lines, blobs)


def to_line_art(data: bytes):
    """Pure black-and-white page (8.5x11 at 300 DPI) with the drawing fitted inside the margins.
    -> (PIL image mode '1', ink share). Raises BookError if it isn't usable line art."""
    from PIL import Image, ImageFilter, ImageOps
    bw = extract_lines(Image.open(io.BytesIO(data)))
    box = ImageOps.invert(bw).getbbox()               # trim white space around the drawing
    if not box:
        raise BookError("the picture came out blank")
    bw = bw.crop(box)
    W, H = px(TRIM_W), px(TRIM_H)
    room_w, room_h = W - 2 * px(MARGIN), H - 2 * px(MARGIN)
    scale = min(room_w / bw.width, room_h / bw.height)
    bw = bw.resize((max(1, int(bw.width * scale)), max(1, int(bw.height * scale))), Image.LANCZOS)
    bw = bw.filter(ImageFilter.MinFilter(3))           # thicker lines: easier for small hands to stay inside
    bw = bw.point(lambda v: 0 if v < 128 else 255, "L")
    page = Image.new("L", (W, H), 255)
    page.paste(bw, ((W - bw.width) // 2, (H - bw.height) // 2))
    hist = page.histogram()
    ink = sum(hist[:128]) / (W * H)
    if ink > 0.30:
        raise BookError("too much black to colour in, even after cleaning (it came out as a dark, busy picture)")
    if ink < 0.004:
        raise BookError("almost nothing drawn")
    return page.convert("1"), ink


# ---- pages, cover, listing -----------------------------------------------------------------------------------

def _font(size: int):
    from jarvis.video_maker import _font as f
    return f(size)


def text_page(lines: list[tuple[str, int]], line_after: bool = False):
    from PIL import Image, ImageDraw
    W, H = px(TRIM_W), px(TRIM_H)
    page = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(page)
    y = px(3.0)
    for text, size in lines:
        font = _font(size)
        for ln in _wrap(d, text, font, W - 2 * px(1)):
            w = d.textlength(ln, font=font)
            d.text(((W - w) / 2, y), ln, font=font, fill=0)
            y += int(size * 1.35)
        y += int(size * 0.5)
    if line_after:
        d.line([(px(1.5), y + px(0.6)), (W - px(1.5), y + px(0.6))], fill=0, width=6)
    return page.convert("1")


def _wrap(d, text: str, font, width: int) -> list[str]:
    words, lines, cur = text.split(), [], ""
    for w in words:
        trial = f"{cur} {w}".strip()
        if d.textlength(trial, font=font) <= width:
            cur = trial
        else:
            if cur:
                lines.append(cur)
            cur = w
    return lines + ([cur] if cur else [])


def blank_page():
    from PIL import Image
    return Image.new("1", (px(TRIM_W), px(TRIM_H)), 1)


def interior(title: str, pictures: list, path: Path) -> int:
    """Title page, 'belongs to' page, then each picture with a blank back. -> page count (even, >= 24)."""
    pages = [text_page([(title, 110), ("Coloring Book", 70)]), blank_page(),
             text_page([("This book belongs to:", 80)], line_after=True), blank_page()]
    for pic in pictures:
        pages += [pic, blank_page()]
    while len(pages) < 24:
        pages.append(blank_page())
    if len(pages) % 2:
        pages.append(blank_page())
    pages[0].save(path, save_all=True, append_images=pages[1:], resolution=DPI)
    return len(pages)


def spine_inches(pages: int) -> float:
    return pages * SPINE_PER_PAGE


def cover(title: str, subtitle: str, blurb: str, art: bytes | None, pages: int, path: Path) -> tuple[float, float]:
    """Full wraparound cover (back | spine | front) at KDP's size. -> (width, height) in inches."""
    from PIL import Image, ImageDraw, ImageOps
    spine = spine_inches(pages)
    wi, hi = BLEED + TRIM_W + spine + TRIM_W + BLEED, BLEED + TRIM_H + BLEED
    W, H = px(wi), px(hi)
    img = Image.new("RGB", (W, H), (255, 214, 102))
    d = ImageDraw.Draw(img)
    front_x = px(BLEED + TRIM_W + spine)
    if art:
        pic = Image.open(io.BytesIO(art)).convert("RGB")
        pic = ImageOps.fit(pic, (W - front_x, H), Image.LANCZOS)
        img.paste(pic, (front_x, 0))
    d.rectangle([px(BLEED + TRIM_W), 0, front_x, H], fill=(70, 130, 180))          # spine colour
    safe = px(BLEED + 0.375)                                                        # text stays well inside the trim
    tf, sf = _font(150), _font(64)
    y = safe
    for ln in _wrap(d, title.upper(), tf, px(TRIM_W) - 2 * safe):
        w = d.textlength(ln, font=tf)
        d.text((front_x + (px(TRIM_W) + px(BLEED) - w) / 2, y), ln, font=tf, fill="white", stroke_width=10,
               stroke_fill=(40, 40, 90))
        y += 175
    for ln in _wrap(d, subtitle, sf, px(TRIM_W) - 2 * safe):
        w = d.textlength(ln, font=sf)
        d.text((front_x + (px(TRIM_W) + px(BLEED) - w) / 2, y + 20), ln, font=sf, fill="white", stroke_width=6,
               stroke_fill=(40, 40, 90))
        y += 80
    bf = _font(52)
    y = safe
    for ln in _wrap(d, blurb, bf, px(TRIM_W) - 2 * safe)[:16]:
        d.text((safe, y), ln, font=bf, fill=(40, 40, 60))
        y += 70
    # KDP prints the barcode here (2 x 1.2 in, bottom right of the back): keep it plain white
    bx0, by0 = px(BLEED + TRIM_W) - px(0.25) - px(2.0), H - px(BLEED + 0.25) - px(1.2)
    d.rectangle([bx0, by0, bx0 + px(2.0), by0 + px(1.2)], fill="white")
    img.save(path, resolution=DPI)
    return round(wi, 3), round(hi, 3)


def royalty(price: float, pages: int) -> float:
    """Approximate KDP paperback royalty on Amazon.com (60% of list price minus printing; black ink, 2023 rates)."""
    printing = 2.30 if pages <= 108 else 1.00 + 0.012 * pages
    return round(0.60 * price - printing, 2)


def listing_text(plan: dict, pages: int, size: tuple[float, float], price: float, used: list[str]) -> str:
    kw = "\n".join(f"  {i}. {k}" for i, k in enumerate(plan["keywords"], 1)) or "  (add 7 search phrases)"
    return f"""AMAZON KDP LISTING (paperback)

Title: {plan['title']}
Subtitle: {plan['subtitle']}
Author: [your name or pen name]

Description:
{plan['description']}

Keywords (7 boxes):
{kw}

Categories: {'; '.join(plan['categories']) or '(choose 2: Juvenile Nonfiction > Activity Books > Coloring)'}
Reading age: suggested 4-8

PRINT SETTINGS
- Ink and paper: Black & white interior, white paper
- Trim size: 8.5 x 11 in
- Bleed: No bleed
- Cover finish: Matte (common for coloring books)
- Interior file: interior.pdf ({pages} pages)
- Cover file: cover.pdf ({size[0]} x {size[1]} in, spine {spine_inches(pages):.3f} in)

AI-GENERATED CONTENT: the pictures were made with AI image tools ({', '.join(used)}). When KDP asks whether your book
contains AI-generated content, answer YES for images. Amazon requires this; hiding it can get the book removed.

PRICE: ${price:.2f} gives about ${royalty(price, pages):.2f} per copy sold on Amazon.com (approximate, using KDP's
published 2023 printing costs: check the royalty calculator on the pricing page before you publish).

Before publishing: order a printed proof copy (KDP: "Request proof copies") and check every page.
Made by Tony on {dt.date.today().isoformat()}.
"""


KINDS = ("coloring", "color_by_number", "activity")
FORMATS = ("printable", "paperback")
A4_W, A4_H = 2480, 3508          # 210 x 297 mm at 300 DPI


def answer_pages(answers: list) -> list:
    """The finished colour-by-number pictures, 4 to a page, at the back of the book."""
    from PIL import Image, ImageDraw
    out = []
    for k in range(0, len(answers), 4):
        page = Image.new("RGB", (px(TRIM_W), px(TRIM_H)), "white")
        d = ImageDraw.Draw(page)
        f = _font(80)
        d.text(((page.width - d.textlength("Answer key", font=f)) / 2, px(MARGIN)), "Answer key", font=f, fill="black")
        cw, ch = (page.width - 3 * px(MARGIN)) // 2, (page.height - px(MARGIN) * 4 - 120) // 2
        for j, img in enumerate(answers[k:k + 4]):
            pic = img.copy()
            pic.thumbnail((cw, ch))
            x = px(MARGIN) + (j % 2) * (cw + px(MARGIN)) + (cw - pic.width) // 2
            y = px(MARGIN) + 150 + (j // 2) * (ch + px(MARGIN) // 2) + (ch - pic.height) // 2
            page.paste(pic, (x, y))
            d.rectangle([x, y, x + pic.width, y + pic.height], outline="black", width=3)
        out.append(page)
    return out


def make_pages(kind: str, plan: dict, age: str, vcfg: dict, folder: Path, draw_fn, progress) -> tuple[list, list, list]:
    """-> (pages, answer-key pictures, skipped)"""
    from jarvis import activity_pages as ap
    hard = any(a in str(age) for a in ("8-12", "9", "10", "11", "12", "adult"))
    order = (["coloring", "color_by_number", "maze", "tracing"] if kind == "activity" else [kind])
    pages, answers, skipped = [], [], []
    words = plan.get("words") or [w for w in re.findall(r"[A-Za-z]{3,8}", " ".join(plan["pages"]))]
    for i, subject in enumerate(plan["pages"], 1):
        what = order[(i - 1) % len(order)]
        progress(f"making page {i} of {len(plan['pages'])} ({what.replace('_', '-')}): {subject[:40]}")
        try:
            if what == "maze":
                titles = plan.get("maze_titles") or []
                title = titles[(i // 4) % len(titles)] if titles else f"Maze {i // 4 + 1}"
                pages.append(ap.maze(18 if hard else 11, 14 if hard else 8, title, seed=i))
                continue
            if what == "tracing":
                pick = words[(i * 3) % max(1, len(words)):][:3] or words[:3]
                if pick:
                    pages.append(ap.tracing(pick))
                    continue
                what = "coloring"
            page = None
            for attempt in range(2):                # a muddy or unusable picture gets one more try
                try:
                    if what == "color_by_number":
                        data = draw_fn(subject, 1000 + i * 7 + attempt, vcfg, "colour")
                        page, answer, _ = ap.color_by_number(data, subject[:40].capitalize())
                        answers.append((page, answer))
                    else:
                        page, _ = to_line_art(draw_fn(subject, 1000 + i * 7 + attempt, vcfg))
                    break
                except Exception as e:
                    why = str(e)[:100]
            if page is None:
                skipped.append(f"{subject} ({why})")
                continue
            page.save(folder / "pages" / f"{i:02d}.png")
            pages.append(page)
        except Exception as e:
            skipped.append(f"{subject} ({str(e)[:100]})")
    return pages, answers, skipped


def make_book(theme: str, router, cfg: dict, folder: Path, pictures: int = 25, age: str = "4-8",
              progress: Callable[[str], None] = lambda m: None, draw_fn=None, kind: str = "coloring",
              fmt: str = "paperback", style_image: str = "") -> dict:
    """The whole book. -> {"folder", "files", "pages", "pictures", "skipped", "title", ...}"""
    hit = trademark_in(theme)
    if hit:
        raise BookError(f"'{hit}' is a trademarked character or brand: Amazon and Etsy remove such books and can close "
                        "the account. Pick an original theme (e.g. 'friendly dinosaurs', 'farm animals')")
    kind = kind if kind in KINDS else "coloring"
    fmt = fmt if fmt in FORMATS else "printable"
    draw_fn = draw_fn or draw
    n = max(MIN_PICTURES, min(MAX_PICTURES, int(pictures)))
    vcfg = {**(cfg.get("video") or {}), "_detail": detail_for(age)}
    if style_image:
        try:
            vcfg["_style_ref"] = Path(style_image).expanduser().read_bytes()
        except OSError:
            pass
    progress("planning the pages")
    plan = plan_book(router, theme, n, age, kind)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "pages").mkdir(exist_ok=True)
    done, answers, skipped = make_pages(kind, plan, age, vcfg, folder, draw_fn, progress)
    if len(done) < MIN_PICTURES:
        raise BookError(f"only {len(done)} usable pages came out (at least {MIN_PICTURES} are needed): "
                        + "; ".join(skipped[:3]))
    progress("building the files")
    art = None
    try:
        from jarvis import video_maker as vm
        art, _ = vm.make_picture(COVER.format(theme=theme), theme, 1020, 1360, 7, vcfg)
    except Exception:
        art = None
    extra = answer_pages([a for _, a in answers])
    info = {"folder": str(folder), "pictures": len(done), "skipped": skipped, "title": plan["title"], "kind": kind,
            "format": fmt, "answers": len(answers)}
    if fmt == "paperback":
        pages = interior(plan["title"], done + [p.convert("L") for p in extra], folder / "interior.pdf")
        size = cover(plan["title"], plan["subtitle"], plan["description"], art, pages, folder / "cover.pdf")
        price = float((cfg.get("coloring") or {}).get("price", 7.99))
        (folder / "listing.txt").write_text(listing_text(plan, pages, size, price, ["AI image tools"]), encoding="utf-8")
        info.update(interior=str(folder / "interior.pdf"), cover=str(folder / "cover.pdf"),
                    listing=str(folder / "listing.txt"), pages=pages, price=price, royalty=royalty(price, pages),
                    files=[str(folder / f) for f in ("interior.pdf", "cover.pdf", "listing.txt")])
        return info
    return {**info, **printable(plan, done, answers, extra, art, folder, cfg, kind)}


# ---- printable downloads (Etsy, Gumroad, your own site) -------------------------------------------------------

def cover_page(title: str, subtitle: str, art: bytes | None, pages: int):
    """A colour first page for the printable PDF (and the main listing picture)."""
    from PIL import Image, ImageDraw, ImageOps
    W, H = px(TRIM_W), px(TRIM_H)
    img = Image.new("RGB", (W, H), (255, 214, 102))
    if art:
        img.paste(ImageOps.fit(Image.open(io.BytesIO(art)).convert("RGB"), (W, H), Image.LANCZOS), (0, 0))
    d = ImageDraw.Draw(img)
    y = px(0.6)
    for text, size, stroke in ((title.upper(), 150, 10), (subtitle, 64, 6), (f"{pages} printable pages", 70, 6)):
        f = _font(size)
        for ln in _wrap(d, text, f, W - px(1.2)):
            d.text(((W - d.textlength(ln, font=f)) / 2, y), ln, font=f, fill="white", stroke_width=stroke,
                   stroke_fill=(40, 40, 90))
            y += int(size * 1.2)
        y += 30
    return img


def on_a4(page):
    """The same page fitted onto A4 (most of the world prints on A4, the US on Letter)."""
    from PIL import Image
    mode = "RGB" if page.mode == "RGB" else "L"
    canvas = Image.new(mode, (A4_W, A4_H), "white" if mode == "RGB" else 255)
    pic = page.convert(mode)
    pic.thumbnail((A4_W, A4_H))
    canvas.paste(pic, ((A4_W - pic.width) // 2, (A4_H - pic.height) // 2))
    return canvas


def listing_images(cover_img, pages: list, cbn: tuple | None, folder: Path, count: int, title: str) -> list[str]:
    """Square pictures for the shop listing: the cover, a page sampler, colour-by-number + answer, what you get."""
    from PIL import Image, ImageDraw
    S = 2000
    out = []

    def save(img, name):
        path = folder / "listing images" / name
        path.parent.mkdir(exist_ok=True)
        img.save(path)
        out.append(str(path))

    bg = Image.new("RGB", (S, S), (255, 244, 214))
    c = cover_img.copy()
    c.thumbnail((S - 200, S - 200))
    bg.paste(c, ((S - c.width) // 2, (S - c.height) // 2))
    save(bg, "1-cover.png")
    grid = Image.new("RGB", (S, S), (235, 245, 255))
    sample = pages[:6]
    cw, ch = (S - 160) // 3, (S - 300) // 2
    for j, pg in enumerate(sample):
        pic = pg.convert("RGB")
        pic.thumbnail((cw - 30, ch - 30))
        x, y = 40 + (j % 3) * (cw + 40), 220 + (j // 3) * (ch + 40)
        grid.paste(pic, (x + (cw - pic.width) // 2, y + (ch - pic.height) // 2))
    d = ImageDraw.Draw(grid)
    f = _font(90)
    head = f"{count} pages inside"
    d.text(((S - d.textlength(head, font=f)) / 2, 70), head, font=f, fill=(40, 40, 90))
    save(grid, "2-pages.png")
    if cbn:
        both = Image.new("RGB", (S, S), (255, 250, 240))
        left = cbn[0].convert("RGB")
        left.thumbnail((S // 2 - 80, S - 300))
        right = cbn[1].copy()
        right.thumbnail((S // 2 - 80, S - 300))
        both.paste(left, (40, 250))
        both.paste(right, (S // 2 + 40, 250 + (left.height - right.height) // 2))
        d = ImageDraw.Draw(both)
        d.text(((S - d.textlength("Colour by number + answer key", font=f)) / 2, 80), "Colour by number + answer key",
               font=f, fill=(40, 40, 90))
        save(both, "3-colour-by-number.png")
    info = Image.new("RGB", (S, S), (255, 214, 102))
    d = ImageDraw.Draw(info)
    y = 300
    for line, size in ((title, 110), ("INSTANT DOWNLOAD", 120), (f"{count} printable pages", 90),
                       ("US Letter + A4 PDFs", 90), ("Print at home, as many times as you like", 70),
                       ("Digital file: nothing is shipped", 70)):
        fnt = _font(size)
        for ln in _wrap(d, line, fnt, S - 200):
            d.text(((S - d.textlength(ln, font=fnt)) / 2, y), ln, font=fnt, fill=(40, 40, 90))
            y += int(size * 1.3)
        y += 40
    save(info, "4-what-you-get.png")
    return out


def shop_listing(plan: dict, count: int, kind: str, files: list[str], price: float) -> str:
    what = {"coloring": "coloring pages", "color_by_number": "colour-by-number pages (with an answer key)",
            "activity": "activity pages: colouring, colour-by-number (with answer key), mazes and word tracing"}[kind]
    tags = plan.get("tags") or plan.get("keywords") or []
    tag_lines = "\n".join(f"  {i}. {t}" for i, t in enumerate(tags[:13], 1)) or "  (add up to 13 tags, 20 characters each)"
    title = f"{plan['title']}: {plan['subtitle']}"[:140]
    return f"""PRINTABLE LISTING (Etsy, Gumroad or your own shop)

Title (Etsy max 140 characters):
{title}

Description:
{plan['description']}

What you get: {count} {what}, as two PDF files (US Letter 8.5 x 11 in and A4), 300 DPI. Instant download: print at
home or at a print shop, as many copies as you need for your own family or classroom.
This is a digital download: nothing will be shipped.
Pictures were made with the help of AI image tools and finished by hand-checked layout.
License: personal and classroom use. Please don't resell or share the files.

Tags (13 boxes, 20 characters each):
{tag_lines}

Files to upload: {', '.join(Path(f).name for f in files)}
Listing pictures: the 4 images in the "listing images" folder (upload 1-cover.png first).

PRICE: printable coloring/activity packs commonly sell for about $3 to $6; ${price:.2f} is a reasonable start. Look at
similar listings before you choose. Etsy charges a $0.20 listing fee and a 6.5% transaction fee (plus payment
processing), so check their current fees on the listing page.

AI: Etsy asks sellers to be open about using AI: keep the sentence about AI image tools in the description.
Made by Tony on {dt.date.today().isoformat()}.
"""


def printable(plan: dict, pages: list, answers: list, answer_pages_: list, art: bytes | None, folder: Path,
              cfg: dict, kind: str) -> dict:
    """Two PDFs (Letter, A4) with a colour cover page first, listing pictures, the listing text and a zip."""
    import zipfile
    count = len(pages)
    first = cover_page(plan["title"], plan["subtitle"], art, count)
    body = [p.convert("L") for p in pages] + list(answer_pages_)
    letter = folder / "printable-letter.pdf"
    first.save(letter, save_all=True, append_images=body, resolution=DPI)
    a4 = folder / "printable-A4.pdf"
    on_a4(first).save(a4, save_all=True, append_images=[on_a4(p) for p in body], resolution=DPI)
    imgs = listing_images(first, [p.convert("L") for p in pages], answers[0] if answers else None, folder, count,
                          plan["title"])
    price = float((cfg.get("coloring") or {}).get("printable_price", 4.50))
    listing = folder / "listing.txt"
    listing.write_text(shop_listing(plan, count, kind, [str(letter), str(a4)], price), encoding="utf-8")
    bundle = folder / "upload-these.zip"
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(letter, letter.name)
        z.write(a4, a4.name)
    big = [f.name for f in (letter, a4) if f.stat().st_size > 20 * 2**20]     # Etsy: 20 MB per file
    return {"letter": str(letter), "a4": str(a4), "listing": str(listing), "images": imgs, "zip": str(bundle),
            "pages": 1 + count + len(answer_pages_), "price": price, "too_big": big,
            "files": [str(letter), str(a4), str(listing), str(bundle)] + imgs}


# ---- one sample page, to look at now ---------------------------------------------------------------------------

SAMPLE_SUBJECTS = ["a happy lion cub standing in a jungle with palm trees, big leaves and hanging vines",
                   "a smiling baby elephant splashing in a river with reeds, lily pads and a rainbow",
                   "a cheerful giraffe eating leaves from a tall acacia tree on the savanna, with a sun and clouds",
                   "a friendly turtle on a sandy beach with seashells, palm trees and waves",
                   "a playful monkey swinging on a vine in a rainforest with big flowers and leaves"]


def make_sample(subject: str, cfg: dict, folder: Path, kind: str = "coloring", age: str = "4-8",
                style_image: str = "", draw_fn=None, tries: int = 3) -> dict:
    """ONE page in the house style, to look at before making a whole book. -> {"page", "answer", "subject"}"""
    import random
    from jarvis import activity_pages as ap
    hit = trademark_in(subject or "")
    if hit:
        raise BookError(f"'{hit}' is a trademarked character: books with it get removed from Etsy/Amazon. Pick an "
                        "original subject")
    subject = (subject or "").strip() or random.choice(SAMPLE_SUBJECTS)
    vcfg = {**(cfg.get("video") or {}), "_detail": detail_for(age)}
    if style_image:
        try:
            vcfg["_style_ref"] = Path(style_image).expanduser().read_bytes()
        except OSError:
            pass
    draw_fn = draw_fn or draw
    folder.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    why = ""
    for attempt in range(tries):
        try:
            if kind == "color_by_number":
                page, answer, _ = ap.color_by_number(draw_fn(subject, 500 + attempt, vcfg, "colour"))
                p, a = folder / f"sample-{stamp}.png", folder / f"sample-{stamp}-answer.png"
                page.save(p, dpi=(DPI, DPI))
                answer.save(a)
                return {"page": str(p), "answer": str(a), "subject": subject}
            page, _ = to_line_art(draw_fn(subject, 500 + attempt, vcfg))
            p = folder / f"sample-{stamp}.png"
            page.save(p, dpi=(DPI, DPI))
            return {"page": str(p), "answer": None, "subject": subject}
        except Exception as e:
            why = str(e)[:160]
    raise BookError(f"the picture didn't come out clean after {tries} tries ({why})")
