"""Activity pages for kids' books: color-by-number (from a flat-colour cartoon), mazes and tracing pages.
Pages are greyscale PIL images, 8.5 x 11 in at 300 DPI. Only numpy and Pillow are used (no scipy)."""
from __future__ import annotations

import io
import random
from collections import deque

DPI = 300
W, H = int(8.5 * DPI), int(11 * DPI)
MARGIN = int(0.5 * DPI)

# The crayons every child has: colours are snapped to these so the key can name them.
CRAYONS = [("Red", (220, 40, 40)), ("Orange", (245, 140, 30)), ("Yellow", (250, 215, 40)),
           ("Light green", (140, 210, 90)), ("Green", (40, 150, 60)), ("Light blue", (110, 190, 240)),
           ("Blue", (40, 90, 200)), ("Purple", (130, 70, 180)), ("Pink", (245, 150, 190)),
           ("Brown", (140, 90, 50)), ("Tan", (215, 180, 130)), ("Grey", (150, 150, 150))]
WHITE, BLACK = len(CRAYONS), len(CRAYONS) + 1      # palette indexes: background, outlines


def _font(size: int):
    from jarvis.video_maker import _font as f
    return f(size)


def _palette_image():
    from PIL import Image
    pal = [c for _, c in CRAYONS] + [(255, 255, 255), (0, 0, 0)]
    flat = [v for rgb in pal for v in rgb] + [0] * (768 - 3 * len(pal))
    img = Image.new("P", (1, 1))
    img.putpalette(flat)
    return img


def snap_colours(data: bytes, max_side: int = 420):
    """The picture as a grid of crayon indexes (small, for finding areas). -> numpy uint8 array"""
    import numpy as np
    from PIL import Image, ImageFilter
    img = Image.open(io.BytesIO(data)).convert("RGB")
    img.thumbnail((max_side, max_side))
    q = img.quantize(palette=_palette_image(), dither=Image.Dither.NONE)
    q = Image.fromarray(np.array(q, dtype=np.uint8), "L").filter(ImageFilter.ModeFilter(5))   # no speckles
    return np.array(q, dtype=np.uint8)


def find_areas(grid):
    """Connected areas of one colour (4-neighbours). -> (labels int32 array, list of (colour, size))"""
    import numpy as np
    h, w = grid.shape
    labels = np.full((h, w), -1, dtype=np.int32)
    flat, lab = grid.ravel(), labels.ravel()
    info = []
    for start in range(h * w):
        if lab[start] != -1:
            continue
        colour, n = flat[start], len(info)
        lab[start] = n
        q, size = deque([start]), 0
        while q:
            p = q.popleft()
            size += 1
            y, x = divmod(p, w)
            for nb in ((p - w) if y else -1, (p + w) if y < h - 1 else -1, (p - 1) if x else -1,
                       (p + 1) if x < w - 1 else -1):
                if nb >= 0 and lab[nb] == -1 and flat[nb] == colour:
                    lab[nb] = n
                    q.append(nb)
        info.append((int(colour), size))
    return labels, info


def merge_tiny(grid, min_size: int):
    """Areas too small to colour (or to fit a number) take the colour of the neighbour they touch most."""
    import numpy as np
    for _ in range(3):
        labels, info = find_areas(grid)
        tiny = {i for i, (c, s) in enumerate(info) if s < min_size and c != BLACK}
        if not tiny:
            break
        h, w = grid.shape
        for i in tiny:
            ys, xs = np.nonzero(labels == i)
            counts: dict[int, int] = {}
            for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                ny, nx = np.clip(ys + dy, 0, h - 1), np.clip(xs + dx, 0, w - 1)
                for c in grid[ny, nx][labels[ny, nx] != i]:
                    counts[int(c)] = counts.get(int(c), 0) + 1
            if counts:
                grid[ys, xs] = max(counts, key=counts.get)
    return grid


def inner_distance(labels):
    """How deep each pixel sits inside its area (in pixels): numbers go where it's deepest."""
    import numpy as np
    inside = np.ones(labels.shape, dtype=bool)
    inside[1:, :] &= labels[1:, :] == labels[:-1, :]
    inside[:-1, :] &= labels[:-1, :] == labels[1:, :]
    inside[:, 1:] &= labels[:, 1:] == labels[:, :-1]
    inside[:, :-1] &= labels[:, :-1] == labels[:, 1:]
    dist = np.zeros(labels.shape, dtype=np.int32)
    cur = inside.copy()
    while cur.any():
        dist += cur
        nxt = cur.copy()
        nxt[1:, :] &= cur[:-1, :]
        nxt[:-1, :] &= cur[1:, :]
        nxt[:, 1:] &= cur[:, :-1]
        nxt[:, :-1] &= cur[:, 1:]
        cur = nxt
    return dist


def color_by_number(data: bytes, title: str = ""):
    """A colour-by-number page from a flat-colour cartoon. -> (page 'L' image, answer-key RGB image, colours used)"""
    import numpy as np
    from PIL import Image, ImageDraw, ImageFilter
    grid = snap_colours(data)
    h, w = grid.shape
    grid = merge_tiny(grid, max(40, (h * w) // 500))
    labels, info = find_areas(grid)
    used = sorted({c for c, _ in info if c < WHITE})
    if len(used) < 2:
        raise ValueError("the picture didn't have enough distinct colours for colour-by-number")
    number = {c: i + 1 for i, c in enumerate(used)}
    key_h = int(1.6 * DPI)
    room_w, room_h = W - 2 * MARGIN, H - 2 * MARGIN - key_h - (int(0.6 * DPI) if title else 0)
    scale = min(room_w / w, room_h / h)
    pw, ph = int(w * scale), int(h * scale)
    big = np.array(Image.fromarray(labels.astype(np.int32)).resize((pw, ph), Image.NEAREST))
    edge = np.zeros((ph, pw), dtype=bool)
    edge[1:, :] |= big[1:, :] != big[:-1, :]
    edge[:, 1:] |= big[:, 1:] != big[:, :-1]
    colour_big = np.array(Image.fromarray(grid).resize((pw, ph), Image.NEAREST))
    art = np.where(edge | (colour_big == BLACK), 0, 255).astype(np.uint8)
    art_img = Image.fromarray(art, "L").filter(ImageFilter.MinFilter(5))         # lines thick enough to see
    page = Image.new("L", (W, H), 255)
    top = MARGIN + (int(0.6 * DPI) if title else 0)
    x0 = (W - pw) // 2
    page.paste(art_img, (x0, top))
    d = ImageDraw.Draw(page)
    if title:
        f = _font(80)
        d.text(((W - d.textlength(title, font=f)) / 2, MARGIN), title, font=f, fill=0)
    dist = inner_distance(labels)
    for i, (c, _size) in enumerate(info):
        if c >= WHITE:
            continue
        ys, xs = np.nonzero(labels == i)
        k = int(np.argmax(dist[ys, xs]))
        depth = max(1, int(dist[ys[k], xs[k]]))
        fs = max(28, min(90, int(depth * scale * 0.9)))
        txt = str(number[c])
        f = _font(fs)
        cx, cy = x0 + (xs[k] + 0.5) * scale, top + (ys[k] + 0.5) * scale
        d.text((cx - d.textlength(txt, font=f) / 2, cy - fs * 0.6), txt, font=f, fill=0)
    # the key: number, crayon name, a box to colour in as a reminder
    f = _font(46)
    cols = 4
    for j, c in enumerate(used):
        row, col = divmod(j, cols)
        bx = MARGIN + col * (W - 2 * MARGIN) // cols
        by = H - MARGIN - key_h + 30 + row * 110
        d.rectangle([bx, by, bx + 70, by + 70], outline=0, width=5)
        d.text((bx + 90, by + 8), f"{number[c]} = {CRAYONS[c][0]}", font=f, fill=0)
    pal = np.array([c for _, c in CRAYONS] + [(255, 255, 255), (0, 0, 0)], dtype=np.uint8)
    answer = Image.fromarray(pal[grid], "RGB").resize((pw, ph), Image.NEAREST)   # same size as the page's picture
    return page, answer, [CRAYONS[c][0] for c in used]


def maze(rows: int, cols: int, title: str = "", seed: int = 0):
    """A maze with exactly one route from START to FINISH (recursive backtracker)."""
    from PIL import Image, ImageDraw
    rnd = random.Random(seed)
    walls = {(r, c): {"N", "S", "E", "W"} for r in range(rows) for c in range(cols)}
    seen, stack = {(0, 0)}, [(0, 0)]
    step = {"N": (-1, 0), "S": (1, 0), "E": (0, 1), "W": (0, -1)}
    back = {"N": "S", "S": "N", "E": "W", "W": "E"}
    while stack:
        r, c = stack[-1]
        options = [(d, (r + dr, c + dc)) for d, (dr, dc) in step.items()
                   if 0 <= r + dr < rows and 0 <= c + dc < cols and (r + dr, c + dc) not in seen]
        if not options:
            stack.pop()
            continue
        d, nxt = rnd.choice(options)
        walls[(r, c)].discard(d)
        walls[nxt].discard(back[d])
        seen.add(nxt)
        stack.append(nxt)
    walls[(0, 0)].discard("N")
    walls[(rows - 1, cols - 1)].discard("S")
    page = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(page)
    head = int(0.9 * DPI)
    cell = min((W - 2 * MARGIN) / cols, (H - 2 * MARGIN - head - 120) / rows)
    x0 = (W - cell * cols) / 2
    y0 = MARGIN + head + 60
    lw = max(6, int(cell / 9))
    for (r, c), ws in walls.items():
        x, y = x0 + c * cell, y0 + r * cell
        if "N" in ws:
            d.line([(x, y), (x + cell, y)], fill=0, width=lw)
        if "S" in ws:
            d.line([(x, y + cell), (x + cell, y + cell)], fill=0, width=lw)
        if "W" in ws:
            d.line([(x, y), (x, y + cell)], fill=0, width=lw)
        if "E" in ws:
            d.line([(x + cell, y), (x + cell, y + cell)], fill=0, width=lw)
    f = _font(80)
    if title:
        d.text(((W - d.textlength(title, font=f)) / 2, MARGIN), title, font=f, fill=0)
    small = _font(48)
    d.text((x0, y0 - 70), "START", font=small, fill=0)
    d.text((x0 + cell * cols - d.textlength("FINISH", font=small), y0 + cell * rows + 15), "FINISH", font=small, fill=0)
    return page


def tracing(words: list[str], title: str = "Trace the words"):
    """Theme words in pale letters to trace over, each with a line to write it again."""
    from PIL import Image, ImageDraw
    page = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(page)
    f = _font(80)
    d.text(((W - d.textlength(title, font=f)) / 2, MARGIN), title, font=f, fill=0)
    y = MARGIN + 200
    rows = [w.upper()[:10] for w in words if w.strip()][:5]
    big = _font(230)
    for word in rows:
        d.line([(MARGIN, y + 230), (W - MARGIN, y + 230)], fill=120, width=4)        # baseline
        d.line([(MARGIN, y + 60), (W - MARGIN, y + 60)], fill=200, width=3)          # top guide
        d.text((MARGIN + 40, y), word, font=big, fill=205, stroke_width=3, stroke_fill=150)
        y += 320
        d.line([(MARGIN, y + 150), (W - MARGIN, y + 150)], fill=120, width=4)        # a line to write it alone
        y += 260
        if y > H - MARGIN - 400:
            break
    return page
