"""Turn one page into blocks in reading order (headings, text, tables, figures), from glyph positions and drawn rules.

Coordinates are points from the top left of the page as the reader sees it, so page rotation is already applied.
"""
import collections
import ctypes
import itertools
import math
import re
import statistics
import unicodedata
from dataclasses import dataclass, field

import pypdfium2.raw as C

MAX_PATHS = 20000  # a vector map can hold far more; past this only the text matters
BULLET = re.compile(r"(?:[•◦▪●○■□–—*·➤►✓-]|\(?\d{1,2}[.)]|\(?[a-zA-Z][.)])$")
ITEM = re.compile(r"\s*(?:[•◦▪●○■□➤►✓·]|[-–—*]\s|\(?\d{1,2}[.)]\s|\(?[a-zA-Z][.)]\s)")
CAPTION = re.compile(r"\s*(?:fig(?:ure|ura|\.)?|table|tabla|map|mapa|plate|photo|chart|diagram|exhibit|scheme|图|圖|図|表|شكل|جدول)\s*[\dA-Z.:]",
                     re.I)


BOLD = re.compile(r"bold|black|heavy|demi|[-,]bd\b", re.I)


@dataclass(slots=True)
class Seg:
    """A run of text on one line, or a picture (fig)."""
    x0: float
    y0: float
    x1: float
    y1: float
    base: float
    size: float
    text: str = ""
    bold: int = 0  # how many of its letters are bold
    fig: bool = False
    cuts: list = field(default_factory=list)  # (end of a word, start of the next, its place in the text)
    made: object = None  # a finished block (a table with drawn cells) that takes this place


@dataclass(slots=True)
class Block:
    kind: str  # heading, text, item, table, figure, caption
    box: tuple
    text: str = ""
    size: float = 0
    bold: bool = False
    rows: list = field(default_factory=list)
    header: bool = False
    cols: list = field(default_factory=list)  # x ranges of a table's columns, to join it across pages
    level: int = 0
    guess: bool = False  # nothing but its wording makes the first row a header


def union(items):
    return min(s.x0 for s in items), min(s.y0 for s in items), max(s.x1 for s in items), max(s.y1 for s in items)


class Frame:
    """Maps PDF user space to the page as shown, then turns it so that text of one direction runs left to right."""

    def __init__(self, page):
        self.w, self.h = page.get_size()
        sx, sy, x, y = int(self.w * 100), int(self.h * 100), ctypes.c_int(), ctypes.c_int()

        def at(px, py):
            C.FPDF_PageToDevice(page, 0, 0, sx, sy, 0, px, py, x, y)
            return x.value / 100, y.value / 100
        (self.e, self.f), (ax, ay), (cx, cy) = at(0, 0), at(1000, 0), at(0, 1000)
        self.a, self.b = (ax - self.e) / 1000, (ay - self.f) / 1000
        self.c, self.d = (cx - self.e) / 1000, (cy - self.f) / 1000

    def point(self, x, y):
        return self.a * x + self.c * y + self.e, self.b * x + self.d * y + self.f

    def box(self, l, b, r, t):
        (x0, y0), (x1, y1) = self.point(l, b), self.point(r, t)
        return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)

    def quarter(self, ma, mb):
        """0 for text that runs to the right, 1 up, 2 upside down, 3 down."""
        return round(math.atan2(-(self.b * ma + self.d * mb), self.a * ma + self.c * mb) / (math.pi / 2)) % 4

    def turn(self, q, box):
        x0, y0, x1, y1 = box
        return {0: box, 1: (self.h - y1, x0, self.h - y0, x1), 2: (self.w - x1, self.h - y1, self.w - x0, self.h - y0),
                3: (y0, self.w - x1, y1, self.w - x0)}[q]

    def back(self, q, box):
        x0, y0, x1, y1 = box
        return {0: box, 1: (y0, self.h - x1, y1, self.h - x0), 2: (self.w - x1, self.h - y1, self.w - x0, self.h - y0),
                3: (self.w - y1, x0, self.w - y0, x1)}[q]


def letter(u, half=0):
    """The character for what PDFium gives. On Windows it gives the letters beyond 65,535, such as those of mathematics, in two halves: half is the one before."""
    if 0xDC00 <= u < 0xE000:
        u = 0x10000 + (half - 0xD800 << 10) + u - 0xDC00 if half else 0xFFFD
    if 0x1D400 <= u < 0x1D800:  # an italic x in a formula is an x for everybody who looks for it
        return unicodedata.normalize("NFKC", chr(u))
    # a sign that the font doesn't name is shown as unknown: dropping it would turn "m s⁻¹" into "m s¹"
    return "-" if u in (2, 0xFFFE, 0xAD) else "\ufffd" if u in (0, 0xFFFF) else chr(u)


def segments(page, frame):
    """Text runs by direction: {quarter: [Seg]}. A run ends at a wide gap, so table cells stay apart."""
    tp = page.get_textpage()
    out, cur, space, cache, where, last = {}, None, "", {}, None, 0
    ox, oy, rect, m = ctypes.c_double(), ctypes.c_double(), C.FS_RECTF(), C.FS_MATRIX()
    name, flags = ctypes.create_string_buffer(100), ctypes.c_int()
    half = 0
    for i in range(tp.count_chars()):
        u = C.FPDFText_GetUnicode(tp, i)
        if 0xD800 <= u < 0xDC00:
            half = u
            continue
        if u in (10, 13) or (u == 0 and C.FPDFText_IsGenerated(tp, i) == 1):
            continue
        ch, half = letter(u, half), 0
        if ch.isspace():
            space = space or ("made" if C.FPDFText_IsGenerated(tp, i) == 1 else "real")
            continue
        obj = ctypes.cast(C.FPDFText_GetTextObject(tp, i), ctypes.c_void_p).value
        if obj not in cache:
            C.FPDFText_GetMatrix(tp, i, m)
            size = C.FPDFText_GetFontSize(tp, i) * (math.hypot(m.c, m.d) or 1)
            C.FPDFText_GetFontInfo(tp, i, name, 100, flags)  # browsers and Office give no weight, only the font's name tells
            bold = C.FPDFText_GetFontWeight(tp, i) >= 600 or bool(flags.value & 1 << 18) or bool(BOLD.search(name.value.decode(errors="replace")))
            cache[obj] = size, bold, frame.quarter(m.a, m.b)
        size, bold, q = cache[obj]
        if not C.FPDFText_GetLooseCharBox(tp, i, rect) or size < 1:
            continue
        x0, y0, x1, y1 = frame.turn(q, frame.box(rect.left, rect.bottom, rect.right, rect.top))
        if x1 < x0 or y1 < y0:  # it lies outside the page
            continue
        C.FPDFText_GetCharOrigin(tp, i, ox, oy)
        px, py = frame.point(ox.value, oy.value)
        base = frame.turn(q, (px, py, px, py))[1]
        if cur is not None and where == q:
            gap, tall = x0 - cur.x1, max(size, cur.size)
            near = abs(base - cur.base) < 0.45 * tall and min(y1, cur.y1) > max(y0, cur.y0)
            # "fi" or "ffl" as one glyph: its letters all stand at the place of the first one
            if near and (-0.6 * tall < gap or not space and abs(x0 - last) < 0.05 * tall) and gap < (1.2 if space == "real" else 0.95) * tall:
                if space:
                    cur.cuts.append((cur.x1, x0, len(cur.text) + 1))
                cur.text += (" " if space else "") + ch
                cur.x1, cur.y0, cur.y1 = max(cur.x1, x1), min(cur.y0, y0), max(cur.y1, y1)
                if size > cur.size * 1.1:  # began with a small raised character
                    cur.size, cur.base = size, base
                cur.bold += bold
                space, last = "", x0
                continue
        last = x0
        cur, where, space = Seg(x0, y0, x1, y1, base, size, ch, int(bold)), q, ""
        out.setdefault(q, []).append(cur)
    return out


def stretched(segs):
    """Put justified lines of few words together again: their gaps are wide, but all of one width, which the gaps between cells never are."""
    ls = lines([s for s in segs if not s.fig])
    starts = [{round(s.x0) for s in l} for l in ls]
    gone = set()
    for n, l in enumerate(ls):
        k = 0
        while k < len(l) - 1:
            gap, j = l[k + 1].x0 - l[k].x1, k
            same = lambda g: abs(g - gap) < max(0.5, 0.04 * gap)
            inner = lambda s: all(same(b - a) for a, b, _ in s.cuts)
            if 0 < gap < 8 * l[k].size and inner(l[k]):
                while j + 1 < len(l) and same(l[j + 1].x0 - l[j].x1) and inner(l[j + 1]) and abs(l[j + 1].size - l[k].size) < 0.1:
                    j += 1
            run = l[k:j + 1]
            words = " ".join(s.text for s in run).split()
            near = set().union(*(starts[m] for m in (n - 2, n - 1, n + 1, n + 2) if 0 <= m < len(ls) and abs(ls[m][0].base - l[0].base) < 5 * l[0].size))
            if len(words) > 2 and len(run) > 1 and sum(w.strip(".,;:()").isalpha() for w in words) > 0.7 * len(words) and sum(round(s.x0) in near for s in run[1:]) < 0.5 * (len(run) - 1):
                first = run[0]
                for s in run[1:]:
                    at = len(first.text) + 1
                    first.cuts += [(first.x1, s.x0, at)] + [(a, b, c + at) for a, b, c in s.cuts]
                    first.text += " " + s.text
                    first.bold += s.bold
                    first.x1, first.y0, first.y1 = s.x1, min(first.y0, s.y0), max(first.y1, s.y1)
                    gone.add(id(s))
            k = j + 1
    return [s for s in segs if id(s) not in gone]


def drawings(page, frame):
    """Horizontal and vertical rules, filled boxes, picture boxes, and how many other shapes sit where."""
    across, down, fills, images, shapes = [], [], [], [], []
    l, b, r, t = (ctypes.c_float() for _ in range(4))
    for n, obj in enumerate(page.get_objects(max_depth=5)):
        if n > MAX_PATHS:
            break
        if obj.type not in (C.FPDF_PAGEOBJ_PATH, C.FPDF_PAGEOBJ_IMAGE, C.FPDF_PAGEOBJ_SHADING):
            continue
        if not C.FPDFPageObj_GetBounds(obj, l, b, r, t):
            continue
        x0, y0, x1, y1 = box = frame.box(l.value, b.value, r.value, t.value)
        w, h = x1 - x0, y1 - y0
        if obj.type == C.FPDF_PAGEOBJ_IMAGE:
            images.append((max(0, x0), max(0, y0), min(frame.w, x1), min(frame.h, y1)))
        elif h <= 2.5 and w >= 15:
            across.append((x0, x1, (y0 + y1) / 2))
        elif w <= 2.5 and h >= 8:
            down.append((y0, y1, (x0 + x1) / 2))
        elif C.FPDFPath_CountSegments(obj) <= 6 and w >= 15 and h >= 6:
            fills.append(box)
        else:
            shapes.append(box)
    return lengthened(across), lengthened(down), side_by_side(fills), images, shapes


def lengthened(rules):
    """Browsers and Office draw the lines of a table cell by cell: put the pieces of one line together."""
    out = []
    for a, b, at in sorted(rules, key=lambda r: (round(r[2]), r[0])):
        for k in range(len(out) - 1, max(-1, len(out) - 4), -1):
            a0, b0, at0 = out[k]
            if abs(at - at0) < 1.2 and a <= b0 + 2.5 and b >= a0 - 2.5:
                out[k] = min(a, a0), max(b, b0), at0
                break
        else:
            out.append((a, b, at))
    return out


def side_by_side(fills):
    """The same for tinted cells: cells of one row become one box."""
    out = []
    for x0, y0, x1, y1 in sorted(fills, key=lambda f: (round(f[1]), round(f[3]), f[0])):
        if out and abs(out[-1][1] - y0) < 1.2 and abs(out[-1][3] - y1) < 1.2 and x0 <= out[-1][2] + 2.5:
            out[-1] = out[-1][0], out[-1][1], max(x1, out[-1][2]), out[-1][3]
        else:
            out.append((x0, y0, x1, y1))
    return out


def drawn_figures(shapes, frame):
    """Areas where many small shapes lie close together: charts and line drawings without a bitmap."""
    if len(shapes) < 25:
        return []
    cell = 18.0
    seen = collections.Counter()
    for x0, y0, x1, y1 in shapes:
        if (x1 - x0) * (y1 - y0) > 0.5 * frame.w * frame.h:
            continue
        for gx in range(int(x0 / cell), int(x1 / cell) + 1):
            for gy in range(int(y0 / cell), int(y1 / cell) + 1):
                seen[gx, gy] += 1
    out = []
    for group in islands(seen):
        box = (min(g[0] for g in group) * cell, min(g[1] for g in group) * cell,
               (max(g[0] for g in group) + 1) * cell, (max(g[1] for g in group) + 1) * cell)
        inside = sum(box[0] <= (s[0] + s[2]) / 2 <= box[2] and box[1] <= (s[1] + s[3]) / 2 <= box[3] for s in shapes)
        if inside >= 25 and box[2] - box[0] > 70 and box[3] - box[1] > 70:
            out.append((box[0], box[1], min(frame.w, box[2]), min(frame.h, box[3])))
    return out


def columns(runs, w, h):
    """Where a page full of text falls into columns: (degrees to turn it by, [x of each cut]). runs: [(x0, y0, x1, y1, ...)], the lines on it."""
    best = 0, 0.0, []
    for tilt in (t / 10 for t in sorted(range(-20, 21), key=abs)):
        slope, cover = math.tan(math.radians(tilt)), [0] * (int(w) + 2)
        for x0, y0, x1, y1, *_ in runs:
            shift = slope * ((y0 + y1) / 2 - h / 2)
            for x in range(max(0, int(x0 + shift)), min(len(cover), int(x1 + shift) + 1)):
                cover[x] += 1
        free, gaps, start = 0.03 * max(cover), [], None  # a headline may go across
        for x, n in enumerate(cover):
            if n <= free:
                start = x if start is None else start
            elif start is not None:
                gaps, start = gaps + [(start, x)] * (start > 0.08 * w and x < 0.92 * w and x - start >= 3), None
        size = sum(b - a for a, b in gaps)
        if size > best[0]:
            best = size, tilt, [(a + b) / 2 for a, b in gaps]
    return best[1:]


def ink_figures(image, scale, words, frame, cell=9.0):
    """Pictures on a scanned page: areas with a lot of ink where OCR found no text, and large drawings in thin lines (graphs) with few words in them."""
    grey = image.convert("L")
    grid = grey.resize((max(1, int(frame.w / cell)), max(1, int(frame.h / cell))), resample=4)  # 4: average of each cell
    gw, gh = grid.size
    cells = list(grid.get_flattened_data())
    paper = sorted(cells)[int(len(cells) * 0.8)]
    inked = {(k % gw, k // gw) for k, v in enumerate(cells) if v < paper - 18}
    for x0, y0, x1, y1 in words:
        for gx in range(int(x0 / cell), int(x1 / cell) + 1):
            for gy in range(int(y0 / cell), int(y1 / cell) + 1):
                inked.discard((gx, gy))
    out = []
    for group in islands(inked):
        xs, ys = [g[0] for g in group], [g[1] for g in group]
        box = min(xs) * cell, min(ys) * cell, (max(xs) + 1) * cell, (max(ys) + 1) * cell
        size = (box[2] - box[0]) * (box[3] - box[1])
        inside = [w for w in words if overlap(w, box) > 0.5]
        written = sum((w[2] - w[0]) * (w[3] - w[1]) for w in inside) / max(1, size)
        ink = len(group) * cell * cell / max(1, size)
        page = frame.w * frame.h
        if min(box[2] - box[0], box[3] - box[1]) > 50 and (size > min(0.04 * page, 20000) and ink > 0.25 or 0.05 * page < size < 0.8 * page and ink > 0.05 and written < 0.12):
            for w in words:  # the numbers along the axes belong to it
                if (w[2] - w[0] < 0.5 * (box[2] - box[0]) and w[0] < box[2] + 2 * cell and w[2] > box[0] - 2 * cell and w[1] < box[3] + 2 * cell and w[3] > box[1] - 2 * cell):
                    box = min(box[0], w[0]), min(box[1], w[1]), max(box[2], w[2]), max(box[3], w[3])
            out.append((max(0, box[0]), max(0, box[1]), min(frame.w, box[2]), min(frame.h, box[3])))
    return [b for b in out if not any(o is not b and overlap(b, o) > 0.8 and (o[2] - o[0]) * (o[3] - o[1]) > (b[2] - b[0]) * (b[3] - b[1]) for o in out)]


def islands(cells):
    """Groups of touching grid cells."""
    left = set(cells)
    while left:
        todo, group = [left.pop()], []
        while todo:
            g = todo.pop()
            group.append(g)
            for n in ((g[0] + dx, g[1] + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)):
                if n in left:
                    left.remove(n)
                    todo.append(n)
        yield group


# --- scanned pages (pure image geometry, no OCR model) -------------------------------------------------------------

def noise_ratio(image):
    """Share of isolated impulse pixels (salt-and-pepper noise on degraded 1-bit scans)."""
    import numpy as np
    g = np.asarray(image.convert("L"), dtype=np.int16)
    if g.shape[0] < 8 or g.shape[1] < 8:
        return 0.0
    p = np.pad(g, 1, mode="edge")
    dark_nb = sum(
        (p[dy:dy + g.shape[0], dx:dx + g.shape[1]] < 128).astype(np.int8)
        for dy in range(3) for dx in range(3) if not (dy == 1 and dx == 1)
    )
    return float(np.mean(((g < 128) & (dark_nb <= 1)) | ((g >= 128) & (dark_nb >= 7))))


def _max_run(mask):
    """Longest contiguous True run in a 1-D boolean numpy array."""
    import numpy as np
    if not mask.any():
        return 0
    p = np.concatenate(([False], mask, [False]))
    d = np.diff(p.astype(np.int8))
    s, e = np.where(d == 1)[0], np.where(d == -1)[0]
    return int((e - s).max()) if len(s) else 0


def image_columns(image, page_w, page_h):
    """Detect vertical column gutters on a scanned page purely from ink projection. Returns (tilt_deg, [x_pt, ...])."""
    import numpy as np
    from PIL import ImageFilter
    im = image
    if noise_ratio(im) >= 0.005:
        im = im.convert("L").filter(ImageFilter.MedianFilter(3)).convert("RGB")
    tw = 320
    th = max(64, int(round(im.height * tw / max(1, im.width))))
    g = np.asarray(im.convert("L").resize((tw, th), resample=2), dtype=np.float32)
    paper = float(np.percentile(g, 85))
    ink = (g < paper - 22.0).astype(np.float32)
    body = ink[int(th * 0.18):int(th * 0.94), :]
    bh = body.shape[0]
    if bh < 16:
        return 0.0, []
    ys = np.arange(bh, dtype=np.float32) - bh / 2.0
    best = (0.0, 0.0, [])
    for tilt in (0.0, -0.5, 0.5, -1.0, 1.0, -1.5, 1.5):
        if tilt == 0.0:
            shifted = body
        else:
            shifts = np.round(ys * np.tan(np.radians(tilt))).astype(int)
            shifted = np.zeros_like(body)
            for r, s in enumerate(shifts):
                if s == 0:
                    shifted[r] = body[r]
                elif s > 0:
                    shifted[r, s:] = body[r, :-s]
                else:
                    shifted[r, :s] = body[r, -s:]
        col_ink = shifted.mean(axis=0)
        lo, hi = int(tw * 0.12), int(tw * 0.88)
        gaps, start = [], None
        for x in range(lo, hi):
            if col_ink[x] < 0.015:
                if start is None:
                    start = x
            elif start is not None:
                if x - start >= 3:
                    gaps.append((start, x))
                start = None
        if start is not None and hi - start >= 3:
            gaps.append((start, hi))
        valid, prev = [], 0.0
        for a, b in gaps:
            mid = (a + b) / 2.0
            if mid - prev >= tw * 0.14 and tw - mid >= tw * 0.14:
                if shifted[:, max(0, a - 25):a].mean() > 0.04 and shifted[:, b:min(tw, b + 25)].mean() > 0.04:
                    valid.append((a, b))
                    prev = mid
        score = sum(b - a for a, b in valid)
        if score > best[0]:
            best = (score, tilt, [((a + b) / 2.0) * (page_w / tw) for a, b in valid])
    return best[1], best[2]


def ruled_table_clusters(image, fig_boxes=(), pw=612.0, ph=792.0):
    """Count distinct ruled-table clusters on a scanned page, rejecting solid figures, comic panels and uniform lined notebook paper.
    Returns (cluster_count, first_table_in_top_half)."""
    import numpy as np
    if fig_boxes and sum((b[2] - b[0]) * (b[3] - b[1]) for b in fig_boxes) > 0.40 * max(1.0, pw * ph):
        return 0, False
    noisy = noise_ratio(image) >= 0.005
    w = 600
    h = max(64, int(round(image.height * w / max(1, image.width))))
    g = np.asarray(image.convert("L").resize((w, h), resample=2), dtype=np.float32)
    paper = float(np.percentile(g, 85))
    ink = g < (paper - 22.0)
    for fx0, fy0, fx1, fy1 in fig_boxes:
        ink[max(0, int(fy0 * h / max(1.0, ph))):min(h, int(fy1 * h / max(1.0, ph))),
            max(0, int(fx0 * w / max(1.0, pw))):min(w, int(fx1 * w / max(1.0, pw)))] = False
    passes = 2 if noisy else 1
    h_dil = ink.copy()
    for _ in range(passes):
        h_dil[:, 1:] |= h_dil[:, :-1]
        h_dil[:, :-1] |= h_dil[:, 1:]
    row_cov = h_dil.mean(axis=1)
    h_rules = []
    for r in range(int(h * 0.05), int(h * 0.95)):
        if row_cov[r] >= (0.40 if noisy else 0.42) and _max_run(h_dil[r]) >= w * (0.35 if noisy else 0.38):
            if min(row_cov[max(0, r - 4)], row_cov[min(h - 1, r + 4)]) < (0.35 if noisy else 0.30):
                if not h_rules or r > h_rules[-1] + 5:
                    h_rules.append(r)
    v_dil = ink.copy()
    for _ in range(passes):
        v_dil[1:, :] |= v_dil[:-1, :]
        v_dil[:-1, :] |= v_dil[1:, :]
    col_cov = v_dil.mean(axis=0)
    v_rules = []
    for c in range(int(w * 0.05), int(w * 0.95)):
        if col_cov[c] >= 0.14 and _max_run(v_dil[:, c]) >= h * 0.12:
            if min(col_cov[max(0, c - 4)], col_cov[min(w - 1, c + 4)]) < (0.30 if noisy else 0.25):
                if not v_rules or c > v_rules[-1] + 5:
                    v_rules.append(c)
    if len(h_rules) >= 8 and len(v_rules) < 2:
        gaps = np.diff(h_rules)
        span = (h_rules[-1] - h_rules[0]) / max(1, h)
        if float(np.std(gaps)) < 3.0 and span > 0.65:
            return 0, False
    found = (len(h_rules) >= 3) or (len(h_rules) >= 2 and len(v_rules) >= 2)
    if not found:
        # Skew-tolerant check for clean booktabs / short continuation tables with 1+ crisp dark horizontal rule (>= 68% width).
        if noisy:
            return 0, False
        large_figs = [b for b in fig_boxes if (b[2] - b[0]) * (b[3] - b[1]) >= 0.20 * max(1.0, pw * ph)]
        if sum((b[2] - b[0]) * (b[3] - b[1]) for b in large_figs) > 0.45 * max(1.0, pw * ph):
            return 0, False
        rgb = np.asarray(image.resize((w, h), resample=2), dtype=np.float32)
        g_rgb = rgb.mean(axis=2)
        chroma = rgb.max(axis=2) - rgb.min(axis=2)
        paper_rgb = float(np.percentile(g_rgb, 85))
        # Reject uniform lined notebook paper before checking single dark rules.
        faint_cov = (g_rgb < (paper_rgb - 14.0)).mean(axis=1)
        f_rules = []
        for r in range(int(h * 0.05), int(h * 0.95)):
            if faint_cov[r] >= 0.45 and (not f_rules or r > f_rules[-1] + 5):
                f_rules.append(r)
        if len(f_rules) >= 8 and float(np.std(np.diff(f_rules))) < 4.0 and (f_rules[-1] - f_rules[0]) / max(1, h) > 0.60:
            return 0, False
        dark = (g_rgb < (paper_rgb - 45.0)) & (chroma < 55.0)
        for fx0, fy0, fx1, fy1 in large_figs:
            dark[max(0, int(fy0 * h / max(1.0, ph))):min(h, int(fy1 * h / max(1.0, ph))),
                 max(0, int(fx0 * w / max(1.0, pw))):min(w, int(fx1 * w / max(1.0, pw)))] = False
        xs = np.arange(w, dtype=np.float32) - (w / 2.0)
        row_idx = np.arange(h, dtype=np.int32)[:, None]
        col_idx = np.arange(w)[None, :]
        for deg in (0.0, -0.4, 0.4, -0.8, 0.8, -1.2, 1.2, -1.6, 1.6, -2.0, 2.0):
            if deg:
                shifts = np.round(xs * math.tan(math.radians(deg))).astype(np.int32)
                ys = row_idx + shifts[None, :]
                valid = (ys >= 0) & (ys < h)
                aligned = dark[np.clip(ys, 0, h - 1), col_idx] & valid
            else:
                aligned = dark
            hd = aligned.copy()
            hd[:, 1:] |= aligned[:, :-1]
            hd[:, :-1] |= aligned[:, 1:]
            hd[1:, :] |= aligned[:-1, :]
            hd[:-1, :] |= aligned[1:, :]
            rc = hd.mean(axis=1)
            for r in range(int(h * 0.04), int(h * 0.82)):
                if rc[r] >= 0.65 and _max_run(hd[r]) >= w * 0.68:
                    above = _max_run(hd[max(0, r - 6)])
                    below = _max_run(hd[min(h - 1, r + 6)])
                    if min(above, below) < w * 0.25:
                        return 1, (r / max(1, h)) < 0.45
        return 0, False
    # Split h_rules into distinct vertical table clusters separated by a wide gap (> max(55 px, 3.2 * median row gap)).
    gaps = [b - a for a, b in zip(h_rules, h_rules[1:])]
    med_gap = statistics.median(gaps) if gaps else 20.0
    split_gap = max(55.0, 3.2 * med_gap)
    clusters = [[h_rules[0]]]
    for r in h_rules[1:]:
        if r - clusters[-1][-1] > split_gap:
            clusters.append([r])
        else:
            clusters[-1].append(r)
    real = [c for c in clusters if len(c) >= 2]
    count = max(1, len(real))
    top_half = (statistics.median(h_rules) / max(1, h)) < 0.45
    return count, top_half


def has_ruled_table(image, fig_boxes=(), pw=612.0, ph=792.0):
    """Detect real horizontal/vertical table rules on a scanned page, rejecting solid figures, comic panels and uniform lined notebook paper.
    Returns (has_table, table_in_top_half)."""
    count, top_half = ruled_table_clusters(image, fig_boxes, pw, ph)
    return count > 0, top_half


def _text_like_line_boxes(image, pw, ph):
    """Find thin, low-chroma text-line strips via pure geometry to mask prose before ink_figures()."""
    import numpy as np
    from PIL import ImageFilter
    im = image
    noisy = noise_ratio(im) >= 0.005
    if noisy:
        im = im.convert("L").filter(ImageFilter.MedianFilter(3)).convert("RGB")
    tw = 800
    th = max(100, int(round(im.height * tw / max(1, im.width))))
    sx, sy = tw / max(1.0, pw), th / max(1.0, ph)
    rgb = np.asarray(im.resize((tw, th), resample=2), dtype=np.float32)
    g = rgb.mean(axis=2)
    chroma = rgb.max(axis=2) - rgb.min(axis=2)
    paper = float(np.percentile(g, 85))
    ink = (g < (paper - (40.0 if noisy else 24.0))) & (chroma < 28.0)
    nb = np.zeros_like(ink, dtype=np.int8)
    nb[1:, :] += ink[:-1, :]
    nb[:-1, :] += ink[1:, :]
    nb[:, 1:] += ink[:, :-1]
    nb[:, :-1] += ink[:, 1:]
    ink = ink & (nb >= (2 if noisy else 1))
    col_ink = ink[int(th * 0.18):int(th * 0.94), :].mean(axis=0)
    gaps, start = [], None
    for x in range(int(tw * 0.12), int(tw * 0.88)):
        if col_ink[x] < 0.015:
            if start is None:
                start = x
        elif start is not None:
            if x - start >= 6:
                gaps.append((start + x) // 2)
            start = None
    edges = [0, *gaps, tw]
    boxes = []
    for cx0, cx1 in zip(edges, edges[1:]):
        cw = cx1 - cx0
        if cw < 40:
            continue
        col = ink[:, cx0:cx1]
        row_cnt = col.sum(axis=1)
        floor = float(np.percentile(row_cnt, 25))
        active = row_cnt >= max(floor + max(3.0, cw * 0.008), cw * 0.008)
        y = 0
        while y < th:
            if active[y]:
                y0 = y
                while y < th and active[y]:
                    y += 1
                y1 = y
                bh_pt = (y1 - y0) / sy
                if 4.0 <= bh_pt <= 24.0:
                    strip = col[y0:y1, :]
                    xs = np.where(strip.sum(axis=0) >= 1)[0]
                    if len(xs) >= 4:
                        x0, x1 = int(xs[0]), int(xs[-1]) + 1
                        if strip[:, x0:x1].mean() < 0.55:
                            boxes.append(((cx0 + x0) / sx, y0 / sy, (cx0 + x1) / sx, y1 / sy))
            else:
                y += 1
    return boxes


def _is_sparse_chart(image, box, pw, ph):
    """True when a candidate region on a clean scan is a sparse monochrome plot/chart with a tall vertical axis."""
    import numpy as np
    x0, y0, x1, y1 = box
    w_pt, h_pt = x1 - x0, y1 - y0
    if w_pt < 160.0 or h_pt < 100.0:
        return False
    im_w, im_h = image.size
    crop = image.crop((
        max(0, int(x0 * im_w / max(1.0, pw))), max(0, int(y0 * im_h / max(1.0, ph))),
        min(im_w, int(x1 * im_w / max(1.0, pw))), min(im_h, int(y1 * im_h / max(1.0, ph))),
    ))
    if crop.width < 8 or crop.height < 8 or noise_ratio(crop) >= 0.005:
        return False
    cw = min(400, max(40, crop.width))
    ch = max(40, int(round(crop.height * cw / max(1, crop.width))))
    g = np.asarray(crop.convert("L").resize((cw, ch), resample=2), dtype=np.float32)
    paper = float(np.percentile(g, 92))
    ink = g < (paper - 30.0)
    if not (0.015 <= float(ink.mean()) <= 0.12):
        return False
    v_ink = ink.copy()
    v_ink[1:, :] |= ink[:-1, :]
    v_ink[:-1, :] |= ink[1:, :]
    axis_v = max(25, int(round(0.35 * ch)))
    return any(_max_run(v_ink[:, c]) >= axis_v for c in range(cw))


def _looks_like_figure(image, box, pw, ph):
    """True when a candidate region on a scan is a photo, engraving, stamp, map or diagram rather than plain text."""
    import numpy as np
    from PIL import ImageFilter
    x0, y0, x1, y1 = box
    w_pt, h_pt = x1 - x0, y1 - y0
    if min(w_pt, h_pt) < 48.0:
        return False
    im_w, im_h = image.size
    crop = image.crop((
        max(0, int(x0 * im_w / max(1.0, pw))), max(0, int(y0 * im_h / max(1.0, ph))),
        min(im_w, int(x1 * im_w / max(1.0, pw))), min(im_h, int(y1 * im_h / max(1.0, ph))),
    ))
    if crop.width < 8 or crop.height < 8:
        return False
    cw = min(400, max(40, crop.width))
    ch = max(40, int(round(crop.height * cw / max(1, crop.width))))
    rgb = np.asarray(crop.resize((cw, ch), resample=2), dtype=np.float32)
    if float(((rgb.max(axis=2) - rgb.min(axis=2)) > 28.0).mean()) >= 0.02:
        return True
    noisy = noise_ratio(crop) >= 0.005
    gray_im = crop.convert("L").filter(ImageFilter.MedianFilter(3)) if noisy else crop.convert("L")
    g = np.asarray(gray_im.resize((cw, ch), resample=2), dtype=np.float32)
    paper = float(np.percentile(g, 92))
    ink = g < (paper - 30.0)
    if float(ink.mean()) >= 0.50:
        return True
    px_per_pt = ch / max(1.0, h_pt)
    min_vstroke = max(12, int(round(26.0 * px_per_pt)))
    v_ink = ink.copy()
    v_ink[1:, :] |= ink[:-1, :]
    v_ink[:-1, :] |= ink[1:, :]
    tall_cols = sum(1 for c in range(cw) if v_ink[:, c].sum() >= min_vstroke and _max_run(v_ink[:, c]) >= min_vstroke)
    if tall_cols >= 30:
        return True
    return _is_sparse_chart(image, box, pw, ph)


def scan_figures(image, scale, frame):
    """Locate photos, maps, stamps and drawings on a scanned page without OCR."""
    tboxes = _text_like_line_boxes(image, frame.w, frame.h)
    out = []
    for b in ink_figures(image, scale, tboxes, frame):
        if not _looks_like_figure(image, b, frame.w, frame.h):
            continue
        # Pad sparse monochrome plots to include axis titles and tick labels just outside the plot axes.
        if _is_sparse_chart(image, b, frame.w, frame.h):
            b = (max(0.0, b[0] - 48.0), max(0.0, b[1] - 18.0), min(frame.w, b[2] + 24.0), min(frame.h, b[3] + 54.0))
        out.append(b)
    return out


def _suppress_rules(ink_bool):
    """Zero out thin horizontal/vertical table and notebook rule lines before finding text line bands."""
    h, w = ink_bool.shape
    out = ink_bool.copy()
    row_cov = out.mean(axis=1)
    for y in range(h):
        if row_cov[y] > 0.35:
            above = row_cov[max(0, y - 3)] if y >= 3 else 0.0
            below = row_cov[min(h - 1, y + 3)] if y + 3 < h else 0.0
            if above < 0.30 and below < 0.30:
                out[max(0, y - 1):min(h, y + 2), :] = False
    col_cov = out.mean(axis=0)
    for x in range(w):
        if col_cov[x] > 0.25:
            left = col_cov[max(0, x - 3)] if x >= 3 else 0.0
            right = col_cov[min(w - 1, x + 3)] if x + 3 < w else 0.0
            if left < 0.20 and right < 0.20:
                out[:, max(0, x - 1):min(w, x + 2)] = False
    return out


def scan_line_boxes(image, pw, ph, gaps=(), tilt=0.0, fig_boxes=()):
    """Find physical printed/handwritten text line boxes [(x0, y0, x1, y1), ...] in PDF points via pure image geometry."""
    import numpy as np
    from PIL import ImageFilter
    im = image
    noisy = noise_ratio(im) >= 0.005
    if noisy:
        im = im.convert("L").filter(ImageFilter.MedianFilter(3)).convert("RGB")
    if tilt:
        im = im.rotate(tilt, resample=3, fillcolor=im.resize((1, 1)).getpixel((0, 0)))
    tw = 800
    th = max(100, int(round(im.height * tw / max(1, im.width))))
    sx, sy = tw / max(1.0, pw), th / max(1.0, ph)
    g = np.asarray(im.convert("L").resize((tw, th), resample=2), dtype=np.float32)
    paper = float(np.percentile(g, 85))
    ink = g < (paper - (40.0 if noisy else 26.0))
    nb = np.zeros_like(ink, dtype=np.int8)
    nb[1:, :] += ink[:-1, :]
    nb[:-1, :] += ink[1:, :]
    nb[:, 1:] += ink[:, :-1]
    nb[:, :-1] += ink[:, 1:]
    ink = ink & (nb >= (2 if noisy else 1))
    for fx0, fy0, fx1, fy1 in fig_boxes:
        if (fx1 - fx0) * (fy1 - fy0) < 0.75 * pw * ph:
            ink[max(0, int(fy0 * sy)):min(th, int(fy1 * sy)), max(0, int(fx0 * sx)):min(tw, int(fx1 * sx))] = False
    ink = _suppress_rules(ink)

    edges = [0, *(int(round(gx * sx)) for gx in gaps), tw]
    min_band_px = max(4, int(round(4.5 * sy)))
    boxes = []
    for cx0, cx1 in zip(edges, edges[1:]):
        cw = cx1 - cx0
        if cw < 30:
            continue
        col = ink[:, cx0:cx1]
        row_cnt = col.sum(axis=1)
        kern = np.array([0.25, 0.5, 0.25], dtype=np.float32)
        row_s = np.convolve(row_cnt.astype(np.float32), kern, mode="same")
        floor = float(np.percentile(row_s, 25))
        active = row_s >= max(floor + max(2.5, cw * 0.008), cw * 0.008)
        bands, y = [], 0
        while y < th:
            if active[y]:
                y0 = y
                while y < th and active[y]:
                    y += 1
                if y - y0 >= min_band_px:
                    bands.append((y0, y))
            else:
                y += 1
        if not bands:
            continue
        hs = sorted(y1 - y0 for y0, y1 in bands)
        med_h = min(16, hs[len(hs) // 2])
        split_bands = []
        for y0, y1 in bands:
            bh = y1 - y0
            if bh > max(16, int(med_h * 1.9)):
                n_sub = max(2, int(round(bh / max(9, med_h * 1.2))))
                step, prev = bh / n_sub, y0
                for k in range(1, n_sub):
                    lo = int(y0 + (k - 0.35) * step)
                    hi = int(y0 + (k + 0.35) * step)
                    cut = lo + int(np.argmin(row_s[lo:max(lo + 1, hi)]))
                    if cut - prev >= min_band_px:
                        split_bands.append((prev, cut))
                    prev = cut
                if y1 - prev >= min_band_px:
                    split_bands.append((prev, y1))
            else:
                split_bands.append((y0, y1))
        for y0, y1 in split_bands:
            strip = col[y0:y1, :]
            xs = np.where(strip.sum(axis=0) >= 1)[0]
            if len(xs) < 4:
                continue
            x0, x1 = int(xs[0]), int(xs[-1]) + 1
            if (x1 - x0) / sx < 12.0 or (y1 - y0) / sy < 5.0:
                continue
            boxes.append((
                round((cx0 + x0) / sx, 1),
                round(max(0.0, (y0 - 1) / sy), 1),
                round((cx0 + x1) / sx, 1),
                round(min(ph, (y1 + 1) / sy), 1),
            ))
    return boxes


def align_text_to_boxes(text, line_boxes):
    """Map stored Markdown text onto physical geometry line_boxes -> [([x0, y0, x1, y1], line_text), ...].
    Weights each detected line box by its physical character capacity (width / (0.48 * height)) so short labels,
    multi-line wrapped cells and full-width paragraphs align accurately to their printed lines."""
    if not line_boxes or not text.strip():
        return []
    units = []
    for raw in text.splitlines():
        s = raw.strip()
        if not s or re.fullmatch(r"[|\s:-]+", s):
            continue
        is_head = s.startswith("#")
        clean = " ".join(re.sub(r"^#+\s*", "", s).replace("|", " ").split())
        if clean:
            units.append((clean, is_head))
    if not units:
        return []

    caps = [max(8.0, (b[2] - b[0]) / max(4.5, 0.48 * (b[3] - b[1]))) for b in line_boxes]
    med_cap = sorted(caps)[len(caps) // 2]
    cum_cap = [0.0]
    for c in caps:
        cum_cap.append(cum_cap[-1] + c)
    tot_cap = cum_cap[-1]
    # Every separate Markdown line occupies at least one typical physical line's capacity (prevents metadata rows from collapsing).
    demands = [max(med_cap, float(len(u))) for u, _ in units]
    tot_dem = sum(demands)
    n_boxes = len(line_boxes)

    def box_at(frac):
        target = frac * tot_cap
        lo, hi = 0, n_boxes - 1
        while lo < hi:
            mid = (lo + hi) // 2
            if cum_cap[mid + 1] < target:
                lo = mid + 1
            else:
                hi = mid
        return lo

    runs, pos = [], 0.0
    for (u, is_head), dem in zip(units, demands):
        f0, f1 = pos / tot_dem, (pos + dem) / tot_dem
        pos += dem
        i0 = box_at(f0)
        i1 = max(i0, box_at(max(f0, f1 - 1e-6)))
        span = i1 - i0 + 1
        words = u.split()
        if span == 1 or len(words) <= 1 or is_head:
            b0, b1 = line_boxes[i0], line_boxes[i1]
            box = [min(b0[0], b1[0]), b0[1], max(b0[2], b1[2]), b1[3]] if span <= 2 else list(b0)
            runs.append((box, u))
        else:
            sub_caps = caps[i0:i1 + 1]
            sub_tot = sum(sub_caps)
            w_chars = [len(wd) + 1 for wd in words]
            tot_wc = sum(w_chars)
            w_idx, c_acc, c_frac = 0, 0, 0.0
            for k in range(span):
                c_frac += sub_caps[k] / sub_tot
                target = c_frac * tot_wc
                chunk = []
                while w_idx < len(words) and (k == span - 1 or c_acc < target or not chunk):
                    chunk.append(words[w_idx])
                    c_acc += w_chars[w_idx]
                    w_idx += 1
                if chunk:
                    b = line_boxes[i0 + k]
                    runs.append(([b[0], b[1], b[2], b[3]], " ".join(chunk)))
    return runs


_SCAN_HEAD_SKIP = re.compile(r"^(?:[•◦▪●○■□–—*-]\s|\d{1,2}\s+[a-z]|[£$€]\d|\d+[.)]\s+\S.{50,}|page\s+\d+|dear(?:est)?\s+|sir,?$|(?:yes|no|none|n/a|ok|total)$)", re.I)
_SCAN_HEAD_LABEL = re.compile(
    r"^(?:(?:(?:chapter|section|part|appendix|schedule|exhibit|article|bulletin|invoice|letter|notice|poster|table|amendment|memorandum|minutes|report|notes?|summary|overview|wanted|sessions?|(?:regular|special|annual)\s+meeting|meeting)\b)(?i:)|"
    r"[A-Z][A-Z0-9 &'’:/-]{4,}$|.+?\(\s*d\d+\s*\)$)",
)
_SCAN_HEAD_KW = re.compile(
    r"^(?:chapter|section|part|appendix|schedule|exhibit|article|bulletin|invoice|letter|notice|poster|table|amendment|memorandum|minutes|report|notes?|summary|overview|wanted|sessions?|(?:regular|special|annual)\s+meeting|meeting)\b",
    re.I,
)


def restore_scan_headings(text, line_boxes):
    """Restore Markdown heading prefixes (# / ##) on plain-text GPU OCR output using physical line-box heights and vertical spacing.
    Leaves text that already carries Markdown headings untouched."""
    if not text or not text.strip():
        return text
    raw_lines = text.splitlines()
    if any(re.match(r"^#{1,3}\s+\S", l.strip()) for l in raw_lines):
        return text
    if not line_boxes:
        return text

    # Build capacity mapping from non-empty lines to physical line_boxes (same weighting as align_text_to_boxes).
    caps = [max(8.0, (b[2] - b[0]) / max(4.5, 0.48 * (b[3] - b[1]))) for b in line_boxes]
    med_cap = sorted(caps)[len(caps) // 2]
    cum_cap = [0.0]
    for c in caps:
        cum_cap.append(cum_cap[-1] + c)
    tot_cap = cum_cap[-1]
    n_boxes = len(line_boxes)

    # Estimate typical body line height from the wider prose boxes (or all boxes if few).
    max_w = max(b[2] - b[0] for b in line_boxes)
    wide_hs = sorted(b[3] - b[1] for b in line_boxes if (b[2] - b[0]) >= 0.50 * max_w)
    all_hs = sorted(b[3] - b[1] for b in line_boxes)
    body_h = (wide_hs[len(wide_hs) // 2] if len(wide_hs) >= 3 else all_hs[len(all_hs) // 2])
    gaps = [max(0.0, line_boxes[k][1] - line_boxes[k - 1][3]) for k in range(1, n_boxes) if line_boxes[k][1] >= line_boxes[k - 1][1]]
    med_gap = statistics.median(gaps) if gaps else 6.0

    units = [(idx, l.strip()) for idx, l in enumerate(raw_lines) if l.strip() and not re.fullmatch(r"[|\s:-]+", l.strip())]
    if not units:
        return text
    demands = [max(med_cap, float(len(s.replace("|", " ")))) for _, s in units]
    tot_dem = sum(demands)

    def box_at(frac):
        target = frac * tot_cap
        lo, hi = 0, n_boxes - 1
        while lo < hi:
            mid = (lo + hi) // 2
            if cum_cap[mid + 1] < target:
                lo = mid + 1
            else:
                hi = mid
        return lo

    out = list(raw_lines)
    pos, promoted_top, skip_idx = 0.0, False, set()
    for u_i, ((idx, s), dem) in enumerate(zip(units, demands)):
        f0, f1 = pos / tot_dem, (pos + dem) / tot_dem
        pos += dem
        if idx in skip_idx:
            continue
        if s.startswith("|") or len(s) < 4 or len(s) > 95 or _SCAN_HEAD_SKIP.match(s):
            continue
        # Reject full sentences, salutations ending in comma, key-value lines with dates/amounts, and pure numbers.
        if s.endswith(",") or (re.search(r"[.;!?]$", s) and not re.match(r"^(?:Table|Fig|Section|Part|Schedule|Article|Bulletin|Letter)\b", s, re.I)):
            continue
        if re.fullmatch(r"[\d\W]+", s) or (":" in s and re.search(r"[£$€]\s*\d|\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}/\d{2,4}\b", s) and u_i > 0):
            continue
        # Handle a 2-line wrapped title at the very top of a page (e.g. "Recipe Cards...\n(scanned)\n\n").
        prev_blank = idx == 0 or not raw_lines[idx - 1].strip()
        next_blank = idx + 1 >= len(raw_lines) or not raw_lines[idx + 1].strip() or raw_lines[idx + 1].strip().startswith("|")
        if u_i == 0 and prev_blank and not next_blank and idx + 1 < len(raw_lines):
            nxt = raw_lines[idx + 1].strip()
            after_blank = idx + 2 >= len(raw_lines) or not raw_lines[idx + 2].strip()
            if after_blank and nxt and len(nxt) <= 45 and not re.search(r"[.;!?,]$", nxt) and " · " not in nxt and not nxt.startswith("|"):
                tall_top = max(line_boxes[k][3] - line_boxes[k][1] for k in range(0, min(n_boxes, 4)))
                if tall_top >= 1.16 * body_h and len(s) + 1 + len(nxt) <= 110 and any(c.isupper() for c in s):
                    out[idx] = f"# {s} {nxt}"
                    out[idx + 1] = ""
                    skip_idx.add(idx + 1)
                    promoted_top = True
                    continue
        if not (prev_blank and next_blank):
            continue
        i0 = box_at(f0)
        i1 = max(i0, box_at(max(f0, f1 - 1e-6)))
        # Include neighboring box +/-1 for top line when a wrapped title sits across two boxes.
        lo_b = max(0, i0 - (1 if u_i == 0 else 0))
        hi_b = min(n_boxes - 1, i1 + (1 if u_i == 0 else 0))
        tall = max(line_boxes[k][3] - line_boxes[k][1] for k in range(lo_b, hi_b + 1))
        gap_above = (line_boxes[i0][1] - line_boxes[i0 - 1][3]) if i0 > 0 else med_gap * 2.0
        # Require at least one uppercase letter (not a lowercase continuation fragment) and not a pure author·date byline.
        if not any(c.isupper() for c in s) or " · " in s:
            continue
        words = s.split()
        title_like = sum(w[0].isupper() or w.lower() in ("of", "the", "and", "for", "to", "in", "on", "at", "by", "a", "an", "with", "from", "as", "&", "-", "–", "—") for w in words if w) >= 0.7 * len(words)
        is_h1 = (tall >= 1.32 * body_h and len(s) <= 95) or (u_i == 0 and tall >= 1.16 * body_h and len(s) <= 95)
        is_label = bool(_SCAN_HEAD_KW.match(s) or _SCAN_HEAD_LABEL.match(s))
        is_h2 = (tall >= 1.16 * body_h and len(s) <= 85) or (
            len(s) <= 75 and (is_label or (gap_above >= 1.5 * med_gap and title_like and len(words) <= 7 and len(re.findall(r"\d+", s)) <= 1))
        )
        if is_h1 and not promoted_top:
            out[idx] = f"# {s}"
            promoted_top = True
        elif is_h1 or is_h2:
            out[idx] = f"## {s}"
    return "\n".join(out)


# --- lines and columns ---------------------------------------------------------------------------------------------

def lines(segs):
    """Segments that share a baseline, top to bottom, each line left to right."""
    out = []
    for s in sorted(segs, key=lambda s: (s.base, s.x0)):
        for line in reversed(out[-4:]):
            a = line[0]
            if not s.fig and not a.fig and abs(a.base - s.base) <= 0.3 * max(a.size, s.size):
                line.append(s)
                break
        else:
            out.append([s])
    for line in out:
        line.sort(key=lambda s: s.x0)
    return out


def joined(line):
    out = line[0].text
    for a, b in zip(line, line[1:]):
        out += (" " if b.x0 - a.x1 > 0.12 * b.size else "") + b.text
    return out


def add(spans, x0, x1, gap):
    """Add an x range to sorted disjoint ranges; ranges closer than gap become one."""
    keep = []
    for a, b in spans:
        if b + gap <= x0 or a >= x1 + gap:
            keep.append((a, b))
        else:
            x0, x1 = min(a, x0), max(b, x1)
    return sorted(keep + [(x0, x1)])


def prose(segs, x0, x1):
    ls = [l for l in lines(segs) if not l[0].fig]
    if len(ls) < 3:
        return False
    return (statistics.median(sum(len(s.text) for s in l) for l in ls) >= 18
            and statistics.median(l[-1].x1 - x0 for l in ls) >= 0.7 * (x1 - x0))


def row_gaps(segs, mid):
    """Do wider gaps run right across both sides, each followed by a line that starts on both? Only table rows do that."""
    ls = lines(segs)
    steps = [b[0].base - a[0].base for a, b in zip(ls, ls[1:])]
    if len(steps) < 4:
        return False
    usual = statistics.median(steps)
    after = [l for s, l in zip(steps, ls[1:]) if s > 1.25 * usual]
    both = sum(any(t.x1 <= mid for t in l) and any(t.x0 >= mid for t in l) for l in after)
    return both >= 3 and both >= 0.9 * len(after)


def centred(segs, cols):
    """The rows of a table whose cells are centred on one height, as [(top, bottom)], or None.

    Between the rows white strips run across all columns, and in a row the cells have their middle at one height though they
    have different numbers of lines. Columns of text never do that for long."""
    bars = []  # what is written, with the lines that touch each other joined
    for s in sorted((s for s in segs if not s.fig), key=lambda s: s.base):
        a, b = s.base - 0.75 * s.size, s.base + 0.25 * s.size
        if bars and a < bars[-1][1]:
            bars[-1][1] = max(b, bars[-1][1])
            bars[-1][2].append(s)
        else:
            bars.append([a, b, [s]])
    if len(bars) < 3:
        return None
    best, gaps = None, sorted(b[0] - a[1] for a, b in zip(bars, bars[1:]))
    for least in [g for k, g in enumerate(gaps) if k == 0 or g > 1.1 * gaps[k - 1] + 0.3]:
        rows = []
        for a, b, inside in bars:
            if rows and a - rows[-1][1] < least - 0.1:
                rows[-1] = rows[-1][0], b, rows[-1][2] + inside
            else:
                rows.append((a, b, list(inside)))
        good = bad = level = 0
        for _, _, inside in rows:
            cells = [[s.base for s in inside if c - 1 <= s.x0 < d] for c, d in cols]
            cells = [(max(c) - min(c), (min(c) + max(c)) / 2) for c in cells if c]
            if len(cells) < 2:
                continue
            high = [h for h, _ in cells]
            even = max(m for _, m in cells) - min(m for _, m in cells) < 0.15 * inside[0].size
            level += even
            if max(high) - min(high) > 0.8 * inside[0].size:  # balanced columns of text are equally high, whatever stands in them
                good, bad = good + even, bad + (not even)
        clear = least > 1.5 * rows[0][2][0].size and not bad  # white strips far wider than the space between lines
        if good >= max(1 if clear else 2 + (len(cols) == 2), 0.08 * len(rows)) and len(rows) >= 3 and bad <= 0.1 * good and level >= 0.7 * len(rows) and (best is None or good > best[0]):
            best = good, [(a, b) for a, b, _ in rows]
    return best and best[1]


def in_all(line, spans):
    """Does this line have something in every one of these columns?"""
    return all(any(a - 1 <= s.x0 and s.x1 <= b + 1 for s in line) for a, b in spans)


def table_so_far(segs, spans, rules):
    ls = lines(segs)
    return ruled_header(segs, spans, rules) or (len(ls) > 2 and not any(s.fig for s in segs) and sum(len(l) > 1 for l in ls) >= 0.6 * len(ls)
                                                and sum(len(l) > 2 for l in ls) >= 2 and not all(prose(c, *b) for b in spans for c in [[s for s in segs if b[0] - 1 <= s.x0 < b[1]]]))


def goes_on(t, rest, spans):
    """Does the table resume after the line t, which reaches over several columns?"""
    if any(abs(s.base - t.base) < 0.3 * t.size for s in rest):
        return True
    fits = lambda l: len(l) > 1 and all(any(a - 1 <= s.x0 and s.x1 <= b + 1 for a, b in spans) for s in l)
    return sum(fits(l) for l in lines(rest)) > 0


def ruled_header(segs, spans, rules):
    """Does the first line have something in every column, with one drawn line under all of it? Then this is a table."""
    ls = lines(segs)
    if any(s.fig for s in segs) or not in_all(ls[0], spans):
        return False
    size, last = ls[0][0].size, ls[0][0].base
    for l in ls[1:5]:  # a header may have more lines, all bold and close together
        if l[0].base - last > 1.7 * size or not all(s.bold > len(s.text) / 2 for s in l):
            break
        last = l[0].base
    for x0, x1, y in rules:
        if x0 < spans[0][1] and x1 > spans[-1][0] and ls[0][0].base - 1 < y < max(ls[0][0].base + 3.2 * size, last + 1.8 * size):
            below = [l for l in ls if l[0].base > y]
            if len(below) > 1 and sum(any(s.x0 < spans[0][1] for s in l) for l in below) > 1:
                return True
            # a repeated header over the rest of a row, which may stand in any column
            return bool(below) and all(s.bold > len(s.text) / 2 for l in ls if l[0].base < y for s in l) and not any(s.bold > len(s.text) / 2 for s in below[0])
    return False


def column_gutter(segs, spans, rules, width):
    """The x of a gap between text columns, or None when the gaps belong to a table."""
    top, bottom = min(s.y0 for s in segs), max(s.y1 for s in segs)
    if len(spans) > 2 and ruled_header(segs, spans, rules) or centred(segs, spans):
        return None
    bold = lambda l: all(s.bold > len(s.text) / 2 for s in l)
    ls = lines(segs)
    heads = list(itertools.takewhile(bold, ls[:6]))
    if len(spans) > 3 and len(ls) > 2 and heads and in_all([s for l in heads for s in l], spans) and sum(map(bold, ls)) < 0.4 * len(ls) + len(heads) - 1:  # the names of the columns
        names, under, size = [s.text for s in max(heads, key=len)], heads[-1][0].base, ls[0][0].size
        parts = [r for r in rules if under - 1 < r[2] < under + 6 * size and not (r[0] < spans[0][1] and r[1] > spans[-1][0])]
        if len(set(names)) == len(names) and not parts:  # not two tables side by side
            return None
    best = None
    each = [prose([s for s in segs if a - 1 <= s.x0 and s.x1 <= b + 1], a, b) for a, b in spans]
    first = [s.text[0] for s in segs if not s.fig]  # lines of a paragraph mostly start in lower case, cells don't
    starts = sum(not c.islower() for c in first) / max(1, len(first))
    for (a0, a1), (b0, b1) in zip(spans, spans[1:]):
        mid = (a1 + b0) / 2
        left, right = [s for s in segs if s.x1 <= mid], [s for s in segs if s.x0 >= mid]
        crossing = len({round(y / 3) for x0, x1, y in rules if x0 < a1 - 8 and x1 > b0 + 8 and top + 2 < y < bottom - 2})
        if crossing >= 2:
            continue
        if any(s.fig for s in left) != any(s.fig for s in right):
            score = 3
        else:
            lx, rx = (min(s.x0 for s in left), max(s.x1 for s in left)), (min(s.x0 for s in right), max(s.x1 for s in right))
            pl, pr = prose(left, *lx), prose(right, *rx)
            lb, rb = sorted(l[0].base for l in lines(left)), sorted(l[0].base for l in lines(right))
            few, many = (lb, rb) if len(lb) <= len(rb) else (rb, lb)
            aligned = sum(any(abs(y - z) < 1.5 for z in many) for y in few) / len(few)
            if aligned >= 0.8 and row_gaps(segs, mid):
                continue
            if pl and pr and not (aligned >= 0.8 and (not all(each) or starts > 0.85)):
                score = 2
            elif crossing:
                continue
            elif aligned < 0.6:
                score = 1 + (pl or pr)
            else:
                continue
        if best is None or (score, b0 - a1) > best[:2]:
            best = score, b0 - a1, mid
    return best and best[2]


def headlike(line, top, spans, room):
    """Is this line above a table (whose first line is top) its header row, though it fills only some of the columns?"""
    gap = top.y0 - max(s.y1 for s in line)
    if not -0.6 * top.size < gap < room or abs(line[0].size - top.size) > 0.12 * top.size or any(s.x0 <= spans[0][1] for s in line):
        return False
    over = lambda s, a, b: min(s.x1, b) - max(s.x0, a) > 0.5 * min(s.x1 - s.x0, b - a)
    if gap >= 1.2 * top.size:  # further away it has to name every column but the first
        return all(any(over(s, a, b) for s in line) for a, b in spans[1:])
    return all(any(over(s, a, b) for a, b in spans[1:]) for s in line)


def table_top(run, group, spans, alone):
    """The lines above a table that belong to it: a header over some of its columns, the name of its first group of rows, or both.

    alone: nothing but these lines stands over the table on its page."""
    ls, inside = lines(run), lines(group)
    top, size = min(group, key=lambda s: s.y0), group[0].size
    if not ls or ls[-1][0].fig:
        return []
    room = min(3 * size, max([1.2 * size] + [1.1 * (b[0].y0 - a[0].y1) for a, b in zip(inside, inside[1:])]))  # as far apart as its rows are
    if headlike(ls[-1], top, spans, room):
        return ls[-1]
    if max(t.y1 for t in ls[-1]) > top.y0 and all(any(a - 2 <= t.x0 and t.x1 <= b + 2 for a, b in spans) for t in ls[-1]):
        return ls[-1]  # cells centred on one height: the one with more lines begins a little above the others
    s = ls[-1][0]
    group_name = (len(ls[-1]) == 1 and abs(s.size - size) < 0.02 * size and abs(s.x0 - spans[0][0]) < 4 and top.y0 - s.y1 < room
                  and not s.text.endswith(".") and not s.text[0].islower())
    if group_name and len(ls) > 1 and not ls[-2][0].fig and headlike(ls[-2], s, spans, room):
        return ls[-2] + ls[-1]
    data = any(VALUE.match(t.text) and not re.fullmatch(r"(?:19|20)\d\d|\(?[£$€]\s?0+\)?", t.text) for t in inside[0])  # over a header it would be the caption
    return ls[-1] if group_name and alone and len(ls) == 1 and (data or top.y0 - s.y1 < 1.2 * size) else []


def flow(segs, rules, width, out):
    """Append blocks for these segments to out, in reading order."""
    segs = sorted(segs, key=lambda s: (s.y0, s.x0))
    run, i, first = [], 0, len(out)
    while i < len(segs):
        s = segs[i]
        beside = [t for t in segs[i + 1:i + 40] if min(s.y1, t.y1) - max(s.y0, t.y0) > 0.4 * min(s.y1 - s.y0, t.y1 - t.y0)
                  and (t.x0 > s.x1 + 5 or t.x1 < s.x0 - 5)]
        if not beside:
            run.append(s)
            i += 1
            continue
        spans, good = [], i
        for j in range(i, len(segs)):
            t = segs[j]
            before, spans = spans, add(spans, t.x0, t.x1, max(5.0, 0.55 * t.size))
            if len(spans) < len(before) and len(before) > 2 and j == good and table_so_far(segs[i:j], before, rules) and not goes_on(t, segs[j + 1:j + 60], before):
                break  # the text after a table; it would bridge the table's columns
            if len(spans) > 1:
                good, kept = j + 1, spans
            elif good > i or spans[0][1] - spans[0][0] > 0.75 * width:
                break
        group = segs[i:good]
        if len(group) > 1 and (i == 0 or good == len(segs)) and len(lines(group)) <= 3:
            # Perhaps the last row of a table from the page before, or the header of one that starts overleaf;
            # document.join_tables decides.
            row = [joined([t for t in group if a <= t.x0 < b + 1]) for a, b in kept]
            if (len(group) < 4 or len(lines(group)) == 1 or (good == len(segs) and all(t.bold > len(t.text) / 2 for t in group))) and not any(t.fig for t in group):
                paragraphs(run, out)
                run = []
                out.append(Block("text", union(group), " ".join(row), s.size, all(t.bold > len(t.text) / 2 for t in group), rows=[row], cols=kept))
                i = good
                continue
        if len(group) < 4:
            run.append(s)
            i += 1
            continue
        mid = column_gutter(group, kept, rules, width)
        if mid is not None:
            paragraphs(run, out)
            run = []
            for side in ([t for t in group if (t.x0 + t.x1) / 2 <= mid], [t for t in group if (t.x0 + t.x1) / 2 > mid]):
                if side:
                    flow(side, rules, max(t.x1 for t in side) - min(t.x0 for t in side), out)
            i = good
            continue
        above = table_top(run, group, kept, len(out) == first)
        if above:
            group = above + group
            run = [t for t in run if not any(t is a for a in above)]
        made, rest = table(group, rules)
        if made is None and above and group[0] is above[0]:
            run += above
        if made is None:
            run.append(s)
            i += 1
            continue
        paragraphs(run, out)
        run = []
        out.append(made)
        segs[i:good] = rest  # lines after the table that only looked like its first column
    paragraphs(run, out)


# --- tables --------------------------------------------------------------------------------------------------------

def gutters(ls, x0, x1):
    """Columns as x ranges. With five lines or more, one line may cross a gap (a spanning cell)."""
    allow = 1 if len(ls) >= 5 else 0
    edges = collections.Counter()
    for l in ls:
        spans = []
        for s in l:
            spans = add(spans, s.x0, s.x1, 0.01)
        for a, b in spans:
            edges[a] += 1
            edges[b] -= 1
    cols, depth, start = [], 0, None
    for x in sorted(edges):
        before, depth = depth, depth + edges[x]
        if before <= allow < depth:
            if cols and x - cols[-1][1] < 4:
                start, _ = cols.pop()
            else:
                start = x
        elif depth <= allow < before:
            cols.append((start, x))
    if cols:  # cells that stick out where only the allowed line lies
        cols[0] = (min(x0, cols[0][0]), cols[0][1])
        cols[-1] = (cols[-1][0], max(x1, cols[-1][1]))
    return cols


AMOUNT = re.compile(r"\(?[-+−–]?[£$€¥]\s?\d[\d.,]*\)?$|\(?[-+−–]?\d[\d,]*\.\d\d\)?$")  # a sum of money in full, not a part of one that wraps
VALUE = re.compile(r"[£$€¥(+−–-]{0,2}\s?\d[\d.,\s]*%?\)?(?:\s?(?:DR|CR))?$")


def table_rows(ls, cols, ys):
    """Group the lines of a table into rows; a row has several lines when its cells wrap."""
    strips = centred([s for l in ls for s in l], cols)
    if strips:
        return [r for a, b in strips if (r := [l for l in ls if a <= l[0].base <= b])]
    size = statistics.median(s.size for l in ls for s in l)
    steps = [b[0].base - a[0].base for a, b in zip(ls, ls[1:])]
    band = [sum(y < l[0].base - 0.3 * l[0].size for y in ys) for l in ls]
    ruled = len(set(band)) >= max(3, 0.3 * len(ls))

    def columns(l):
        return {max(range(len(cols)), key=lambda k: min(s.x1, cols[k][1]) - max(s.x0, cols[k][0])): s for s in l}
    cells = [columns(l) for l in ls]

    def wrapped(here, above):
        """Does this line go on from the one above? Then no cell's first word would have fitted up there."""
        for c, s in here.items():
            if c not in above:
                return False
            word = (s.x1 - s.x0) * (len(s.text.split(" ")[0]) + 1) / max(1, len(s.text))
            if above[c].x1 + word < cols[c][1] - 0.2 * size:
                return False
        return True

    def numbers(k):
        return any(VALUE.match(cells[k][c].text) and VALUE.match(cells[k - 1][c].text) for c in cells[k].keys() & cells[k - 1].keys())

    def fits(k):
        """Would the first word of a cell have had room on the line above? Then it doesn't go on from there."""
        for c, s in cells[k].items():
            if c in cells[k - 1]:
                word = (s.x1 - s.x0) * (len(s.text.split(" ")[0]) + 1) / max(1, len(s.text))
                a = cells[k - 1][c]
                if a.x1 + word < cols[c][1] - 0.6 * size or abs(a.size - s.size) > 0.02 * size:
                    return True
                if min(abs(a.x0 - s.x0), abs(a.x1 - s.x1), abs(a.x0 + a.x1 - s.x0 - s.x1) / 2) > 1.5:  # lines of one cell share an edge or the middle
                    return True
        return False

    def fresh(k):
        """Every column has something, and none of it begins like the middle of a sentence: a row of its own."""
        return len(cells[k]) == len(cols) and not any(s.text[0].islower() for s in cells[k].values())

    def go_on(ks, top=False):
        """Few of these lines are clearly rows of their own: they go on from the lines above them."""
        return sum(numbers(k) or fits(k) or not top and fresh(k) for k in ks) <= 0.2 * len(ks)

    def from_the_top(edge):
        """Parted at the wide distances, does every row under the header start with all of its cells? Then its other lines only go on."""
        parts = [[0]]
        for k, step in enumerate(steps, 1):
            parts.append([k]) if step > edge else parts[-1].append(k)
        long = [p for p in parts[1:] if len(p) > 1]
        values = lambda p: collections.Counter(c for k in p for c, s in cells[k].items() if AMOUNT.match(s.text))
        return len(long) >= 2 and all(cells[k].keys() <= cells[p[0]].keys() for p in long for k in p) and all(max(values(p).values(), default=0) < 2 for p in long)
    # Two clear groups of line distances, and the close lines read on: then the wide ones part the rows, whatever the line spacing is.
    cut, order = None, sorted(steps)
    jumps = [(b / max(a, 1e-6), k + 1) for k, (a, b) in enumerate(zip(order, order[1:])) if a > 0.3 * size]
    edges = lambda j: (order[j[1] - 1] + order[j[1]]) / 2
    jumps = [j for j in jumps if j[1] >= max(1, 0.05 * len(order)) and (len(order) - j[1] >= max(1, 0.2 * len(order)) or from_the_top(edges(j)))]
    if not ruled and jumps and (best := max(jumps))[0] > 1.12:
        edge = edges(best)
        close = [k for k, s in enumerate(steps, 1) if s < edge]
        if go_on(close, from_the_top(edge)):
            cut = edge
    inner = [k for k in range(1, len(ls)) if band[k] == band[k - 1]]
    lined = ruled and go_on(inner)  # every row has its own lines or tint
    apart = [k for k in inner if steps[k - 1] >= 1.4 * size]
    wraps = len(apart) >= max(1, 0.2 * len(steps)) and go_on([k for k in inner if k not in apart])  # rows stand apart, so close lines belong together
    single = sum(numbers(k) or fits(k) for k in range(1, len(ls))) > 0.6 * (len(ls) - 1)  # most lines are clearly rows of their own
    rows = [[ls[0]]]
    for k in range(1, len(ls)):
        here, above = cells[k], cells[k - 1]
        if lined:
            new = band[k] != band[k - 1] or numbers(k)
        elif cut:
            new = steps[k - 1] > cut or numbers(k)
        elif band[k] != band[k - 1]:
            new = True
        elif any(VALUE.match(here[c].text) and VALUE.match(above[c].text) for c in here.keys() & above.keys()):
            new = True  # two numbers under each other are two values; a number never wraps
        elif steps[k - 1] >= 1.4 * size:
            new = not ruled or 0 in here
        elif wraps:
            new = False
        elif wrapped(here, above):  # nothing but the wording tells: a row that has only a name begins with a capital
            new = (single and 0 in here and len(here) > 1 and not any(s.text[0].islower() for s in here.values())) or set(here) == {0} and len(above) == len(cols) > 1 and here[0].text[0].isupper() and max(steps) < 1.15 * min(steps[1:] or steps)
        else:
            full = 0 in above and above[0].x1 > cols[0][1] - 1.5 * size
            new = 0 in here and (len(here) > 1 or not full)
        rows.append([ls[k]]) if new else rows[-1].append(ls[k])
    return rows


def split_at(ls, cols):
    """Cells that nearly touch were read as one run: part it where a word starts at the left edge of the next column."""
    out = []
    for l in ls:
        new = []
        for s in l:
            for (_, a1), (b0, _) in zip(cols, cols[1:]):
                cut = next((c for c in s.cuts if c[0] <= b0 + 0.2 * s.size and abs(c[1] - b0) < 0.25 * s.size), None)
                if cut and s.x0 < a1 - 0.5 * s.size and s.x1 > b0 + 0.5 * s.size:
                    end, start, at = cut
                    share = at / len(s.text)
                    new.append(Seg(s.x0, s.y0, end, s.y1, s.base, s.size, s.text[:at].rstrip(), round(s.bold * share)))
                    s = Seg(start, s.y0, s.x1, s.y1, s.base, s.size, s.text[at:], s.bold - round(s.bold * share), cuts=[(x, y, k - at) for x, y, k in s.cuts if k > at])
            new.append(s)
        out.append(new)
    return out


YEAR = re.compile(r"\b(?:19|20)\d\d(?:[-/–]\d\d(?:\d\d)?)?\b")


def names_columns(rows):
    """With nothing drawn and nothing bold: is the first row the header? It is if it only has names (also years over amounts, or
    "Ward 7 notes"), or if it names every column but that of the rows' names."""
    first, rest = rows[0], rows[1:]
    if len(rows) < 3 or max(map(len, first)) >= 60:
        return False
    if not first[0] and all(first[1:]) and sum(bool(r[0]) for r in rest) > 0.6 * len(rest):
        return True
    years = [k for k, c in enumerate(first) if YEAR.search(c)]
    bare = lambda c: re.sub(r"\b[A-Z][a-z]+ \d{1,2}\b(?![.,:/])|['\u2019\u00a3$\u20ac]000s?\b", "", YEAR.sub("", c))
    if not all(first) or any(re.search(r"\d", bare(c)) for c in first[len(years) == len(first) - 1:]) or VALUE.match(first[0]):
        return False
    below = [r[k] for k in years for r in rest if r[k]]
    return 0 not in years and (not years or bool(below) and sum(bool(VALUE.match(c)) and not YEAR.fullmatch(c) for c in below) > 0.6 * len(below))


def table(segs, rules):
    """Build a table block; also returns the segments that don't belong to it."""
    ls = lines(segs)
    x0, y0, x1, y1 = union(segs)
    steps = [b[0].base - a[0].base for a, b in zip(ls, ls[1:])]
    usual = statistics.median(steps) if steps else 0
    cell_size = statistics.median(s.size for s in segs)
    plan = gutters([l for l in ls if len(l) > 1], x0, x1)

    def ends(k):
        """Does line k stand outside the table: a heading, a note, or the caption of the next table?"""
        s = ls[k][0]
        if len(ls[k]) > 1 or len(s.text) < 3:
            return False
        strong, gap = s.bold > len(s.text) / 2, steps[k - 1]
        crosses = any(s.x0 < a[1] - 2 and s.x1 > b[0] + 2 for a, b in zip(plan, plan[1:]))
        other = abs(s.size - cell_size) > 0.02 * cell_size
        return (s.size > 1.1 * cell_size or (strong and gap > 1.35 * max(usual, s.size)) or (other and s.x0 < plan[0][1] and (crosses or gap > 1.15 * usual))
                or (crosses and gap > 1.25 * usual))
    end = next((k for k in range(2, len(ls)) if plan and ends(k)), len(ls))
    plan = gutters([l for l in ls[:end] if len(l) > 1], x0, x1)
    while end > 1 and len(ls[end - 1]) == 1:  # a heading, a note or a short paragraph after the table
        s, above = ls[end - 1][0], ls[:end - 1]
        crosses = any(s.x0 < a[1] - 2 and s.x1 > b[0] + 2 for a, b in zip(plan, plan[1:]))
        bold_cells = sum(t.bold > len(t.text) / 2 for l in above[1:] for t in l) > 0.3 * sum(map(len, above[1:]) or [1])
        own_style = (s.bold > len(s.text) / 2 and not bold_cells) or s.size > 1.08 * statistics.median(t.size for l in above for t in l)
        ruled = any(s.base < y < s.base + 2 * s.size and a <= s.x0 + 3 for a, _, y in rules)
        if own_style or (crosses and not ruled) or (steps[end - 2] > 1.7 * max(usual, s.size) and not ruled):
            end -= 1
        else:
            break
    rest = [s for l in ls[end:] for s in l]
    ls = ls[:end]
    cols = gutters(ls, x0, x1)
    if len(cols) < 2 or len(ls) < 2 or any(s.fig for l in ls for s in l):
        return None, []
    ls = split_at(ls, cols)
    kept = [s for l in ls for s in l]
    x0, y0, x1, y1 = union(kept)
    ys = sorted(y for a, b, y in rules if min(b, x1) - max(a, x0) > 0.3 * (x1 - x0) and y0 < y < y1)
    ys = [y for k, y in enumerate(ys) if k == 0 or y - ys[k - 1] > 2]
    head_rule = bool(ys) and len(ls) > 2 and sum(y < ls[1][0].base - 0.6 * ls[1][0].size for y in ys) >= 1 and len(ys) <= 2
    rows = table_rows(ls, cols, ys)
    strong = lambda r: all(s.bold > len(s.text) / 2 for l in r for s in l)
    where = lambda r: {max(range(len(cols)), key=lambda k: min(s.x1, cols[k][1]) - max(s.x0, cols[k][0])) for l in r for s in l}
    while len(rows) > 2 and strong(rows[0]) and strong(rows[1]) and not all(map(strong, rows)) and where(rows[1]) <= where(rows[0]):
        step, after = rows[1][0][0].base - rows[0][-1][0].base, rows[2][0][0].base - rows[1][-1][0].base
        if step > 1.5 * cell_size or step > 0.95 * after or any(min(a, b) < y < max(a, b) for y in ys for a, b in [(rows[0][-1][0].base, rows[1][0][0].base)]):
            break
        rows[:2] = [rows[0] + rows[1]]  # "2024" over "(£000)": one header of two lines
    cells = []
    for r in rows:
        row = [[] for _ in cols]
        for l in r:
            parts = [[] for _ in cols]
            for s in l:
                over = [min(s.x1, b) - max(s.x0, a) for a, b in cols]
                parts[over.index(max(over))].append(s)
            for c, p in zip(row, parts):
                if p:
                    c.append(joined(p))
        cells.append([unwrap(c) for c in row])
    bold = [sum(s.bold for l in r for s in l) > 0.6 * sum(len(s.text) for l in r for s in l) for r in rows]
    header = len(cells) > 1 and ((bold[0] and not all(bold)) or head_rule)
    guess = not header and names_columns(cells)
    return Block("table", (x0, y0, x1, y1), "", statistics.median(s.size for s in kept), False, cells, header or guess, cols, guess=guess), rest


def parted(s, at):
    """Divide a segment at an x where a drawn line crosses it, between two words."""
    cut = min((c for c in s.cuts if c[0] - 0.5 * s.size < at < c[1] + 0.5 * s.size), key=lambda c: abs((c[0] + c[1]) / 2 - at), default=None)
    if cut is None:
        return [s]
    end, start, k = cut
    share = round(s.bold * k / len(s.text))
    return [Seg(s.x0, s.y0, end, s.y1, s.base, s.size, s.text[:k].rstrip(), share, cuts=[c for c in s.cuts if c[2] < k]),
            Seg(start, s.y0, s.x1, s.y1, s.base, s.size, s.text[k:], s.bold - share, cuts=[(x, y, j - k) for x, y, j in s.cuts if j > k])]


def unglued(segs):
    """Cells set so tightly that the gap is no wider than a space: part them where the lines around them start a column."""
    ls = lines(segs)
    spaces = [(start - end) / s.size for l in ls for s in l for end, start, _ in s.cuts]
    space = statistics.median(spaces) if spaces else 0.25
    for k, l in enumerate(ls):  # all lines are stuck together at the same place: the words after it stand under each other, the gap is no plain space
        near = [n for n in range(max(0, k - 6), min(len(ls), k + 7)) if n != k and not l[0].fig and not ls[n][0].fig and abs(ls[n][0].base - l[0].base) < 14 * l[0].size]
        new = []
        for s in l:
            for end, start, _ in s.cuts if len(near) > 2 else ():
                if not s.x0 < start < s.x1:
                    continue
                across = [n for n in near if ls[n][-1].x1 > start + 1 and ls[n][0].x0 < start - 1]
                same = [c[0] for n in across for t in ls[n] for c in t.cuts if abs(c[1] - start) < 0.6] + [
                    a.x1 for n in across for a, b in zip(ls[n], ls[n][1:]) if abs(b.x0 - start) < 0.6]
                if len(same) >= max(3, 0.6 * len(across)) and (start - end > (space + 0.1) * s.size or max(same + [end]) - min(same + [end]) > 0.3 * s.size):
                    first, *rest = parted(s, (end + start) / 2)
                    if rest:
                        new.append(first)
                        s = rest[0]
            new.append(s)
        ls[k] = new
    for _ in range(2):  # what the first pass parts is evidence for the second
        changed = False
        starts = [[s.x0 for s in l[1:]] for l in ls]
        ends = [[s.x1 for s in l[1:] if VALUE.match(s.text)] for l in ls]
        for k, l in enumerate(ls):
            near = [n for n in range(max(0, k - 5), min(len(ls), k + 6)) if n != k and starts[n] and abs(ls[n][0].base - l[0].base) < 9 * l[0].size]
            if not near:
                continue
            new = []
            for s in l:
                for end, start, _ in s.cuts if not s.fig else ():
                    if s.x0 < start < s.x1 and sum(any(abs(x - start) < 0.8 for x in starts[n]) for n in near) >= 2 and sum(
                            any(abs(t.x0 - s.x0) < 1.5 for t in ls[n]) for n in near) >= 1:
                        first, *rest = parted(s, (end + start) / 2)
                        if rest:
                            new.append(first)
                            s, changed = rest[0], True
                last = s.cuts[-1] if s.cuts and not s.fig else None  # a number at the right edge of a column of numbers
                if last and VALUE.match(s.text[last[2]:]) and not VALUE.match(s.text[:last[2]].strip()) and sum(
                        any(abs(x - s.x1) < 0.8 for x in ends[n]) for n in near) >= 2 and sum(any(abs(t.x0 - s.x0) < 1.5 for t in ls[n]) for n in near) >= 2:
                    first, *rest = parted(s, (last[0] + last[1]) / 2)
                    if rest:
                        new.append(first)
                        s, changed = rest[0], True
                new.append(s)
            ls[k] = new
        if not changed:
            break
    old = {id(s) for s in segs}
    for l in ls:  # a gap wider than a space, if not by much, parts two cells: everything after this looks for wide gaps
        for a, b in zip(l, l[1:]):
            if id(b) not in old and 1.25 * space * a.size < b.x0 - a.x1 < (room := max(5.5, 0.6 * a.size)):
                a.x1 = max(a.x0 + 1, b.x0 - room)
    return [s for l in ls for s in l]


def grids(segs, across, down):
    """Tables whose cells are drawn with lines in both directions: the lines say what belongs to which cell.

    Returns the tables as segments that stand for a finished block, and the segments that are left."""
    if len(across) < 3 or len(down) < 3 or len(across) + len(down) > 3000:
        return [], segs
    group = list(range(len(across) + len(down)))

    def root(k):
        while group[k] != k:
            group[k] = k = group[group[k]]
        return k
    for i, (a, b, y) in enumerate(across):
        for j, (c, d, x) in enumerate(down):
            if a - 2 <= x <= b + 2 and c - 2 <= y <= d + 2:
                group[root(i)] = root(len(across) + j)
    parts = collections.defaultdict(lambda: ([], []))
    for i, r in enumerate(across):
        parts[root(i)][0].append(r)
    for j, r in enumerate(down):
        parts[root(len(across) + j)][1].append(r)

    def stops(values):
        out = []
        for v in sorted(values):
            if not out or v - out[-1] > 3:
                out.append(v)
        return out
    made = []
    for hs, vs in parts.values():
        ys, xs = stops(r[2] for r in hs), stops(r[2] for r in vs)
        if len(ys) < 3 or len(xs) < 3 or len(xs) > 40:
            continue
        x0, x1, y0, y1 = xs[0], xs[-1], ys[0], ys[-1]
        inside = [s for s in segs if x0 - 2 < (s.x0 + s.x1) / 2 < x1 + 2 and y0 - 1 < (s.y0 + s.y1) / 2 < y1 + 1]
        if len(inside) < 4 or any(s.fig for s in inside):
            continue
        walls = lambda k, top, bottom: any(abs(x - xs[k]) < 3 and a - 2 <= (top + bottom) / 2 <= b + 2 for a, b, x in vs)  # is there a line here?
        floors = lambda j, left, right: any(abs(y - ys[j]) < 3 and a - 2 <= (left + right) / 2 <= b + 2 for a, b, y in hs)
        pieces = inside
        for x in xs[1:-1]:
            pieces = [t for s in pieces for t in (parted(s, x) if s.x0 < x - 2 and s.x1 > x + 2 else [s])]
        rows, filled, bold = [], 0, []
        for j, (top, bottom) in enumerate(zip(ys, ys[1:])):
            cells, k = [[] for _ in xs[1:]], 0
            here = [s for s in pieces if top < (s.y0 + s.y1) / 2 <= bottom]
            starts = [0]
            for k in range(1, len(xs) - 1):
                starts.append(k if walls(k, top, bottom) else starts[-1])
            for s in here:
                k = max(range(len(xs) - 1), key=lambda k: min(s.x1, xs[k + 1]) - max(s.x0, xs[k]))
                cells[starts[k]].append(s)
            per = [lines(c) for c in cells]
            several = sum(len(p) > 1 for p in per) > 1 and len(ys) <= 4 and len({len(p) for p in per if len(p) > 1}) == 1
            if several:  # lines only around the header and the whole: the rows between have none
                base = max(per, key=len)
                for l in base:
                    rows.append([joined([s for s in c if abs(s.base - l[0].base) < 0.4 * s.size] or [Seg(0, 0, 0, 0, 0, 1)]) for c in cells])
                    bold.append(False)
                continue
            row = [unwrap([joined(l) for l in p]) for p in per]
            if not any(row):
                continue
            for k, text in enumerate(row):  # a cell that reaches over several rows counts in each of them
                if not text and rows and starts[k] == k and j and not floors(j, xs[k], xs[k + 1]) and len(rows[-1][k]) < 60:
                    row[k] = rows[-1][k]
            rows.append(row)
            bold.append(sum(s.bold for s in here) > 0.6 * sum(len(s.text) for s in here))
        keep = [k for k in range(len(xs) - 1) if any(r[k] for r in rows)]
        rows = [[r[k] for k in keep] for r in rows]
        filled = sum(bool(c) for r in rows for c in r)
        if len(rows) < 2 or len(keep) < 2 or filled < 0.35 * len(rows) * len(keep) or max(len(c) for r in rows for c in r) > 900:
            continue  # a drawing, a form, or boxes around running text
        header = bold[0] and not all(bold)
        guess = not header and names_columns(rows)
        size = statistics.median(s.size for s in inside)
        block = Block("table", (x0, y0, x1, y1), "", size, False, rows, header or guess, [(xs[k], xs[k + 1]) for k in keep], guess=guess)
        made.append(Seg(x0, y0, x1, y1, y1, size, "", fig=True, made=block))
        gone = {id(s) for s in inside}
        segs = [s for s in segs if id(s) not in gone]
    return made, segs


# --- paragraphs ------------------------------------------------------------------------------------------------------

def unwrap(parts):
    """Join wrapped lines; a hyphen at a line end is dropped only between lower-case letters."""
    out = ""
    for p in parts:
        if out.endswith(("-", "\u2010", "\u00ad")) and len(out) > 2 and out[-2].islower() and p[:1].islower():
            out = out[:-1] + p
        elif out and (out.endswith("-") and out[-2:-1].isalnum() or wide(out[-1]) and wide(p[:1])):
            out += p
        else:
            out += (" " if out else "") + p
    return out


def wide(ch):
    return bool(ch) and "　" <= ch <= "鿿" or "＀" <= ch <= "￯"


def paragraphs(segs, out):
    """Group the lines of one column into headings, paragraphs and list items."""
    if not segs:
        return
    ls = lines(segs)
    right = max(s.x1 for s in segs)
    steps = [(b[0].base - a[0].base) / max(a[0].size, b[0].size) for a, b in zip(ls, ls[1:])
             if not a[0].fig and not b[0].fig and abs(a[0].size - b[0].size) < 0.5]
    steps = [s for s in steps if 0.8 < s < 2.5]
    lead = statistics.median_low(steps) if steps else 1.25
    part = []

    def look(l):
        big = max(l, key=lambda s: len(s.text))
        return big.size, sum(s.bold for s in l) > 0.8 * sum(len(s.text.replace(" ", "")) for s in l)

    def close():
        if not part:
            return
        size, bold = look(part[0])
        text = unwrap([joined(l) for l in part])
        kind = "item" if ITEM.match(text) else "text"
        out.append(Block(kind, union([s for l in part for s in l]), text, size, bold))
        part.clear()

    for l in ls:
        if l[0].fig:
            close()
            out.append(l[0].made or Block("figure", (l[0].x0, l[0].y0, l[0].x1, l[0].y1), l[0].text))
            continue
        if part:
            prev = part[-1]
            (s0, b0), (s1, b1) = look(prev), look(l)
            step = (l[0].base - prev[0].base) / max(s0, s1)
            short = prev[-1].x1 < right - 0.15 * (right - prev[0].x0)
            indent = l[0].x0 - prev[0].x0 > 0.8 * s1 and len(part) > 1
            # "for a period of fifteen / (15) days": a number at the start of a line in the middle of a sentence begins no list item
            runs_on = not short and re.match(r"\(?\w", l[0].text) and abs(l[0].x0 - prev[0].x0) < 0.3 * s1 and not re.search(r"(?:[.;:,!?\u2014]|\b(?:and|or))[\"\u201d)]*$", prev[-1].text)
            # a bold line under a numbered heading, whose first word would have fitted up there, is no second line of it
            word = (l[0].x1 - l[0].x0) * (len(l[0].text.split(" ")[0]) + 1) / max(1, len(l[0].text))
            below = (b0 and b1 and len(part) == 1 and re.match(r"(?:\d+\.|\d+(?:\.\d+)+\.?)\s+[A-Z]", joined(prev)) and l[0].text[0].isupper()
                     and abs(l[0].x0 - prev[0].x0) < 2 and prev[-1].x1 + word < right - 2 * s1)
            if (below or step > 1.22 * lead or step < 0.3 or abs(s0 - s1) > 0.08 * s0 or b0 != b1 or (ITEM.match(joined(l)) and not runs_on)
                    or (indent and (short or re.search(r"[.!?:”\"]$", prev[-1].text)))):
                close()
        part.append(l)
    close()


def labelled(blocks):
    """Boxes of a form: a small label and under it what it stands for in larger type. Three or more on a page are read as "label: value"."""
    def pair(a, b):
        return (a.kind in ("text", "item") and b.kind in ("text", "item") and not a.rows and not b.rows and len(a.text) <= 60 and a.size * 1.12 <= b.size <= a.size * 2
                and abs(a.box[0] - b.box[0]) < 0.6 * b.size and b.box[3] - b.box[1] < 1.6 * b.size and -0.5 * b.size < b.box[1] - a.box[3] < b.size)
    first = [k for k, (a, b) in enumerate(zip(blocks, blocks[1:])) if pair(a, b)]
    if len(first) < 3:
        return blocks
    out, k = [], 0
    while k < len(blocks):
        b = blocks[k]
        if k in first:
            v = blocks[k + 1]
            b = Block("text", (min(b.box[0], v.box[0]), b.box[1], max(b.box[2], v.box[2]), v.box[3]), f"{b.text.rstrip(' :')}: {v.text}", b.size, False)
            k += 1
        out.append(b)
        k += 1
    return out


def tidy(segs, body):
    """Join list bullets and large initial letters to the text that follows them."""
    out = sorted(segs, key=lambda s: (round(s.base), s.x0))
    k = 0
    while k < len(out):
        s = out[k]
        if not s.fig and BULLET.match(s.text) and k + 1 < len(out):
            n = out[k + 1]
            # a dash under or over a short value in the same place is an empty cell of a table, not a bullet
            cell = s.text in "-–—" and any(abs(t.x0 - s.x0) < 1.5 and t.x1 < n.x0 - 0.3 * s.size and abs(t.base - s.base) < 12 * s.size
                                           and not BULLET.match(t.text) for t in out if not t.fig)
            if not n.fig and not cell and abs(n.base - s.base) < 0.4 * s.size and 0 <= n.x0 - s.x1 < 3 * s.size and len(n.text) > 3:
                n.cuts = [(s.x1, n.x0, len(s.text) + 1)] + [(x, y, at + len(s.text) + 1) for x, y, at in n.cuts]
                n.text, n.x0, n.bold = f"{s.text} {n.text}", s.x0, n.bold + s.bold
                del out[k]
                continue
        if not s.fig and len(s.text) <= 2 and s.text.isalpha() and s.size > 1.8 * body:
            near = [n for n in out if n is not s and not n.fig and n.size < 1.3 * body and 0 <= n.x0 - s.x1 < 1.5 * body
                    and s.y0 - body < n.y0 < s.y1]
            if near:
                n = min(near, key=lambda n: n.base)
                n.cuts = [(x, y, at + len(s.text)) for x, y, at in n.cuts]
                n.text, n.x0 = s.text + n.text, s.x0
                for other in near:
                    other.x0 = s.x0  # the lines beside the letter start where the paragraph does
                del out[k]
                continue
        k += 1
    return out


class Page:
    """What was found on one page before layout: text runs by direction, rules, filled boxes and pictures."""

    def __init__(self, page):
        self.frame = frame = Frame(page)
        self.w, self.h = frame.w, frame.h
        self.by_dir = {q: stretched(segs) for q, segs in segments(page, frame).items()}
        self.letters = sum(len(s.text) for ss in self.by_dir.values() for s in ss)
        self.across, self.down, self.fills, images, shapes = drawings(page, frame)
        images = bands_joined(images)
        self.images, self.score = images, 1.0
        area = self.w * self.h
        figs = [b for b in images if 0.02 * area < (b[2] - b[0]) * (b[3] - b[1]) and b[2] - b[0] > 40 and b[3] - b[1] > 40]
        if self.letters > 300:  # a page-wide picture under plenty of text is a background or the scan behind a text layer
            figs = [b for b in figs if (b[2] - b[0]) * (b[3] - b[1]) < 0.7 * area]
        figs += [b for b in drawn_figures(shapes, frame) if not any(overlap(b, f) > 0.5 for f in figs)]
        self.figs = [b for k, b in enumerate(figs)
                     if not any(overlap(b, f) > 0.85 and (f != b or j < k) for j, f in enumerate(figs) if j != k)]

    def runs(self):
        """[(box, text)] of all text runs as they stand on the page."""
        return getattr(self, "seen", None) or [(self.frame.back(q, (s.x0, s.y0, s.x1, s.y1)), s.text) for q, ss in self.by_dir.items() for s in ss]

    def blocks(self):
        """Blocks in reading order. Text that runs in another direction than most of the page comes last."""
        out, f = [], self.frame
        for q in sorted(self.by_dir, key=lambda q: -sum(len(s.text) for s in self.by_dir[q])):
            out += arrange(self.by_dir[q], [] if out else [f.turn(q, b) for b in self.figs],
                           [f.turn(q, r) for r in boxes(self.across, self.down)], [f.turn(q, b) for b in self.fills],
                           (f.w, f.h) if q % 2 == 0 else (f.h, f.w), lambda b, q=q: f.back(q, b))
        return out or [Block("figure", b) for b in sorted(self.figs, key=lambda b: (b[1], b[0]))]


def bands_joined(images, near=0.6):
    """Some programs store one picture in bands or tiles. Those that share a whole edge become one picture again."""
    def along(boxes, turn):
        boxes, out = sorted((turn(b) for b in set(boxes)), key=lambda b: (b[1], b[0])), []
        open_ = {}  # the pictures that end at about this height
        for b in boxes:
            key = next((k for k in ((round(b[0]) + i, round(b[2]) + j, round(b[1]) + n) for i in (0, -1, 1) for j in (0, -1, 1) for n in (0, -1, 1))
                        if k in open_ and all(abs(x - y) < near for x, y in ((out[open_[k]][0], b[0]), (out[open_[k]][2], b[2]), (out[open_[k]][3], b[1])))), None)
            at = open_.pop(key) if key else len(out)
            if key:
                a = out[at]
                out[at] = min(a[0], b[0]), a[1], max(a[2], b[2]), b[3]
            else:
                out.append(b)
            open_[round(b[0]), round(b[2]), round(b[3])] = at
        return [turn(b) for b in out]
    return along(along(images, lambda b: b), lambda b: (b[1], b[0], b[3], b[2]))


def boxes(across, down):
    return [(x0, y - 0.1, x1, y + 0.1) for x0, x1, y in across] + [(x - 0.1, y0, x + 0.1, y1) for y0, y1, x in down]


def overlap(a, b):
    """Share of a that lies in b."""
    w, h = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
    return w * h / max(1e-6, (a[2] - a[0]) * (a[3] - a[1])) if w > 0 and h > 0 else 0


def arrange(segs, figs, thin, fills, size, back=lambda b: b):
    """Blocks for upright segments (from a text layer or from OCR), figures, thin rules and filled boxes."""
    rules = [(x0, x1, (y0 + y1) / 2) for x0, y0, x1, y1 in thin if x1 - x0 > y1 - y0]
    tables, segs = grids(segs, rules, [(y0, y1, (x0 + x1) / 2) for x0, y0, x1, y1 in thin if x1 - x0 <= y1 - y0]) if not figs else ([], segs)
    for x0, y0, x1, y1 in fills:
        if y1 - y0 < 0.5 * size[1] and x1 - x0 < 0.98 * size[0]:
            rules += [(x0, x1, y0), (x0, x1, y1)]
    labels = collections.defaultdict(list)
    plain = []
    for s in segs:
        k = next((k for k, f in enumerate(figs) if overlap((s.x0, s.y0, s.x1, s.y1), f) > 0.7), None)
        (plain if k is None else labels[k]).append(s)
    body = statistics.median([s.size for s in plain for _ in range(1 + len(s.text) // 8)] or [10])
    plain = tidy(unglued(plain), body)
    # Boxes with a tint or a frame (sidebars, stat blocks) are read as a unit of their own.
    plain += [Seg(*f, f[3], body, " | ".join(joined(l) for l in lines(labels[k])), fig=True) for k, f in enumerate(figs)] + tables
    out = []
    flow(plain, rules, max([s.x1 for s in plain], default=0) - min([s.x0 for s in plain], default=0), out)
    out = labelled(out)
    for b in out:
        b.box = tuple(round(v, 1) for v in back(b.box))
    return captions(out, body)


def captions(blocks, body):
    """Give figures and tables the caption printed next to them."""
    out = []
    for b in blocks:
        prev = out[-1] if out else None
        wording = b.kind == "text" and len(b.text) < 400
        if wording and prev is not None and prev.kind == "figure" and -2 < b.box[1] - prev.box[3] < 2.5 * body and (
                CAPTION.match(b.text) or b.size < 0.95 * body):
            b.kind = "caption"
        elif b.kind in ("table", "figure") and prev is not None and prev.kind == "text" and len(prev.text) < 250 and (
                -2 < b.box[1] - prev.box[3] < 2 * body) and (CAPTION.match(prev.text) or prev.size < 0.95 * body):
            prev.kind = "caption"
        out.append(b)
    return out
