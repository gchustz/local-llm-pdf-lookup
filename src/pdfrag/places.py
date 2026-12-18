"""Where on a page something stands: from the sentence of an answer to the part that it was written from, and from that part to the printed lines."""
import difflib
import re

from .evidence import is_table, split, words
from .search import STOP

NUMBER = re.compile(r"\d")
YEAR = re.compile(r"(?:19|20)\d\d")
BULLET = re.compile(r"^\s*(?:[•·▪◦‣*–-]|\(?[a-z0-9]\)|\d+\.)\s+(?=\S)")


def keys(claim):
    """The words of a claim that say by themselves where it comes from: its amounts, dates and codes."""
    return sorted({w for w in words(re.sub(r"\[\d+\]", " ", claim)) if NUMBER.search(w)})


def holding(runs, boxes, wanted):
    """Of the boxes found for a part, those of the printed runs that hold one of the claim's amounts or codes: the line to point at."""
    if not wanted:
        return []
    said = {tuple(b): set(words(t)) for b, t in runs}
    dated = re.compile(r"(?:19|20)\d\d(?:-\d\d){0,2}")
    for want in ({w for w in wanted if not dated.fullmatch(w)}, set(wanted)):  # an amount or code before a date (technician: 128 N·m, not 2019-03)
        out = [b for b in boxes if said.get(tuple(b), set()) & want]
        if out:
            return out
    return []


def parts_of(text):
    """The paragraphs and table rows of a page, as they can be marked. The row of column names comes with the number 0: it is only marked by itself."""
    out = []
    for block in split(text):
        if is_table(block):
            rows = [r for r in block.split("\n") if r.strip() and not re.fullmatch(r"[|\s:-]+", r)]
            out += [(r, k == 0 and len(rows) > 2) for k, r in enumerate(rows)]
        else:
            out.append((block, False))
    return out


def told_by(claim, text, shown=(), most=8):
    """The parts of a page that a sentence restates, best first. shown: the descriptions of its pictures."""
    claim = re.sub(r"\[\d+\]", " ", claim)
    stem = lambda w: w if NUMBER.search(w) else w[:5]
    worth = lambda w: 1 if not NUMBER.search(w) else 3 if len(w) < 5 else 4  # an amount or a code says by itself where it comes from
    weighed = lambda t: {stem(w): worth(w) for w in words(t) if len(w) > 1 and w not in STOP or NUMBER.search(w)}
    options = [(p, {stem(w) for w in words(p)}, 0.5 if names else 1) for p, names in parts_of(text)] + [(p, {stem(w) for w in words(p)}, 0.8) for p in shown if p]
    same = lambda want, o: sum(v for w, v in want.items() if w in o[1])
    gain = lambda want, o: o[2] * same(want, o) / (6 + len(o[1])) ** 0.25  # a short part that says it is better than a long one
    left, out = weighed(claim), []
    hits = lambda o: sum(0.5 if YEAR.fullmatch(w) else 1 for w in left if NUMBER.search(w) and w in o[1])  # the claimed value's part comes first (ux-1)
    while options and len(out) < most:
        best = max(options, key=lambda o: (hits(o), gain(left, o)))
        if best in out or same(left, best) < (1 if not out else 4):
            break
        out.append(best)
        left = {w: v for w, v in left.items() if w not in best[1]}
    for clause in re.split(r"[;,.]\s+|\s(?:and|but|or|while|whereas)\s", claim):  # a list restates several rows, which share words
        want = weighed(clause)
        if out and sum(want.values()) >= 3 and len(out) < most:
            best = max(options, key=lambda o: gain(want, o))
            if same(want, best) >= max(3, 0.6 * sum(want.values())) and same(want, best) > max(same(want, o) for o in out):
                out.append(best)
    return [o[0] for o in out]


def quoted(claim, parts, text, most=3, room=330):
    """The parts of a page that an answer took something from, word for word, short enough to be read below it. Table rows come with their column names."""
    names, header = {}, set()
    for block in split(text):
        if is_table(block):
            header.add(block.split("\n")[0])  # column names alone show nothing (ux-4 technician: [1] showed "Part Number; Description; Qty per Vehicle")
            rows = [[c.strip() for c in r.strip().strip("|").split("|")] for r in block.split("\n") if r.strip() and not re.fullmatch(r"[|\s:-]+", r)]
            for line in block.split("\n"):
                names[line] = rows[0] if len(rows) > 1 and not line.startswith(block.split("\n")[0]) else []
    stem = lambda t: {w if NUMBER.search(w) else w[:5] for w in words(re.sub(r"\[\d+\]", " ", t)) if w not in STOP}
    out, want = [], stem(claim)
    worth = lambda p: sum(3 if NUMBER.search(w) else 1 for w in want & stem(p))
    values = {w for w in want if NUMBER.search(w) and not YEAR.fullmatch(w)}
    parts = [p for p in parts if p not in header] or parts  # but a page whose table only begins there has nothing else to show
    heads, parts = [p for p in parts if p.startswith("#")], [p for p in parts if not p.startswith("#")]
    if heads and not parts:  # g23: 18 of 847 sources had nothing under them, the claim's best part being a heading (the mill reopened ... fourteen looms)
        body = told_by(claim, re.sub(r"(?m)^#.*$", "", text))
        held = lambda ps: len(values & set().union(*(stem(p) for p in ps))) if ps else -1
        heading = re.sub(r"^#+\s*", "", heads[0])
        parts = body if body and held(body) >= held([heading]) else [heading]  # the heading only when it alone holds the claim's values
    if values and any(values & stem(p) for p in parts):  # the quote shows the claimed value, not the heading or a neighbour (ux-1: technician, game master)
        parts = sorted(parts, key=lambda p: -len(values & stem(p)))
        parts = [p for p in parts if values & stem(p)] + [p for p in parts if not values & stem(p) and worth(window(claim, " ".join(p.split()), room)) >= 4]
    else:
        parts = parts[:1] + [p for p in parts[1:] if worth(window(claim, " ".join(p.split()), room)) >= 4]  # a few common words are no reason to show a passage
    for part in sorted(parts[:most], key=lambda p: text.find(p)):
        if part.lstrip().startswith("|"):
            cells, heads = [c.strip() for c in part.strip().strip("|").split("|")], names.get(part, [])
            out.append("; ".join(f"{h.rstrip(':')}: {c}" if h and h != c else c for h, c in zip(heads if len(heads) == len(cells) else [""] * len(cells), cells) if c))
        else:
            out.append(BULLET.sub("", " ".join(part.split())))
        if len(out[-1]) > room:
            out[-1] = window(claim, out[-1], room)
    return out


def window(claim, text, room):
    """The sentences of a long paragraph that fit the claim best, with their neighbours as long as there is room."""
    want = {w if NUMBER.search(w) else w[:5] for w in words(re.sub(r"\[\d+\]", " ", claim)) if w not in STOP}
    pieces = re.split(r"(?<=[.;!?])\s+(?=[A-Z(\"“•\d])", text)
    worth = [sum(3 if NUMBER.search(w) else 1 for w in {w if NUMBER.search(w) else w[:5] for w in words(p)} & want) / (8 + len(p)) ** 0.5 for p in pieces]
    a = b = max(range(len(pieces)), key=worth.__getitem__)
    while True:
        size = sum(map(len, pieces[a:b + 1])) + b - a
        sides = [(worth[k], k) for k in (b + 1, a - 1) if 0 <= k < len(pieces) and size + len(pieces[k]) < room]
        if not sides:
            break
        k = max(sides, key=lambda s: s[0])[1]
        a, b = min(a, k), max(b, k)
    out = " ".join(pieces[a:b + 1])
    if len(out) > 1.5 * room:
        out = re.sub(r"\s+\S*$", "", out[:room]) + " …"
    return "… " * (a > 0) + out + " …" * (b + 1 < len(pieces) and not out.endswith("…"))


def find(part, runs):
    """The printed runs [(box, text)] that make up this part: their boxes. A run counts if its words follow each other in the part."""
    want = words(part)
    if not want:
        return []
    at, found = {}, []
    for k, w in enumerate(want):
        at.setdefault(w, []).append(k)
    for box, text in runs:
        have = words(text)
        if not have:
            continue
        best = 0, 0
        for s in {p - j for j, w in enumerate(have) for p in at.get(w, ())}:  # where the run would begin in the part
            same = sum(0 <= s + j < len(want) and want[s + j] == w for j, w in enumerate(have))
            if same > best[0]:
                best = same, s
        same, s = best
        if same < 0.6 * len(have):  # OCR may have read it a little differently, or a word is missing on one side
            blocks = difflib.SequenceMatcher(None, have, want, autojunk=False).get_matching_blocks()
            close = [b for b in blocks if b.size]
            same = sum(b.size for b in close)
            if not close or same < 0.6 * len(have) or close[-1].b - close[0].b > 2 * len(have):
                continue
            s = close[0].b - close[0].a
        found.append((same, s, s + len(have), box, len(have)))
    best, most = [], 0
    for anchor in sorted(found, key=lambda f: -f[0])[:12]:
        taken, boxes, score = set(range(max(0, anchor[1]), anchor[2])), [anchor[3]], anchor[0]
        rest = [f for f in found if f is not anchor]
        while True:
            near = []
            for f in rest:
                new = [k for k in range(max(0, f[1]), min(f[2], len(want))) if k not in taken]
                if len(new) < 0.6 * f[4]:
                    continue
                gap = min(distance(f[3], b) for b in boxes)
                if gap < 2.2 or f[0] >= 4:  # close by, or long enough to be sure, as in the next column
                    near.append((gap, -f[0], f, len(new)))
            if not near:
                break
            _, _, f, new = min(near, key=lambda x: x[:2])
            rest.remove(f)
            taken |= set(range(max(0, f[1]), f[2]))
            boxes.append(f[3])
            score += min(new, f[0])  # words that another run has already given don't count again
        if score > most:
            best, most = boxes, score
    return best if most >= 0.4 * len(want) or most >= 8 else []


def distance(a, b):
    """The gap between two boxes in line heights. Along a line wide gaps count little, since the cells of a row stand far apart."""
    high = max(4.0, min(a[3] - a[1], b[3] - b[1]))
    down = max(0, a[1] - b[3], b[1] - a[3]) / high
    along = max(0, a[0] - b[2], b[0] - a[2]) / high
    return down + (along / 40 if min(a[3], b[3]) - max(a[1], b[1]) > 0.4 * high else along / 4)


def merged(boxes, row=False):
    """Few boxes to draw: lines of one paragraph become one, and the cells of a row."""
    out = [list(b) for b in boxes]
    k = 0
    while k < len(out):
        for j in range(len(out)):
            a, b = out[k], out[j]
            if j == k:
                continue
            high = max(4.0, min(a[3] - a[1], b[3] - b[1], 14))
            wide = min(a[2], b[2]) - max(a[0], b[0])
            deep = min(a[3], b[3]) - max(a[1], b[1])
            if (wide > 0.3 * min(a[2] - a[0], b[2] - b[0]) and deep > -1.3 * high) or (deep > 0.4 * high and (row or wide > -2 * high)):
                out[k] = [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]
                del out[j]
                k = -1
                break
        k += 1
    return out
