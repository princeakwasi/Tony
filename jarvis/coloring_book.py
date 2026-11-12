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
Pages: exactly {n} pictures, each a different, simple, cute subject that fits the theme (one main subject per page,
easy to color, no text in the picture). No characters from films, TV, games or brands; original ones only.
Write the Amazon listing too: honest, no claims you can't back (no "bestselling", no "award-winning").
Reply with JSON only:
{{"title": "max 60 chars", "subtitle": "max 120 chars, e.g. 'Fun and Easy Coloring Pages for Kids Ages 4-8'",
  "pages": ["subject 1", "subject 2", ...],
  "description": "120-200 words for the Amazon page, plain text, mention the page count ({n} single-sided pictures)",
  "keywords": ["7 search phrases buyers type, each under 50 characters"],
  "categories": ["2 Amazon book categories that fit"]}}"""


def plan_book(router, theme: str, n: int, age: str) -> dict:
    from jarvis.skills.research import writer_role
    raw = router.chat(writer_role(router), [{"role": "user", "content": PLAN.format(theme=theme, n=n, age=age)}],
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
            "categories": [str(c) for c in (plan.get("categories") or [])][:2]}


# ---- pictures -> clean line art ------------------------------------------------------------------------------

LINE_ART = ("Black and white coloring book page for young children: {subject}. Thick clean black outlines on a pure "
            "white background, simple large shapes, cute and friendly, the whole subject in frame and centered. No "
            "shading, no grey, no color, no text, no border, no background clutter.")


def draw(subject: str, seed: int, cfg: dict) -> bytes:
    """One picture from the configured providers (Gemini, then free Pollinations, then the offline model)."""
    from jarvis import video_maker as vm
    errors = []
    for prov in vm.picture_order(cfg):
        try:
            if prov == "gemini":
                return vm.image_gemini(LINE_ART.format(subject=subject), 768, 1024,
                                       cfg.get("gemini_image_model", "gemini-2.5-flash-image"))
            if prov == "pollinations":
                return vm.image_pollinations(LINE_ART.format(subject=subject), 1024, 1325, seed)
            if prov == "local":
                return vm.image_local(LINE_ART.format(subject=subject), 768, 1024, seed, cfg)
        except Exception as e:
            errors.append(f"{prov}: {str(e)[:80]}")
    raise BookError("no picture service answered (" + "; ".join(errors) + ")")


def to_line_art(data: bytes):
    """Pure black-and-white page (8.5x11 at 300 DPI) with the drawing fitted inside the margins.
    -> (PIL image mode '1', ink share). Raises BookError if it isn't usable line art."""
    from PIL import Image, ImageFilter, ImageOps
    img = Image.open(io.BytesIO(data)).convert("L")
    img = ImageOps.autocontrast(img, cutoff=1)
    bw = img.point(lambda v: 0 if v < 170 else 255, "L")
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
        raise BookError("too much black to color in (it came out shaded or filled)")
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


def make_book(theme: str, router, cfg: dict, folder: Path, pictures: int = 25, age: str = "4-8",
              progress: Callable[[str], None] = lambda m: None, draw_fn=None) -> dict:
    """The whole book. -> {"folder", "interior", "cover", "listing", "pages", "pictures", "skipped", "title"}"""
    hit = trademark_in(theme)
    if hit:
        raise BookError(f"'{hit}' is a trademarked character or brand: Amazon removes such books and can close the "
                        "account. Pick an original theme (e.g. 'friendly dinosaurs', 'farm animals')")
    draw_fn = draw_fn or draw
    n = max(MIN_PICTURES, min(MAX_PICTURES, int(pictures)))
    vcfg = cfg.get("video") or {}
    progress("planning the pages")
    plan = plan_book(router, theme, n, age)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "pages").mkdir(exist_ok=True)
    done, skipped, used = [], [], set()
    for i, subject in enumerate(plan["pages"], 1):
        progress(f"drawing page {i} of {len(plan['pages'])}: {subject[:40]}")
        page = None
        for attempt in range(2):                    # a muddy or empty picture gets one more try
            try:
                page, _ = to_line_art(draw_fn(subject, 1000 + i * 7 + attempt, vcfg))
                break
            except Exception as e:
                why = str(e)[:100]
        if page is None:
            skipped.append(f"{subject} ({why})")
            continue
        page.save(folder / "pages" / f"{i:02d}.png")
        done.append(page)
        used.add("Gemini/Pollinations" if not vcfg.get("mode") == "offline" else "offline model")
    if len(done) < MIN_PICTURES:
        raise BookError(f"only {len(done)} usable pictures came out (at least {MIN_PICTURES} are needed): "
                        + "; ".join(skipped[:3]))
    progress("building the print files")
    pages = interior(plan["title"], done, folder / "interior.pdf")
    art = None
    try:
        from jarvis import video_maker as vm
        art, _ = vm.make_picture(f"Colorful cheerful children's coloring book cover illustration: {theme}. Bright "
                                 "colors, cute, no text, no letters", theme, 1024, 1325, 7, vcfg)
    except Exception:
        art = None
    size = cover(plan["title"], plan["subtitle"], plan["description"], art, pages, folder / "cover.pdf")
    price = float((cfg.get("coloring") or {}).get("price", 7.99))
    (folder / "listing.txt").write_text(listing_text(plan, pages, size, price, sorted(used) or ["AI"]),
                                        encoding="utf-8")
    return {"folder": str(folder), "interior": str(folder / "interior.pdf"), "cover": str(folder / "cover.pdf"),
            "listing": str(folder / "listing.txt"), "pages": pages, "pictures": len(done), "skipped": skipped,
            "title": plan["title"], "price": price, "royalty": royalty(price, pages)}
