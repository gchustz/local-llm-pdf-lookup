"""From a quote to what has to be read with it: the whole clause or the table row with its headings, what it refers to, and how its terms are defined."""
import re

CLAUSE = 900    # characters of one paragraph
REFER = re.compile(r"\b(Sections?|Clauses?|Articles?|Paragraphs?|Para\.|§|Schedules?|Tables?|Appendix|Annex|Exhibit|Endorsement|Rules?|Steps?)\s*"
                   r"((?:[A-Z]{1,3}[-. ]?)?\d+(?:[.-]\d+)*|[A-Z]\b)")
ITEM = re.compile(r"(?:[-•*▪◦–]|\(?[a-z0-9]{1,3}[.)])\s")


def words(text):
    text = text.casefold().replace("−", "-").replace("–", "-").replace("—", "-").replace("’", "'")
    return re.findall(r"[^\W_]+(?:[.,][0-9]+)*", text)


def split(text):
    """The blocks of a page's text: headings, paragraphs, list items, and tables as one block each."""
    return [b for b in text.split("\n\n") if b.strip()]


def is_table(block):
    return block.lstrip().startswith("|")


def overlap(quote, block):
    """How much of the quote stands in this block, and whether it stands there word for word."""
    there = words(block)
    if not quote or not there:
        return 0, False
    have = set(there)
    return sum(w in have for w in quote) / len(quote), f" {' '.join(quote)} " in f" {' '.join(there)} "


def around(block, quote, room=CLAUSE):
    """A long paragraph cut down to whole sentences round the quote."""
    if len(block) <= room:
        return block
    parts = re.split(r"(?<=[.;:!?])\s+(?=[A-Z0-9(\"“•-])", block)
    share = [sum(w in set(words(p)) for w in set(quote)) for p in parts]
    first = last = max(range(len(parts)), key=lambda k: share[k])
    while True:
        more = [k for k in (first - 1, last + 1) if 0 <= k < len(parts)]
        more = [k for k in more if sum(map(len, parts[min(first, k):max(last, k) + 1])) <= room]
        if not more:
            break
        k = max(more, key=lambda k: (share[k], k))
        first, last = min(first, k), max(last, k)
    return ("... " if first else "") + " ".join(parts[first:last + 1]) + (" ..." if last < len(parts) - 1 else "")


def rows_for(block, quote):
    """The heading row of a table, the rows that the quote comes from, and the name of their group of rows."""
    rows = block.strip().split("\n")
    if len(rows) < 3:
        return block.strip()
    cells = lambda r: [c.strip() for c in r.strip().strip("|").split("|")]
    share = [overlap(quote, r)[0] for r in rows]
    best = max(share[1:])
    exact = [k for k in range(1, len(rows)) if overlap(quote, rows[k])[1]]
    picked = exact or [k for k in range(1, len(rows)) if share[k] >= max(0.4, 0.75 * best)]
    if not picked or len(rows) <= 6:
        picked = list(range(1, len(rows)))
    keep = {0}
    for k in picked:
        keep.add(k)
        for up in range(k - 1, 0, -1):
            c = cells(rows[up])
            if len(c) > 1 and c[0] and not any(c[1:]):
                keep.add(up)  # "Non-current liabilities" over its rows
                break
    return "\n".join(rows[k] for k in sorted(keep))


def blocks_for(text, quote):
    """Numbers of the blocks that a quote was taken from. A quote put together from several places gives each of them."""
    blocks, quote = split(text), words(quote)
    found = [k for k, b in enumerate(blocks) if overlap(quote, b)[1]]
    if found:
        return blocks, found[:2]
    share = [overlap(quote, b)[0] for b in blocks]
    order = sorted(range(len(blocks)), key=lambda k: -share[k])
    left, out = set(quote), []
    for k in order[:4]:
        new = left & set(words(blocks[k]))
        if len(new) >= max(2, 0.25 * len(set(quote))):
            out.append(k)
            left -= new
    return blocks, sorted(out)


def blocks_of(text, passage):
    """The blocks of a page that a passage of the index was made of: {number: its text}. Each line of a passage is a block, a row of one, or a piece of a very long one."""
    blocks, lines = split(text), [" ".join(words(l)) for l in passage.split("\n")]
    lines = [l for l in lines if l]
    found = {}
    for k, b in enumerate(blocks):
        if is_table(b):
            rows = b.strip().split("\n")
            own = [" ".join(words(r)) for r in rows]
            hit = [j for j, o in enumerate(own) if o and o in lines]
            if len([j for j in hit if j]) or len(rows) < 3 and hit:
                found[k] = "\n".join(rows[j] for j in range(len(rows)) if j in hit or j == 0 or not own[j] and j == 1)
        else:
            own = " ".join(words(b))
            if own in lines:
                found[k] = b
            elif len(own) > 900 and any(len(l) > 60 and l in own for l in lines):
                found[k] = around(b, words(passage), max(1600, len(passage)))
    runs = []
    for k in found:  # the same words may stand elsewhere on the page: the passage is where most of it stands together
        if runs and k - runs[-1][-1] <= 3:
            runs[-1].append(k)
        else:
            runs.append([k])
    best = max(runs, key=lambda r: sum(len(found[k]) for k in r), default=[])
    return blocks, {k: found[k] for k in best}


def widened(blocks, at, room):
    """The blocks before and after that stand under the same heading, as many as fit."""
    at = dict(at)
    first, last = start, end = min(at), max(at)
    while room > 0:
        near = [k for k in (last + 1, first - 1) if 0 <= k < len(blocks) and not blocks[k].startswith("#") and len(blocks[k]) <= room]
        if blocks[first].startswith("#"):
            near = [k for k in near if k > last]
        if not near:
            break
        k = near[0] if len(near) == 1 or last - end <= start - first else near[1]  # first what follows, then in turns
        at[k] = blocks[k]
        room -= len(blocks[k])
        first, last = min(first, k), max(last, k)
    return at


def with_context(blocks, k, quote):
    """A block with what it can't be understood without: the caption over a table, the lead over a list item, the items under a lead."""
    b, quote = blocks[k], words(quote)
    before = blocks[k - 1] if k else ""
    if is_table(b):
        caption = before if before and not is_table(before) and len(before) < 250 else ""
        after = blocks[k + 1] if k + 1 < len(blocks) else ""
        note = after if re.match(r"(?:[*†‡¹²³a-d]\s?|Note|Abbreviation|Key|Source|All (?:figures|values|amounts))", after) and len(after) < 400 else ""
        return "\n".join(x for x in (caption, rows_for(b, quote), note) if x)
    if b.startswith("#"):  # a heading was quoted: what stands under it is meant
        under = []
        for n in blocks[k + 1:k + 4]:
            if n.startswith("#") or sum(map(len, under)) > CLAUSE:
                break
            under.append(rows_for(n, quote) if is_table(n) else around(n, quote))
        return "\n".join([b.lstrip("# ")] + under)
    short = lambda t: len(t) < 90 and not is_table(t) and not t.startswith("#") and not t.rstrip().endswith((".", "!", "?"))
    if short(b) and not ITEM.match(b) and not b.rstrip().endswith(":"):  # a label or a value of a form: the other one stands next to it
        first = k - 1 if k and short(blocks[k - 1]) else k
        last = next((n for n in range(k, min(len(blocks), k + 3)) if n + 1 == len(blocks) or not short(blocks[n + 1])), min(len(blocks) - 1, k + 2))
        return "\n".join(blocks[first:last + 1])
    out = [around(b, quote)]
    if ITEM.match(b):
        for up in range(k - 1, max(-1, k - 12), -1):
            if not ITEM.match(blocks[up]):
                if blocks[up].rstrip().endswith((":", "—", "-")) and not is_table(blocks[up]):
                    out.insert(0, around(blocks[up], quote, 350))
                break
    elif b.rstrip().endswith(":"):
        for n in blocks[k + 1:k + 9]:
            if not ITEM.match(n) or sum(map(len, out)) > 1.5 * CLAUSE:
                break
            out.append(n)
    return "\n".join(out)


CAPTION = re.compile(r"(?:Fig(?:ure|\.)?|Table|Chart|Plate|Map|Exhibit)\s*[A-Z]?\d", re.I)
WHOSE = re.compile(r"(?:Patient|Client|Customer|Account|Policy|Member|Employee|Student|Vehicle|Property|Invoice|Order)\b[^.:\n]{0,20}:\s*\S")


def title_like(block):
    """A line that could be a title: scans have no marked headings, and the name of the patient or the amendment stands in one."""
    b = block.strip()
    return (8 < len(b) < 140 and "\n" not in b and " \u00b7 " not in b and not is_table(b) and not ITEM.match(b) and not CAPTION.match(b)
            and b[0].isupper() | b[0].isdigit() and b[-1] not in ".;,:!?" and len(words(b)) > 1)


def names_it(block):
    """The title if it says whom or what the pages after it are about: in capitals, with a code or number, or as the first line of a form."""
    b = " ".join(block.split())
    if WHOSE.match(b):
        return b[:90].rpartition(" ")[0] if len(b) > 90 else b
    if title_like(block) and (sum(c.isupper() for c in b) > 0.8 * sum(c.isalpha() for c in b) and len(words(b)) > 2 or re.search(r"\b[A-Z]{1,5}-?\d{2,}\b|\bNo\. ?\d", b)):
        return b
    return ""


def titles(db, doc, page, blocks, k):
    """Titles that a block on a page without marked headings stands under: the last one that names its subject, on this page or the pages before, and the nearest."""
    if any(b.startswith("#") for b in blocks):
        return ""
    whole = set(words(db.execute("SELECT title FROM docs WHERE id = ?", (doc,)).fetchone()[0]))
    new = lambda b: len(set(words(b)) - whole) > 1  # not the document's own title, which stands at the head or foot of many pages
    near = next((b.strip() for b in reversed(blocks[:k]) if title_like(b) and new(b)), "")
    subject = next((t for b in reversed(blocks[:k]) if new(b) and (t := names_it(b))), "")
    for before in range(page - 1, max(0, page - 4), -1) if not subject else ():
        row = db.execute("SELECT text FROM pages WHERE doc = ? AND page = ?", (doc, before)).fetchone()
        if t := next((t for b in reversed(split(row[0]) if row else []) if new(b) and (t := names_it(b))), ""):
            subject = f"page {before}: {t}"
            break
    return " > ".join(dict.fromkeys(t for t in (subject, near) if t))


def section_of(db, doc, page, block):
    """The headings over a block, without the title of the document."""
    want = words(block)[:12]
    for section, text in db.execute("SELECT section, text FROM passages WHERE doc = ? AND page = ? AND kind IN ('text', 'table')", (doc, page)):
        if " ".join(want) in " ".join(words(text)):
            return " > ".join(section.split(" > ")[1:][-2:]) if " > " in section else section
    return ""


def referred(db, doc, text, known, question="", most=3):
    """What the quoted text refers to in the same document: [(page, name, text)], for references that lead to one clear place."""
    out, seen = [], set()
    own = set(re.findall(r"(?m)(?:^|\) )(?:(?:ARTICLE|Article|Section) )?(\d+(?:\.\d+)*)(?=[.):]?\s)", text))  # numbers of the clauses that are here already
    for m in REFER.finditer(text):
        word, number = m[1].rstrip("s.").casefold(), m[2].strip()
        if (word, number) in seen or len(out) >= most:
            continue
        seen.add((word, number))
        if word not in ("schedule", "table", "appendix", "annex", "exhibit", "endorsement") and any(o == number or o.startswith(number + ".") for o in own):
            continue
        if word in ("schedule", "table", "appendix", "annex", "exhibit", "endorsement"):
            start = re.compile(rf"\W*{word}\s*{re.escape(number)}(?![\w.-]*\d)", re.I)
        else:
            start = re.compile(rf"\W*(?:(?:section|clause|article|paragraph|rule|step|§)\s*)?{re.escape(number)}(?:[.):]|\s|$)(?!\d)", re.I)
            heads = {s for (s,) in db.execute("SELECT DISTINCT section FROM passages WHERE doc = ?", (doc,)) if start.match(s.rpartition(" > ")[2])}
            if "." not in number:
                if len(heads) == 1:  # a whole section (not one of the paragraphs 4 of every chapter): its parts that fit the question best
                    under = heads.pop()
                    parts = db.execute("SELECT page, text FROM passages WHERE doc = ? AND kind IN ('text', 'table') AND (section = ? OR section LIKE ? || ' > %') ORDER BY id", (doc, under, under)).fetchall()
                    want = {w for w in words(question) if len(w) > 3}
                    parts = [p for p in parts if not any(" ".join(words(p[1])[:10]) in old for old in known)]
                    for page, body in sorted(parts, key=lambda p: -len(want & set(words(p[1]))))[:2]:
                        if len(want & set(words(body))) > 0 or len(parts) < 3:
                            out.append((page, f"{m[1].rstrip('s')} {number}", around(body, words(question), 500) if "\n|" not in body else body[:900]))
                continue
        for k, (page, section, body) in enumerate(every := db.execute("SELECT page, section, text FROM passages WHERE doc = ? AND kind IN ('text', 'table') ORDER BY id", (doc,)).fetchall()):
            head = section.rpartition(" > ")[2]
            if start.match(body) and (word in ("table", "endorsement") or "." in number or len(body) > 40):
                found = next((b for b in body.split("\n") if start.match(b)), body)
                body = body if body.startswith("|") or word == "table" else found if len(found) > 60 else body
            elif not start.match(head):
                continue
            if len(body) < 120 and k + 1 < len(every):  # a heading or a caption: what stands under it is meant
                body += "\n" + every[k + 1][2]
            if not any(" ".join(words(body)[:10]) in old for old in known):
                out.append((page, f"{m[1].rstrip('s')} {number}", around(body, words(text), 700) if "\n|" not in body else body[:900]))
            break
    return out


def defined(db, doc, text, question, most=2):
    """Definitions in the same document of terms that the quoted text or the question uses: [(page, text)]."""
    out = []
    for page, body in db.execute("SELECT page, text FROM passages WHERE doc = ? AND kind = 'text' AND (text LIKE '%” means%' OR text LIKE '%\" means%' OR text LIKE '%” has the meaning%') ORDER BY id", (doc,)):
        for line in body.split("\n"):
            for m in re.finditer(r"[“\"]([^”\"]{3,40})[”\"] (?:means|has the meaning)", line):
                if (m[1].casefold() in question.casefold() or " " in m[1] and m[1] in text) and line not in [x for _, x in out] and len(out) < most:
                    out.append((page, around(line, words(m[0]), 500)))
    return out


SIBLING = 2  # 1+: each page that is shown also shows its best sentence not yet shown, when that holds at least this many of the question's
#  words (by their first five letters), with what stands round it. g23: in 3 of 35 low common answers the fact was the end of a passage that
#  didn't rank, on a page shown through a weaker one (academic-29, education-28).
SIBLING_ROOM = 500
SIBLING_ALL = 1500  # characters for all of them together, outside the room: g25 gave them none of their own, and in 17 prompts they pushed
#  29 page groups out (academic-22 lost the page with the answer); only 11 % of them were cited, many bare headings
SIBLING_MIN = 80    # a sentence shorter than that (a heading, a label) is not shown on its own


def sibling(db, sources, pages, question):
    """{page number: (block, text)}: the best sentence on each shown page that isn't shown yet."""
    from .search import STOP
    want = {w[:5] for w in words(question) if len(w) > 2 and w not in STOP}
    found = {}
    if len(want) < SIBLING:
        return found
    stems = lambda t: {w[:5] for w in words(t)} & want
    for n, have in pages.items():
        doc, page = sources.pages[n - 1]
        text = db.execute("SELECT text FROM pages WHERE doc = ? AND page = ?", (doc, page)).fetchone()[0]
        blocks = split(text)
        shown = " ".join(" ".join(words(t)) for _, t in have)
        best = (SIBLING - 1, None, None)
        for k, b in enumerate(blocks):
            if k in [x for x, _ in have] or is_table(b) or b.lstrip().startswith("#"):
                continue
            for part in re.split(r"(?<=[.;:!?])\s+|\n+", b):
                got = len(stems(part))
                if got > best[0] and len(part) >= SIBLING_MIN and " ".join(words(part)) not in shown:
                    best = (got, k, part)
        if best[1] is not None:
            k = best[1]
            under = section_of(db, doc, page, blocks[k]) or titles(db, doc, page, blocks, k)
            found[n] = (k, (f"({under}) " if under else "") + around(blocks[k], words(best[2]), SIBLING_ROOM))
    return found


ACROSS = 1  # 1: a sentence that runs over the foot of a page is completed from the next page, and one that a page opens with from the page before
#  (g26 education-01: "every height is measured from chart datum, which is taken as Lowest"; 14 pages in 100 of the test libraries end like that)
ACROSS_MOST = 300


def broken(above, below):
    """(the start of a sentence that the last block of a page leaves open, its rest in the first block of the next page), or None."""
    above, below = above.strip(), below.strip()
    if not above or not below or is_table(above) or is_table(below) or re.match(r"[#\[]", above) or re.match(r"[#\[\-•*|(]", below):
        return None
    if re.search(r"(?:[.!?:;…][\"'”’)\]*]*|\])$", above):
        return None
    start, rest = re.split(r"(?<=[.!?:;])\s+|\n+", above)[-1], re.split(r"(?<=[.!?;])\s+(?=[A-Z0-9(\"“])|\n+", below)[0]
    if len(start.split()) < 4 or not below[0].islower() and (len(start.split()) < 8 or len(rest.split()) < 3 or ":" in rest[:60]):  # a form's last label and the next page's title
        return None
    return start[-ACROSS_MOST:], rest[:ACROSS_MOST]


def across(db, doc, page, blocks, said):
    """The text of a page that is shown, with the sentences completed that the page's two edges cut."""
    if not blocks:
        return said
    beside = lambda p: split((db.execute("SELECT text FROM pages WHERE doc = ? AND page = ?", (doc, p)).fetchone() or ("",))[0] or "")  # noqa: E731
    foot, head = blocks[-1].strip(), blocks[0].strip()
    if foot[-40:] in said and (after := beside(page + 1)) and (cut := broken(foot, after[0])):
        at = said.rfind(foot[-40:]) + len(foot[-40:])
        said = f"{said[:at]} {cut[1]} (the end of this sentence is on page {page + 1}){said[at:]}"
    if head[:40] in said and (before := beside(page - 1)) and (cut := broken(before[-1], head)):
        at = said.find(head[:40])
        said = f"{said[:at]}(from the foot of page {page - 1}: {cut[0]}) {said[at:]}"
    return said


def pack(sources, quotes, question, room=9000, wide=0):
    """Everything that the quotes stand for, grouped by page in the order of the quotes: the only text that the answer is written from.

    quotes: [(number of the page, words from it, "passage" or "picture" if they are a whole passage or the description of a picture)]. wide: characters to add round each passage."""
    db, pages, order = sources.store.db, {}, []
    for n, quote, kind in quotes:
        doc, page = sources.pages[n - 1]
        if n not in pages:
            order.append(n)
            pages[n] = []
        text = db.execute("SELECT text FROM pages WHERE doc = ? AND page = ?", (doc, page)).fetchone()[0]
        if kind == "picture":  # its description; much of that may stand in the text around it too, which doesn't replace it
            shown = f"[picture: {quote[:2000]}]"
            if shown not in [t for _, t in pages[n]]:
                pages[n].append((-1 - len(pages[n]), shown))
            continue
        if kind == "passage" and (found := blocks_of(text, quote))[1]:
            blocks, at = found
            lead = min(at)
            under = section_of(db, doc, page, blocks[lead]) or titles(db, doc, page, blocks, lead)
            if lead and (ITEM.match(blocks[lead]) and blocks[lead - 1].rstrip().endswith(":") or is_table(blocks[lead]) and not is_table(blocks[lead - 1]) and len(blocks[lead - 1]) < 250):
                at = {lead - 1: blocks[lead - 1], **at}  # what introduces the list, the caption of the table
            top = quote.split("\n")[0]
            if "\n|" in quote and not is_table(top) and " ".join(words(top)) not in " ".join(words(text)):
                under = " > ".join(x for x in (under, f"{top}, continued") if x)  # the caption stands on an earlier page
            for k, t in sorted((widened(blocks, at, wide) if wide else at).items()):
                old = next((i for i, (x, _) in enumerate(pages[n]) if x == k), None)
                if old is None:
                    pages[n].append((k, (f"({under}) " if under and k == min(at) else "") + t))
                elif is_table(t):
                    have = pages[n][old][1]
                    pages[n][old] = k, "\n".join([have, *(r for r in t.split("\n")[1:] if r not in have)])
            continue
        blocks, at = blocks_for(text, quote)
        for k in at:
            if k not in [x for x, _ in pages[n]]:
                under = section_of(db, doc, page, blocks[k]) or titles(db, doc, page, blocks, k)
                pages[n].append((k, (f"({under}) " if under else "") + with_context(blocks, k, quote)))
            elif is_table(blocks[k]):  # another row of the same table
                old = next(i for i, (x, _) in enumerate(pages[n]) if x == k)
                have = pages[n][old][1]
                more = [r for r in rows_for(blocks[k], words(quote)).split("\n")[1:] if r not in have]
                pages[n][old] = k, "\n".join([have, *more])
        if not at:  # words in a picture
            shown = [t for (t,) in db.execute("SELECT text FROM passages WHERE doc = ? AND page = ? AND kind = 'figure'", (doc, page)) if overlap(words(quote), t)[0] > 0.6]
            if shown and -1 not in [k for k, _ in pages[n]]:
                pages[n].append((-1, f"[picture: {shown[0][:1200]}]"))
    extra = sibling(db, sources, pages, question) if SIBLING else {}
    out, used, spare = [], 0, SIBLING_ALL
    said = {}
    for n in order:
        parts = [t for _, t in sorted(pages[n])]
        bare = [re.sub(r"^\([^\n]*?\) ", "", t) for t in parts]
        said[n] = "\n".join(t for k, t in enumerate(parts) if not any(bare[k] in b and (len(b) > len(bare[k]) or i < k) for i, b in enumerate(bare) if i != k))
    for n in order:
        doc, page = sources.pages[n - 1]
        text = db.execute("SELECT text FROM pages WHERE doc = ? AND page = ?", (doc, page)).fetchone()[0]
        blocks = split(text)
        sources.part(n, text, [max(0, text.find(blocks[k][:80])) for k, _ in pages[n] if 0 <= k < len(blocks)])
        if ACROSS:
            said[n] = across(db, doc, page, blocks, said[n])
        if said[n] and used < room:
            out.append(f"[{n}] {sources.name(n)}\n{said[n]}")
            used += len(out[-1])
            if n in extra and len(extra[n][1]) <= spare and extra[n][1] not in said[n]:  # its own allowance: never pushes a page out
                out[-1] += "\n" + extra[n][1]
                spare -= len(extra[n][1])
    known = [" ".join(words(t)) for t in said.values()]
    for n in order[:4]:
        doc = sources.pages[n - 1][0]
        for page, name, text in referred(db, doc, said[n], known, question):
            if used < room:
                m = sources.number(doc, page)
                out.append(f"[{m}] {sources.name(m)} - {name}, which [{n}] refers to\n{text}")
                known.append(" ".join(words(text)))
                used += len(out[-1])
    for doc in dict.fromkeys(sources.pages[n - 1][0] for n in order[:4]):
        here = "\n".join(said[n] for n in order if sources.pages[n - 1][0] == doc)
        for page, text in defined(db, doc, here, question):
            if used < room and not any(" ".join(words(text)[:10]) in k for k in known):
                m = sources.number(doc, page)
                out.append(f"[{m}] {sources.name(m)} - definition\n{text}")
                used += len(out[-1])
    return "\n\n".join(out)
