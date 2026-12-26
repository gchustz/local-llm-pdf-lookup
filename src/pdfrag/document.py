"""What only shows across pages: running headers, heading ranks, tables that go on, sections; then passages to index."""
import collections
import difflib
import pathlib
import re

import numpy as np

from .layout import ITEM, VALUE, Block, lines, unwrap

PAGE_NUMBER = re.compile(r"[\s\-–—|·•()]*(?:page\.?\s*)?(?:\d{1,4}|[ivxlc]{1,6})(?:\s*(?:/|of|de|von|sur)\s*\d+)?[\s\-–—|·•()]*")
TARGET, LIMIT = 900, 1500  # characters in a passage; a table row or paragraph is only cut when it alone passes LIMIT


def _key(text):
    return re.sub(r"\d+|\b[ivxlc]+\b", "#", text.casefold()).strip()


def heads_table(line, segs, width):
    """Is this line the names of columns, repeated on every page of a long table? Then its cells stand in line with those of the rows below."""
    if len(line) < 2 or len(line) == 2 and line[1].x0 - line[0].x1 > 0.4 * width:
        return False
    size = line[0].size
    below = [l for l in lines([s for s in segs if line[0].base + 0.5 * size < s.base < line[0].base + 12 * size]) if len(l) > 1][:4]
    level = lambda s, t: min(abs(s.x0 - t.x0), abs(s.x1 - t.x1), abs(s.x0 + s.x1 - t.x0 - t.x1) / 2) < 2
    return len(below) > 1 and all(sum(any(level(s, t) for t in l) for l in below) >= 2 for s in line)


def lookalikes(where, need):
    """OCR spells a running header differently each time. Yields the groups of lines that resemble each other at one height and stand on at least so many pages.

    A book of 1,000 pages has thousands of such lines. Only those that share enough pairs of letters are compared in full."""
    keys = [k for k in where if len(k[0]) > 8]
    pairs = np.zeros((len(keys), 512), np.float32)
    for row, (text, _) in zip(pairs, keys):
        for a, b in zip(text, text[1:]):
            row[(31 * ord(a) + ord(b)) % 512] += 1
    pairs /= np.linalg.norm(pairs, axis=1, keepdims=True)
    height, count, done = np.array([y for _, y in keys]), np.array([len(where[k]) for k in keys]), np.zeros(len(keys), bool)
    for i in np.argsort(-count, kind="stable"):
        near = np.flatnonzero(abs(height - height[i]) <= 2)
        near = near[pairs[near] @ pairs[i] > 0.4]
        if done[i] or count[near].sum() < need:
            continue
        match = difflib.SequenceMatcher(None, "", keys[i][0])

        def alike(j):
            match.set_seq1(keys[j][0])
            return match.quick_ratio() > 0.7 and match.ratio() > 0.7
        some = near[::len(near) // 25 + 1]  # if hardly any of these is alike, so many can't be
        if len(near) > 60 and sum(map(alike, some)) * len(near) < 0.4 * need * len(some):
            continue
        same = [j for j in near if alike(j)]
        if count[same].sum() >= need:
            done[same] = True
            yield [keys[j] for j in same]


def steady(lines):
    """Do the numbers in these lines stay the same or count along with the pages? "Invoice No. 1043" or "Meeting of 8 May 1922" at the top of a page
    looks like the line on the next page, and is what the page is about. lines: [(number of the page, text)]."""
    numbers = [(page, set(re.findall(r"\d+", text))) for page, text in lines]
    same, along = collections.Counter(n for _, ns in numbers for n in ns), collections.Counter(int(n) - page for page, ns in numbers for n in ns if len(n) < 5 and int(n) < 1500)  # above that it is a year
    often = min(3, len(lines))
    good = sum(all(same[n] >= often or len(n) < 5 and int(n) < 1500 and along[int(n) - page] >= often for n in ns) for page, ns in numbers)
    return good >= 0.5 * len(lines)


def drop_furniture(pages):
    """Remove text that comes back at the same height in the top or bottom margin, and lone page numbers there.

    This works on the text runs before layout, so a footer can't end up as the last row of a table."""
    marks, where = [], collections.defaultdict(list)
    for i, p in enumerate(pages):
        for segs in p.by_dir.values():
            for line in lines([s for s in segs if s.y1 < 0.11 * p.h or s.y0 > 0.89 * p.h]):
                text = " ".join(s.text for s in line)
                if len(text) < 200:
                    marks.append((p, segs, line, (_key(text), round(line[0].base / 6)), text))
                    if not where[marks[-1][3]] or where[marks[-1][3]][-1][0] != i:
                        where[marks[-1][3]].append((i, text))
    need = 2 if len(pages) < 8 else max(3, 0.12 * len(pages))
    groups = [[(key, y + d) for d in (-1, 0, 1) if (key, y + d) in where] for key, y in where if len(where[key, y]) >= need]
    if any(p.score < 1 for p in pages):
        groups += lookalikes(where, need)
    furniture = {k for g in groups if steady([x for k in g for x in where[k]]) for k in g}
    for p, segs, line, key, text in marks:
        if key in furniture and not heads_table(line, segs, p.w) or PAGE_NUMBER.fullmatch(text.casefold()):
            segs[:] = [s for s in segs if not any(s is t for t in line)]


def run_in(b, after, body):
    if b.kind not in ("text", "item") or after is None or after.kind != "text" or not b.bold or not 0.93 * body <= b.size < 1.12 * body or abs(after.size - b.size) > 0.05 * body:
        return False
    if not re.match(r"[^\W_]|[\"“‘'(•]", b.text) or not re.match(r"[a-z]{2,}[ ,;.]", after.text) or re.search(r"[.!?:;]\W*$", b.text):
        return False
    if abs(after.box[0] - b.box[0]) > 1.5 * b.size or not -0.5 * b.size <= after.box[1] - b.box[3] <= b.size:
        return False
    return bool(re.search(r"[.!?]\s+[A-Z]", b.text)) or len(b.text.split()) >= 10 or b.text.endswith("-")


def rejoin(p, body):
    out = []
    for b in p:
        if out and run_in(out[-1], b, body):
            lead = out.pop()
            b.text = unwrap([lead.text.rstrip(), b.text])
            b.box = (min(lead.box[0], b.box[0]), min(lead.box[1], b.box[1]), max(lead.box[2], b.box[2]), max(lead.box[3], b.box[3]))
        out.append(b)
    return out


def rank_headings(pages):
    """Mark blocks as headings by size and weight against the book's body text, and give each a level."""
    sizes = collections.Counter()
    for b in (b for p in pages for b in p if b.kind in ("text", "item")):
        sizes[round(b.size * 2) / 2] += len(b.text)
    body = sizes.most_common(1)[0][0] if sizes else 10
    styles = set()
    for p in pages:
        p[:] = rejoin(p, body)
        for b, after in zip(p, p[1:] + [None]):
            if b.kind not in ("text", "item") or len(b.text) > 160 or b.box[3] - b.box[1] > 5 * b.size:
                continue
            letters = re.sub(r"[\W\d_]", "", b.text)
            shout = len(letters) > 3 and letters.isupper() and after is not None and after.kind == "text" and not after.text.isupper()
            if not letters or b.text.rstrip()[-1:] in ".,;" and not re.match(r"[\d.]+\s", b.text):
                continue
            if b.size >= 1.12 * body or (b.bold and b.size >= 0.93 * body) or (shout and b.size >= 0.93 * body):
                b.kind = "heading"
                styles.add((round(b.size * 2) / 2, b.bold or shout))
    order = {s: n for n, s in enumerate(sorted(styles, reverse=True), 1)}
    for b in (b for p in pages for b in p if b.kind == "heading"):
        near = min(order, key=lambda s: (abs(s[0] - b.size), s[1] != b.bold))
        b.level = order[near]
    return body


def broken(a, b, at):
    """Whether row `at` of table b is the rest of the last row of table a: Word breaks a row where the page ends."""
    above, rest = a.rows[-1], b.rows[at]
    had, has = [k for k, c in enumerate(above) if c], [k for k, c in enumerate(rest) if c]
    if not has or len(above) != len(rest) or not set(has) <= set(had) or any(VALUE.match(above[k]) and VALUE.match(rest[k]) for k in has):
        return False
    open_end = re.compile(r"(?:[-,(/&]|\b(?:of|at|and|the|for|to|in|on|or|by|with|from|per)(?: \d+)?)$")  # "Net book value at 31"
    goes_on = [not above[k].endswith((".", "!", "?")) and (rest[k][0].islower() or rest[k][0] == "(" or bool(open_end.search(above[k]))) for k in has]
    if rest[0]:
        return all(goes_on) if has == had else goes_on[0]
    others = a.rows[at:-1] + b.rows[at + 1:]
    grouped = any(not r[0] for r in others)  # tables that leave the first cell empty when it stays the same
    return any(goes_on) or not grouped and len(had) > 2 and (2 * len(has) <= len(had) or len(others) > 3)


def join_tables(pages):
    """A table that goes on at the top of the next page or column gets the first part's header row and caption."""
    last, title = None, ""

    def starts_match(a, b):
        wide = a.cols[-1][1] - a.cols[0][0]
        near = lambda n: all(abs((x[n] - a.cols[0][0]) - (y[n] - b.cols[0][0])) < max(4, 0.02 * wide) for x, y in zip(a.cols, b.cols))
        return len(a.cols) == len(b.cols) and (near(0) or near(1) or sum(
            abs((x[0] - a.cols[0][0]) - (y[0] - b.cols[0][0])) < 4 or abs((x[1] - a.cols[0][0]) - (y[1] - b.cols[0][0])) < 4
            for x, y in zip(a.cols, b.cols)) == len(a.cols))

    def spread(a, b):
        """Row a.rows[0] laid over the columns of table b, when a has empty cells and so fewer columns; None if it doesn't fit."""
        row = [""] * len(b.cols)
        for (x0, x1), text in zip(a.cols, a.rows[0]):
            over = [min(x1, d) - max(x0, c) for c, d in b.cols]
            k = over.index(max(over))
            if over[k] <= 0 or row[k]:
                return None
            row[k] = text
        return row
    waiting = None  # the header row of a table whose other rows start on the next page: (its page, the block, caption)
    for p in pages:
        for k, b in enumerate(list(p)):
            if b.kind == "text" and b.rows and last is not None and starts_match(last, b):
                b.kind, b.text = "table", ""
            head, waiting = waiting, None
            top = None
            if head and b.kind == "table" and (not b.header or b.guess):
                top = head[1].rows[0] if starts_match(head[1], b) else spread(head[1], b) if len(head[1].cols) < len(b.cols) else None
            if top:
                b.rows.insert(0, top)
                b.header, b.text = True, b.text or head[2]
                head[0].remove(head[1])
            elif b.kind == "text" and b.rows:
                waiting = p, b, p[k - 1].text if k and p[k - 1].kind == "caption" else ""
            if b.kind != "table":
                if b.kind != "figure" and not (b.kind == "caption" and k + 1 < len(p) and p[k + 1].kind == "table"):
                    last = None  # running text in between: the next table is a new one
                continue
            before = p[p.index(b) - 1] if p.index(b) else None
            own = before.text if before and before.kind == "caption" else ""
            if last is not None and not own and starts_match(last, b):
                if last.header:
                    if [c.casefold() for c in b.rows[0]] != [c.casefold() for c in last.rows[0]]:
                        b.rows.insert(0, last.rows[0])
                    b.header = True
                at = 0  # rows of the header, which is repeated and may take two lines
                while at < min(len(b.rows), len(last.rows)) - 1 and b.rows[at] == last.rows[at]:
                    at += 1
                at = max(at, int(b.header))
                while len(b.rows) > at + 1 and any(b.rows[at]) and all(h.endswith(c) for h, c in zip(last.rows[0], b.rows[at]) if c) and not b.rows[at][0]:
                    del b.rows[at]  # the second line of the repeated header
                if len(b.rows) > at and len(last.rows) > at and broken(last, b, at):
                    last.rows[-1] = b.rows[at] = [unwrap([x for x in pair if x]) for pair in zip(last.rows[-1], b.rows[at])]
                own = title
            b.text = b.text or own
            last, title = b, b.text
    return pages


def layout(pages):
    """pages: the layout.Page of every page of one document. Returns the blocks of each page."""
    drop_furniture(pages)
    blocks = []
    for p in pages:
        try:
            blocks.append(p.blocks())
        except Exception:  # a page that puzzles us is taken line by line; it must not cost the whole document
            blocks.append([Block("text", (min(s.x0 for s in l), min(s.y0 for s in l), max(s.x1 for s in l), max(s.y1 for s in l)), " ".join(s.text for s in l), l[0].size)
                           for segs in p.by_dir.values() for l in lines(segs)])
    rank_headings(blocks)
    return join_tables(blocks)


def readable_title(text):
    """A line that can stand as a title: a word of four letters or more, mostly letters/digits, no OCR debris (ux-1, ux-11: "$6doC ph.")."""
    seen = re.sub(r"\s", "", text)
    return bool(re.search(r"[^\W\d_]{4}", text)) and not re.search(r"[\^~|`]", text) and len(re.findall(r"[^\W_]", seen)) >= 0.6 * len(seen)


_TITLE_BOILERPLATE = re.compile(
    r"^(?:notice|abstract|general disclaimer|disclaimer|legal information|contents|table of contents)$",
    re.I,
)
_NUMBERED_LINE = re.compile(r"^\d+[.)]\s")


def shown_title(title, file):
    """The title as the library shows it: without leading dots and dashes (". Vol. 1 ADMINISTRATION"), and the file's name, made readable, when
    the title is not readable at all."""
    title = re.sub(r"[\x00-\x1f\x7f]+", "", title or "")
    title = re.sub(r"^[\W_]+(?=\w)", "", title).strip()
    if readable_title(title):
        return title
    stem = re.sub(r"[_\s]+", " ", pathlib.PurePath(file).stem).strip()
    return stem or title


def best_title(given, pages, stem):
    """The title in the file's metadata, unless it is missing or junk; then the largest line of the first page that has text."""
    clean = lambda t: " ".join(re.sub(r"[\x00-\x1f\x7f]+", "", t or "").split())
    given = re.sub(r"^microsoft (?:word|powerpoint|excel) ?- ?|(?: ?\[(?:read-only|compatibility mode)\])+$", "", clean(given), flags=re.I)
    junk = not given or "\ufffd" in given or given.casefold() == stem.casefold() or re.search(
        r"^(untitled|title|document\d*|microsoft|slide \d|print|scan|arxiv:)|\bscan to pdf\b|\.(docx?|pdf|indd|tex|qxd|pptx?|dvi)$|^[\d\W_]+$|^[A-Za-z0-9-]+_[A-Za-z0-9_-]+$",
        given,
        re.I,
    ) or len(given) < 4
    if not junk:
        return given
    for p in pages[:3]:
        first_head = next((b.text.strip() for b in p if b.kind == "heading" and b.text.strip()), "")
        if first_head.casefold() in ("general disclaimer", "disclaimer"):
            continue
        lines = [
            b for b in p
            if b.kind in ("heading", "text")
            and 4 <= len(b.text) <= 200
            and readable_title(b.text)
            and not b.text[0].islower()
            and not b.text.startswith("arXiv:")
            and not _NUMBERED_LINE.match(b.text)
            and not _TITLE_BOILERPLATE.match(b.text.strip())
        ]
        if lines:
            top = max(b.size for b in lines)
            if top < 1.15 * min(b.size for b in lines):
                pool = [b for b in lines if b.kind == "heading"] or lines
                best = clean(pool[0].text)
                if len(best) > 100:
                    return stem  # a plain page without a heading: that is its first paragraph, not a title
                return best
            return clean(next(b.text for b in lines if b.size >= 0.97 * top))
    return stem


def row_text(row):
    return "| " + " | ".join(c.replace("|", "/") for c in row) + " |"


def table_parts(b):
    """Pieces of a table, each with its caption and header row."""
    head = ([b.text] if b.text else []) + ([row_text(b.rows[0])] if b.header else [])
    room = max(300, LIMIT - sum(map(len, head)))
    out, part = [], []
    for r in map(row_text, b.rows[1:] if b.header else b.rows):
        if part and sum(map(len, part)) + len(r) > room:
            out.append("\n".join(head + part))
            part = []
        part.append(r)
    return out + (["\n".join(head + part)] if part or not out else [])


def cut(text):
    """A paragraph longer than LIMIT, cut at sentence ends."""
    out, part = [], ""
    for s in re.split(r"(?<=[.!?。！？;])\s*", text):
        while len(s) > LIMIT:
            out += [part] if part else []
            out, part, s = out + [s[:LIMIT]], "", s[LIMIT:]
        if part and len(part) + len(s) > TARGET:
            out.append(part)
            part = ""
        part += (" " if part else "") + s
    return out + ([part] if part else [])


def passages(pages, scans=()):
    """For each page: [(kind, section, text, box)]. A passage stays on one page and under one heading.

    pages: the blocks of each page, as a list or as {page number: blocks}. scans: numbers (or places in the list) of scanned pages. Headings are easily
    missed on those, and then the last one that was seen would stand over everything that follows. So there a heading goes over to the next page only."""
    path, out, seen = [], [], None
    for number, p in pages.items() if isinstance(pages, dict) else enumerate(pages):
        made, part, box, skip = [], [], None, set()
        if number in scans:
            path = [(99, path[-1][1])] if path and seen == number - 1 else []

        def close():
            nonlocal part, box
            if part:
                made.append(("text", " > ".join(t for _, t in path), "\n".join(part), box))
            part, box = [], None

        def put(text, b):
            nonlocal box
            if part and sum(map(len, part)) + len(text) > TARGET:
                tail = part[-1] if len(part[-1]) < 250 else ""  # a short last line often introduces what follows
                close()
                if tail:
                    part.append(tail)
                    box = b
            part.append(text)
            box = b if box is None else (min(box[0], b[0]), min(box[1], b[1]), max(box[2], b[2]), max(box[3], b[3]))
        for k, b in enumerate(p):
            if k in skip:
                continue
            if b.kind == "heading":
                close()
                while path and path[-1][0] >= b.level:
                    path.pop()
                path.append((b.level, b.text))
                seen = number
                follows = p[k + 1].kind if k + 1 < len(p) else None
                if follows in (None, "heading"):  # a heading with nothing under it on this page must still be found
                    made.append(("text", " > ".join(t for _, t in path), b.text, b.box))
            elif b.kind == "table":
                close()
                made += [("table", " > ".join(t for _, t in path), t, b.box) for t in table_parts(b)]
            elif b.kind == "figure":
                around = [p[j] for j in (k + 1, k - 1) if 0 <= j < len(p) and p[j].kind == "caption"]
                words = [around[0].text] if around else []
                made.append(("figure", " > ".join(t for _, t in path), "\n".join(words + ([b.text] if b.text else [])), b.box))
            elif b.kind == "caption" and k + 1 < len(p) and p[k + 1].kind == "table":
                continue  # already in the table's text
            else:
                for piece in cut(b.text) if len(b.text) > LIMIT else [b.text]:
                    put(piece, b.box)
        close()
        out.append(made)
    return out


def from_markdown(text):
    """Blocks from a page that a vision model wrote out as Markdown."""
    out, para = [], []

    def close():
        if para:
            out.append(Block("text", (0, 0, 0, 0), " ".join(para), 10))
            para.clear()
    ls = re.sub(r"!\[([^\]\n]*)\]\([^)\n]*\)", "", text.replace("**", "")).split("\n")  # a picture is kept as a picture, not as a link to nowhere
    for k, line in enumerate(ls):  # tables may be written without the bars at the sides
        if k and re.fullmatch(r"\s*:?-{2,}:?(?:\s*\|\s*:?-{2,}:?)+\s*", line):
            for j in range(k - 1, len(ls)):
                if "|" not in ls[j]:
                    break
                ls[j] = f"| {ls[j].strip()} |"
    for line in ls:
        s = line.strip()
        if s.startswith("|") and s.count("|") > 1:
            row = [c.strip().replace("<br>", " ") for c in s.strip("|").split("|")]
            if len(row) < 2:
                # A 1-column bordered cell (e.g. a poster or callout box) is plain text, not a fragmented 1-column table.
                if not all(re.fullmatch(r":?-*:?", c) for c in row) and row[0]:
                    para.append(row[0])
                continue
            close()
            if all(re.fullmatch(r":?-*:?", c) for c in row):
                if out and out[-1].kind == "table" and len(out[-1].rows) == 1:
                    out[-1].header = any(out[-1].rows[0])
            elif out and out[-1].kind == "table" and not out[-1].level:
                out[-1].rows.append(row)
            else:
                out.append(Block("table", (0, 0, 0, 0), rows=[row]))
            continue
        if out and out[-1].kind == "table":
            out[-1].level = 1  # closed: the next row starts a new table
        if not s or re.fullmatch(r"[-*_=]{3,}|```\w*", s):
            close()
        elif m := re.match(r"(#{1,6})\s+(.*)", s):
            close()
            out.append(Block("heading", (0, 0, 0, 0), m[2], 12, level=len(m[1])))
        elif ITEM.match(s + " "):
            close()
            out.append(Block("item", (0, 0, 0, 0), s, 10))
        else:
            para.append(s)
    close()
    return form(out)


def form(blocks):
    """The fields of a form, written as many small headings with a short line under each, become lines "label: value" under the heading above them."""
    out, k = [], 0
    field = lambda i: (i + 1 < len(blocks) and blocks[i].kind == "heading" and len(blocks[i].text) <= 45 and blocks[i + 1].kind == "text" and len(blocks[i + 1].text) <= 250
                       and (i + 2 == len(blocks) or blocks[i + 2].kind in ("heading", "table")))
    while k < len(blocks):
        end = k
        while field(end) and blocks[end].level == blocks[k].level:
            end += 2
        if end - k >= 8:
            out += [Block("text", (0, 0, 0, 0), f"{blocks[i].text.rstrip(': ')}: {blocks[i + 1].text}", 10) for i in range(k, end, 2)]
        else:
            end = k + 1
            out.append(blocks[k])
        k = end
    return out


def page_text(blocks):
    """The page as the chat model reads it."""
    out = []
    for b in blocks:
        if b.kind == "table":
            out.append("\n".join(map(row_text, b.rows)))
        elif b.kind == "figure":
            out.append(f"[picture{': ' + b.text if b.text else ''}]")
        else:
            out.append(("#" * min(b.level, 4) + " " if b.kind == "heading" else "") + b.text)
    return "\n\n".join(out)

