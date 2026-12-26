"""Where on a page something stands: from the sentence of an answer to the part that it was written from, and from that part to the printed lines."""
import difflib
import re

from .evidence import is_table, split, words
from .search import STOP

NUMBER = re.compile(r"\d")
YEAR = re.compile(r"(?:1[6-9]|20)\d\d")
DAY_MONTH = re.compile(r"\b\d{1,2}(?:st|nd|rd|th)?\s+(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\b|"
                       r"\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+\d{1,2}(?:st|nd|rd|th)?\b", re.I)
ISO_DATE = re.compile(r"\b(?:1[6-9]|20)\d\d-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])\b")
MONTHS_SHORT = ("", "jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
QTY_1D = re.compile(
    r"(?:(?<![\w/])[+\-−±£$€]\s*(\d)(?![\d.,])\s*(%|‰|percent|per\s+cent)?|"
    r"(?<!\d)(\d)(?![\d.,])\s*(%|‰|percent|per\s+cent|°[CF]|mg/L|mmol/L|mg|kg|g|mL|ml|cm|mm|km|ft|hrs?|h|mins?|min|days?|weeks?|months?|years?|yrs?|bpm|N·m|Nm|kW|bar|psi)\b)",
    re.I,
)
UNIT_NORM = {"percent": "%", "per cent": "%", "hr": "h", "hrs": "h", "mins": "min", "day": "d", "days": "d",
             "week": "wk", "weeks": "wk", "month": "mo", "months": "mo", "year": "yr", "years": "yr", "yrs": "yr", "n·m": "nm"}
BULLET = re.compile(r"^\s*(?:[•·▪◦‣*–-]|\(?[a-z0-9]\)|\d+\.)\s+(?=\S)")
LEAD_NOISE = re.compile(r"^\s*[.!?;:,\s]*(?:Also in your documents:\s*)?", re.I)
LOCATE_LEAD = re.compile(r'^(?:\s*(?:In\s+)?(?:"[^"\n]{3,200}"|[-*•]\s+(?:"[^"\n]{3,200}"|[^:\n]{3,200}?))\s*(?:\([^)\n]{3,60}\))?(?:,\s*pages?\s+\d+(?:(?:\s*,\s*|\s+and\s+)\d+)*)?(?:\s*\(parts dated[^)]*\))?\s*:\s*)', re.I | re.M)
CITE_DATE = re.compile(r"\(\s*(?:\d{1,2}\s+)?(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{4}\s*\)", re.I)


def clean_claim(claim):
    """Strip injected document/date/page prefixes (LOCATE, Also bullets) and markers so metadata words and page numbers do not pollute quote matching."""
    text = LEAD_NOISE.sub("", re.sub(r"\[\d+\]", " ", claim))
    stripped = CITE_DATE.sub(" ", LOCATE_LEAD.sub("", text)).strip()
    return stripped if len(words(stripped)) >= 3 else text


def num_keys(text):
    """Normalized numeric values and codes in text: multi-digit non-year, non-date numbers (stripping commas and unit suffixes like 404k -> 404),
    alphanumeric codes, and signed or unit-qualified 1-digit quantities (-3%, 2 kg, 5 bar) tagged so they do not collide with bare section numbers."""
    clean = DAY_MONTH.sub(" ", re.sub(r"\[\d+\]", " ", text))
    out = set()
    for m in QTY_1D.finditer(clean):
        d = m[1] or m[3]
        u = " ".join((m[2] or m[4] or "").lower().split())
        u = UNIT_NORM.get(u, u)
        out.add(f"q:{d}:{u}" if u else f"q:{d}:s")
    for w in words(clean):
        if not NUMBER.search(w) or len(w) == 1:
            continue
        if YEAR.fullmatch(w):
            continue
        out.add(w)
        # Strip commas (1,415 -> 1415) and trailing metric/scale unit suffix on a number (404k -> 404, 150k -> 150, 15g -> 15)
        stripped = re.sub(r",", "", w)
        if m := re.fullmatch(r"(\d+(?:\.\d+)?)(?:k|m|g|mg|kg|ml|l|cm|mm|km|h|hr|hrs|min|s|w|kw|v|a|hz|nm|bpm)", stripped, re.I):
            core = m[1]
            if len(core) > 1 and not YEAR.fullmatch(core):
                out.add(core)
        elif stripped != w and not YEAR.fullmatch(stripped):
            out.add(stripped)
        if (m := re.fullmatch(r"(\d{2,})\.0+", stripped)) and not YEAR.fullmatch(m[1]):
            out.add(m[1])
    return out


def quantities(claim):
    """Non-year concrete numbers and codes stated by a claim (after stripping citation/header metadata)."""
    return num_keys(clean_claim(claim))


NOT_GIVEN = re.compile(r"\bno(?:\s+[\w-]+){1,3}?\s+(?:is|are)\s+(?:given|named|stated|set|listed|specified|provided)\b|\b(?:gives?|names?|states?|says?|shows?|lists?|mentions?)\s+no\s+\w+|\b(?:does|do)(?:\s+not|n't)\s+(?:give|name|state|say|show|list|mention|specify)\s+(?:a|an|the|any)?\s*\w+", re.I)


DOC_WORD = r"(?:document|documents|page|pages|source|sources|text|table|section|record|records|file|report|form|notes?|leaflets?|booklets?|brochures?|manuals?|guides?|handbooks?|labels?|sheets?|instructions|papers|notices?|letters?)"
ABSENT = re.compile(
    rf"\b{DOC_WORD}\s*,?\s+(?:also\s+)?(?:has|have|lacks?|provides?|includes?|contains?)\s+no\s+\w+"
    rf"|\b{DOC_WORD}\s*,?\s+(?:also\s+)?lacks?\s+(?:a|an|the|any)\s+\w+"
    rf"|\b{DOC_WORD}\s*,?\s+(?:also\s+)?(?:does|do)(?:\s+not|n't)\s+(?:provide|include|contain|specify|list)\s+(?:a|an|the|any)?\s*\w+"
    r"|\A[\W_]*(?:does|do)(?:\s+not|n't)\s+(?:provide|give|state|specify|list|include|contain)\s+(?:a|an|the|any)?\s*\w+"
    r"|\b(?:is|are)\s+not\s+(?:given|stated|specified|listed|named|mentioned)(?=\s*(?:[.,;:!?\[]|$)|\s+(?:in|on|there|here|anywhere)\b)",
    re.I,
)


def not_given(claim):
    """A sentence that only says a page does not give something ("Residential Lease" (12 Aug 2024), page 5, gives no number for this [1]): its words
    without the document's name, date and page and without the thing that is not given, else None. Such a sentence restates no part of the page, and
    the word it says is missing must not choose one (ux-9 tenant: "number" marked the paragraph about a repair request number, not clause 9.3)."""
    pieces = [p for p in re.split(r"(?<=[.!?])\s+(?=[A-Z\"“(*•-])|\n+", claim) if len(words(re.sub(r"\[\d+\]", " ", p))) > 1]
    claim = pieces[-1] if pieces else claim
    text = re.sub(r"\[\d+\]", " ", claim)
    text = re.sub(r"\bpages?\s+\d+", " ", CITE_DATE.sub(" ", re.sub(r'"[^"\n]{3,200}"', " ", text)), flags=re.I)
    named = re.sub(r"\[\d+\]", " ", claim)
    named = re.sub(r"\bpages?\s+\d+", " the page ", CITE_DATE.sub(" ", re.sub(r'"[^"\n]{3,200}"', " the document ", named)), flags=re.I)
    if not (NOT_GIVEN.search(text) or ABSENT.search(named)) or re.search(r"\b(?:but|however|instead|although|only)\b|;", text, re.I) or num_keys(text):
        return None  # it also says what the page does give
    return ABSENT.sub(" ", NOT_GIVEN.sub(" ", text))


def keys(claim):
    """The words of a claim that say by themselves where it comes from: its amounts, dates and codes."""
    return sorted({w for w in words(re.sub(r"\[\d+\]", " ", claim)) if NUMBER.search(w)})


def holding(runs, boxes, wanted):
    """Of the boxes found for a part, those of the printed runs that hold one of the claim's amounts or codes: the line to point at."""
    wanted = [w for w in wanted if len(w) > 1]  # a digit alone chooses the wrong line (ux-10, historian: the "2" of "Mill No. 2" had gone to the line after the name)
    if not wanted:
        return []
    said = {}
    for b, t in runs:  # on a scan several lines can have been given one place
        said.setdefault(tuple(b), set()).update(words(t))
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


FIRST = 2  # the weight a sentence shares with a part before that part is shown as what it restates; one plain word was enough before ("response": a
#  passage on another site's profile was quoted under the first study's result, ux-10 researcher)


def named_row(part, said):
    row = words(part) if part.lstrip().startswith("|") else []
    if not (2 <= len(row) <= 4 and any(map(NUMBER.search, row)) and not all(map(NUMBER.search, row))):
        return False
    return bool(re.search(" " + r"(?: \S+){0,2} ".join(map(re.escape, row)) + " ", said))


MONTH_WORD = re.compile(r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)", re.I)
YEAR_WORD = re.compile(r"(?:1[6-9]|20)\d\d")


def told_by(claim, text, shown=(), most=8):
    """The parts of a page that a sentence restates, best first. shown: the descriptions of its pictures."""
    claim = clean_claim(claim)
    stem = lambda w: w if NUMBER.search(w) else w[:3] if MONTH_WORD.fullmatch(w) else w[:5]
    worth = lambda w: 1 if not NUMBER.search(w) or len(w) == 1 or YEAR_WORD.fullmatch(w) else 3 if len(w) < 5 else 4  # an amount or a code says by itself where it comes from
    weighed = lambda t: {stem(w): worth(w) for w in words(t) if len(w) > 1 and w not in STOP or NUMBER.search(w)} | {q: 4 for q in num_keys(t)}
    toks = lambda p: {stem(w) for w in words(p)} | num_keys(p)
    options = [(p, toks(p), 0.5 if names else 1) for p, names in parts_of(text)] + [(p, toks(p), 0.8) for p in shown if p]
    same = lambda want, o: sum(v for w, v in want.items() if w in o[1])
    gain = lambda want, o: o[2] * same(want, o) / (6 + len(o[1])) ** 0.25  # a short part that says it is better than a long one
    left, out = weighed(claim), []
    claim_q = num_keys(claim)
    hits = lambda o: sum(1 for q in claim_q if q in left and q in o[1])
    while options and len(out) < most:
        best = max(options, key=lambda o: (hits(o), gain(left, o)))
        if best in out or same(left, best) < (FIRST if not out else 4):
            break
        out.append(best)
        left = {w: v for w, v in left.items() if w not in best[1]}
    for clause in re.split(r"[;,.]\s+|\s(?:and|but|or|while|whereas)\s", claim):  # a list restates several rows, which share words
        want = weighed(clause)
        if out and sum(want.values()) >= 3 and len(out) < most:
            best = max(options, key=lambda o: gain(want, o))
            if same(want, best) >= max(3, 0.6 * sum(want.values())) and same(want, best) > max(same(want, o) for o in out):
                out.append(best)
    said = " " + " ".join(words(claim)) + " "
    for o in options:  # a short row that the sentence names word for word, as "CR 8": too few words to win above (ux-8 game master: [1] marked AC and HP, not CR)
        if out and len(out) < most and o not in out and o[0].startswith("|") and o[2] == 1 and named_row(o[0], said):
            out.append(o)
    return [o[0] for o in out]


def date_keys(text):
    """Normalized day+month dates (e.g. '15 February' or '2024-02-15' -> 'd:15:feb') so dates in claims match headings and text without colliding with bare day numbers."""
    clean = re.sub(r"\[\d+\]", " ", text)
    out = set()
    for m in DAY_MONTH.finditer(clean):
        toks = re.findall(r"\d+|[a-z]{3}", m[0].lower())
        day = next((t.lstrip("0") or "0" for t in toks if t.isdigit()), "")
        mon = next((t for t in toks if t in MONTHS_SHORT), "")
        if day and mon:
            out.add(f"d:{day}:{mon}")
    for m in ISO_DATE.finditer(clean):
        out.add(f"d:{int(m[2])}:{MONTHS_SHORT[int(m[1])]}")
    return out


def quote_worth(claim, quote):
    """Overlap score between a claim and a rendered quote, weighting multi-digit numbers and stated quantities."""
    clean = clean_claim(claim)
    stem = lambda t: {w if NUMBER.search(w) else w[:5] for w in words(re.sub(r"\[\d+\]", " ", t)) if w not in STOP}
    want = stem(clean)
    values = num_keys(clean)
    return sum(3 if NUMBER.search(w) and len(w) > 1 else 1 for w in want & stem(quote)) + 3 * len(values & num_keys(quote))


def headers_of(text):
    """The first (column-name) row of each table block on a page."""
    return {block.split("\n")[0] for block in split(text) if is_table(block)}


NAME_RUN = re.compile(r"[A-Z][\w'’-]+(?:\s+(?:&|and|of)\s+[A-Z][\w'’-]+|\s+[A-Z][\w'’-]+)+")


def quoted(claim, parts, text, most=3, room=330, title=""):
    """The parts of a page that an answer took something from, word for word, short enough to be read below it. Table rows come with their column names."""
    names, header = {}, headers_of(text)
    for block in split(text):
        if is_table(block):
            rows = [[c.strip() for c in r.strip().strip("|").split("|")] for r in block.split("\n") if r.strip() and not re.fullmatch(r"[|\s:-]+", r)]
            for line in block.split("\n"):
                names[line] = rows[0] if len(rows) > 1 and not line.startswith(block.split("\n")[0]) else []
    claim = clean_claim(claim)
    stem = lambda t: {w if NUMBER.search(w) else w[:5] for w in words(re.sub(r"\[\d+\]", " ", t)) if w not in STOP}
    want = stem(claim)
    values = num_keys(claim)
    dates = date_keys(claim)
    said = " " + " ".join(words(claim)) + " "
    short = lambda p: named_row(p, said)
    need_keys = lambda t: num_keys(t) | date_keys(t)
    worth = lambda p: sum(3 if NUMBER.search(w) and len(w) > 1 and not re.fullmatch(r"(?:1[6-9]|20)\d\d", w) else 1 for w in want & stem(p)) + 3 * len(values & num_keys(p))
    parts = [p for p in parts if p not in header] or parts  # but a page whose table only begins there has nothing else to show
    heads, parts = [p for p in parts if p.startswith("#")], [p for p in parts if not p.startswith("#")]
    if heads and not parts:  # g23: 18 of 847 sources had nothing under them, the claim's best part being a heading (the mill reopened ... fourteen looms)
        body = told_by(claim, re.sub(r"(?m)^#.*$", "", text))
        held = lambda ps: len(values & set().union(*(num_keys(p) for p in ps))) if ps else -1
        heading = re.sub(r"^#+\s*", "", heads[0])
        named = lambda ps: sum(n.lower() in " ".join(ps).lower() for n in re.findall(r'["“]([^"”\n]{2,60})["”]', claim))
        says = lambda ps: (held(ps), named(ps), worth(" ".join(ps)))
        parts = body if body and says(body) >= says([heading]) else [heading]
    if values and any(values & num_keys(p) for p in parts):  # the quote shows the claimed value, not the heading or a neighbour (ux-1: technician, game master)
        parts = sorted(parts, key=lambda p: -len(values & num_keys(p)))
        parts = [p for p in parts if values & num_keys(p) or short(p)] + [p for p in parts if not values & num_keys(p) and not short(p) and worth(window(claim, " ".join(p.split()), room)) >= 4]
    else:
        parts = parts[:1] + [p for p in parts[1:] if short(p) or worth(window(claim, " ".join(p.split()), room)) >= 4]  # a few common words are no reason to show a passage

    def render(part, focus=None):
        if part.lstrip().startswith("|"):
            cells, hdr = [c.strip() for c in part.strip().strip("|").split("|")], names.get(part, [])
            s = "; ".join(f"{h.rstrip(':')}: {c}" if h and h != c else c for h, c in zip(hdr if len(hdr) == len(cells) else [""] * len(cells), cells) if c)
        else:
            s = BULLET.sub("", " ".join(re.sub(r"^#+\s*", "", part).split()))
        return window(claim, s, room, focus=focus) if len(s) > room else s

    chosen, used = [], 0
    for p in parts:
        cost = 1 if len(words(p)) > 4 or not p.lstrip().startswith("|") else 1 / 3
        if used + cost <= most + 1e-9:
            chosen.append(p)
            used += cost
    out = [render(p) for p in sorted(chosen, key=lambda p: text.find(p))]
    # If the claim states concrete numbers/codes or day+month dates that appear elsewhere on the page (body first, then headings) but are missing from shown quotes, include them.
    wanted = values | dates
    if wanted:
        missing = {v for v in wanted if not any(v in need_keys(q) for q in out)}
        if missing:
            have = set(chosen)
            title_keys = need_keys(title) if title else set()
            body_pool = [p for p, is_hdr in parts_of(text) if not is_hdr and not p.startswith("#") and p not in header and p not in have and (missing & need_keys(p))]
            head_pool = [p for p, is_hdr in parts_of(text) if not is_hdr and p.startswith("#") and p not in have and ((missing - title_keys) & need_keys(p))]
            head_added = 0
            for is_head_pool, pool in ((False, body_pool), (True, head_pool)):
                while missing and pool:
                    best = max(pool, key=lambda p: (len(missing & need_keys(p)), len(want & stem(p)), -len(p)))
                    pool.remove(best)
                    got_q = render(best, focus=missing & values if (missing & values) else None)
                    found_here = (missing - title_keys if is_head_pool else missing) & need_keys(got_q)
                    if not found_here:
                        continue
                    if len(chosen) < most:
                        chosen.append(best)
                    else:
                        have_here = wanted & need_keys(got_q)
                        if is_head_pool:
                            drop_i = next((i for i in range(len(chosen) - 1, -1, -1)
                                           if (wanted & need_keys(render(chosen[i]))) < have_here and len(render(chosen[i])) < 140
                                           and not date_keys(render(chosen[i]))), None)
                        else:
                            drop_i = next((i for i in range(len(chosen) - 1, -1, -1)
                                           if not (wanted & need_keys(render(chosen[i])))), None)
                        if drop_i is not None:
                            chosen[drop_i] = best
                        elif is_head_pool and not head_added and len(got_q) <= 120:
                            chosen.append(best)
                            head_added += 1
                        else:
                            break
                    out = [render(p) for p in sorted(chosen, key=lambda p: text.find(p))]
                    missing = {v for v in wanted if not any(v in need_keys(q) for q in out)}
    called = [n for n in dict.fromkeys(NAME_RUN.findall(claim)) if " " in n]
    if called and out and not any(n.casefold() in q.casefold() for n in called for q in out):
        pool = [p for p, is_hdr in parts_of(text) if not is_hdr and not p.startswith("#") and p not in chosen and any(n.casefold() in p.casefold() for n in called)]
        if pool:
            best = max(pool, key=lambda p: (sum(n.casefold() in p.casefold() for n in called), len(want & stem(p)), -len(p)))
            if len(chosen) < most:
                chosen.append(best)
            else:
                chosen[-1] = best
            out = [render(p) for p in sorted(chosen, key=lambda p: text.find(p))]
    return out


def window(claim, text, room, focus=None):
    """The sentences of a long paragraph that fit the claim best, with their neighbours as long as there is room."""
    want = {w if NUMBER.search(w) else w[:5] for w in words(re.sub(r"\[\d+\]", " ", claim)) if w not in STOP}
    want_q = focus if focus is not None else num_keys(claim)
    pieces = re.split(r"(?<=[.;!?])\s+(?=[A-Z(\"“•\d])", text)
    worth = [6 * len(want_q & num_keys(p)) + sum(3 if NUMBER.search(w) and len(w) > 1 else 1 for w in {w if NUMBER.search(w) else w[:5] for w in words(p)} & want) / (8 + len(p)) ** 0.5 for p in pieces]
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


def head_of(part, text):
    """The row of column names above this table row in the page's text, or ""."""
    lines, row = [l.strip() for l in text.splitlines()], part.strip().split("\n")[0].strip()
    if not row.startswith("|") or row not in lines:
        return ""
    k = lines.index(row)
    while k and lines[k - 1].startswith("|"):
        k -= 1
    return lines[k] if lines[k] != row and k + 1 < len(lines) and re.fullmatch(r"[|\s:-]+", lines[k + 1]) else ""


def margin(run):
    """How many lines off a stored line of a scan may stand: its sixth value, 0 (exact), 1 or 3, or 9 where nothing is known about its place
    (speech in a comic: 8 % of 66 lines within three). Libraries of before 18 December 2026 have none, or
    true (exact) and false."""
    off = run[5] if len(run) > 5 else 3
    return (0 if off else 3) if isinstance(off, bool) else off


def around(box, runs, height, lines=3):
    """The area in which a line of a scan stands whose place is only an estimate: as wide as the estimate, some lines more above and below.
    (Of the estimated lines of v15 a quarter stood right and two thirds within three lines: eval/line_places.py, 2026-12-18.)"""
    high = sorted(b[3] - b[1] for b, _ in runs)
    more = lines * min(16, max(8, high[len(high) // 2] if high else 10)) * 1.2
    return [box[0], max(0, box[1] - more), box[2], min(height or box[3] + more, box[3] + more)]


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
