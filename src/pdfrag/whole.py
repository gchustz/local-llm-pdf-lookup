"""Questions about whole documents: a rundown of one, or what changed between two editions.

The passages that fit such a question best are a chance selection, so the documents themselves are read, from the first page to the last."""
import re

import numpy as np

from . import evidence
from .answer import day

PARTS, PART = 8, 14000  # a document that doesn't fit is summed up in so many parts of so many characters; one part takes about 5 s

# Words that such a question has. Only then the chat model is asked which documents are meant, so other questions lose no time.
HINT = re.compile(r"\bwhat(?:'s|’s| is| are)? (?:\S+ ){1,14}about\W*$|\bwhat(?:'s|’s| is) in (?:the|my|this|that|our)\b|\b(rundown|run-?through|overview|overall|summar\w+|sum(?:med)? up|outline|gist|tl;?dr|recap|contents?|(?:main|key) (?:points?|rules?|things?|ideas?)|roughly|start to finish|whole|entire|everything|"
                  r"all (?:the |of )?(?:\w+ )?(?:rules|points|topics|changes|steps)|chang\w+|differ\w+|new in|what'?s new|updat\w+|amend\w+|revis\w+|compared? (?:to|with))\b", re.I)
WHICH = """{listing}

Someone asks their library: {before}{question}

Does this ask for a whole document (a summary or rundown of it, all that it covers), or for all the changes that a new edition, an errata sheet, an amendment or a bulletin made? Then reply with the numbers of the documents that have to be read from beginning to end, such as "#3", and for changes between two editions both, such as "#3 #4". At most three.
Does it ask for one particular fact, rule, value or thing, even one that was changed? Then reply "none"."""
SAY = (" They ask about the whole document. Begin with one sentence on what it is and what it comes to. Then give what matters most in it to somebody who uses it: at most ten short lines, one for each main topic,"
       " each with its key rule, fact or numbers. Take the whole document into account, also its last part; leave out side matters.")
CHANGES = (" They ask what is different. Give the changes as a list of at most ten short lines, each with the new and the former value and both source numbers, the ones that matter most in use first: rules, limits, doses, criteria,"
           " dates and forms before layout and wording. Put changes that belong together into one line. Leave out what only concerns how the document is arranged.")
MOST = 10  # changes in an answer
PICK = """Someone asks: {question}

These changes between two documents were found by reading both:

{lines}
{own}
Which of them does this person have to know? Ask of each line: would somebody who still goes by the former text do something wrong, such as give a wrong dose, use a wrong limit, rate, form or address, miss a deadline or leave out a step? Choose at most {most} of those, the gravest one first; they may stand anywhere in the list. Of several lines about the same thing choose the clearest one. Leave out background and descriptions, what is only worded or arranged differently, and what goes without saying, such as the new date or year of the document itself. Reply with the numbers only, like: 14, 32, 7"""
OWN = """
The new document itself says this about what is new in it. Choose the lines for these changes first:
{text}
"""
NAMED = re.compile(r"\bwhat(?:.s| is| has| are)? (?:new|changed|different)\b|\b(?:changes?|differences?|amendments?|revisions?) (?:since|from|to|made|history|record|log|in (?:this|the (?:new|second|third|latest|\d+\w*)) \w+)\b|\b(?:summary|list|record|table) of (?:the )?(?:main |key )?(?:changes|amendments|revisions)\b|\brevision history\b", re.I)


ASKS_CHANGES = re.compile(r"\b(chang\w+|differ\w+|new in|what'?s new|updat\w+|amend\w+|revis\w+|compared? (?:to|with))\b", re.I)
COMPARE = """Someone asks: {question}

Two documents on the same subject. Compare what they say, part by part.

THE FORMER TEXT:
{old}

THE NEW TEXT:
{new}

changes: each rule, value, dose, limit, date, name, form or step that the new text sets differently from the former one, or that is new in it. about: what it is, in a few words. now: what the new text says, with its exact value and condition. before: what the former text said about the same thing, with its exact value, or "" if it said nothing. At most 4: those where somebody who still goes by the former text would do something wrong. Leave out what is the same and only worded differently, and leave out what the former text has and the new one doesn't mention here."""
COMPARE_SCHEMA = {"type": "object", "properties": {"changes": {"type": "array", "maxItems": 4, "items": {"type": "object", "properties": {
    "about": {"type": "string", "maxLength": 80}, "now": {"type": "string", "maxLength": 200}, "before": {"type": "string", "maxLength": 200}},
    "required": ["about", "now", "before"], "additionalProperties": False}}}, "required": ["changes"], "additionalProperties": False}


SUM_UP = """You read one part of a document for someone who asks: {question}

points: what this part of the document says, for that question: each topic of its own with its rule, value, amount, limit or deadline, exactly as it stands there. One sentence each, complete enough to be understood alone. Leave out greetings, page furniture and examples. At most 6, the important ones. None if nothing in this part matters for the question."""
SUM_UP_SCHEMA = {"type": "object", "properties": {"points": {"type": "array", "maxItems": 6, "items": {"type": "string", "maxLength": 260}}}, "required": ["points"], "additionalProperties": False}


def each(jobs):
    """Results of these calls in their order; None for one that failed (a reply that was cut off or is no JSON)."""
    out = []
    for job in jobs:
        try:
            out.append(job())
        except (ValueError, KeyError):
            out.append(None)
    return out


def compared(chat, sources, old, new, question):
    """What the new document sets differently: [(number of its page, what it says now, number of the former page or None, what was said before)].

    Two editions may be worded quite differently, so each part of the new one is read beside the passages of the former one that are closest in meaning."""
    db = sources.store.db
    load = lambda doc: db.execute("SELECT page, text, vec FROM passages WHERE doc = ? AND kind IN ('text', 'table', 'figure') AND text != '' AND vec IS NOT NULL ORDER BY page, id", (doc,)).fetchall()
    mine, theirs = load(new), load(old)
    if not mine or not theirs:
        return []
    vecs = lambda rows: np.frombuffer(b"".join(v for _, _, v in rows), np.int8).reshape(len(rows), -1).astype(np.float32) / 127
    close = np.argsort(-(vecs(mine) @ vecs(theirs).T), axis=1)[:, :2]
    size, parts, jobs = max(3000, sum(len(t) for _, t, _ in mine) // PARTS + 1), [[]], []
    for k, (_, text, _) in enumerate(mine):
        if parts[-1] and sum(len(mine[j][1]) for j in parts[-1]) + len(text) > size * 1.15:
            parts.append([])
        parts[-1].append(k)
    for part in parts:
        near = sorted({int(j) for k in part for j in close[k]})
        text = lambda rows, picked, room: "\n\n".join(rows[j][1] for j in picked)[:room]
        talk = [{"role": "user", "content": COMPARE.format(question=question, old=text(theirs, near, PART // 2), new=text(mine, part, PART // 2))}]
        jobs.append(lambda talk=talk: chat.ask(talk, COMPARE_SCHEMA, 900))
    out, digits = [], lambda t: set(re.findall(r"\d[\d.,]*\d|\d", t))

    def page_of(claim, rows, picked, doc):
        """The page that says it, None if its numbers stand nowhere there."""
        want, pages = digits(claim), {}
        for j in picked:
            pages[rows[j][0]] = pages.get(rows[j][0], "") + " " + rows[j][1]
        if not want <= digits(" ".join(pages.values())):
            return None
        best = max(pages, key=lambda p: len(want & digits(pages[p])) * 100 + len(set(evidence.words(claim)) & set(evidence.words(pages[p]))))
        return sources.number(doc, best)
    for part, got in zip(parts, each(jobs)):
        near = sorted({int(j) for k in part for j in close[k]})
        for c in (got or {"changes": []})["changes"]:
            n = page_of(c["now"], mine, part, new)
            m = page_of(c["before"], theirs, near, old) if c["before"].strip() else None
            if n and flat(c["now"]) != flat(c["before"]) and (m or not c["before"].strip()):
                out.append((n, f"{c['about'].strip()}: {' '.join(c['now'].split())}", m, " ".join(c["before"].split())))
    return out + stated(sources, old, new, mine, theirs, out)


AMOUNT = re.compile(r"([£$€]|\b[A-Za-z]+\.?)?\s?(?<![\w.,])(\d+(?:[.,]\d+)*)(?:\s?[-–]\s?(\d+(?:[.,]\d+)*))?\s?(%|°C|[A-Za-z]+(?:[·/][A-Za-z0-9]+)*)?")
FROM_TO = re.compile(r"\b(?:revis|rais|lower|reduc|increas|decreas|chang|rose|rising|fell|falling|cut|up|down|moved?)\w*\b(?:[^.;]|\.\d){0,120}?\bfrom\s+([£$€]?\d[\d.,]*\d|\d)\s?([^\W\d_][\w·/]*|%|°C)?(?:[^.;]|\.\d){0,60}?\bto\s+([£$€]?\d[\d.,]*\d|\d)\s?([^\W\d_][\w·/]*|%|°C)?", re.I)
VALUES = MOST // 2
MONTHS = {m for name in "january february march april may june july august september october november december".split() for m in (name, name[:3])}
STATED = 2


def amounts(text):
    out = {}
    for lead, low, high, unit in AMOUNT.findall(text):
        if re.fullmatch(r"(?:1[6-9]|20)\d\d", low) and not unit:
            continue
        kind = lead if lead in ("£", "$", "€") and lead else unit or lead
        if kind:
            out.setdefault(kind.casefold().rstrip("."), set()).add((low.replace(",", ""), high.replace(",", "")))
    return out


def value_moved(now, before):
    a, b = amounts(now), amounts(before)
    return any(not a[k] & b[k] for k in a.keys() & b.keys() if k not in MONTHS)


def label_rows(rows):
    out = {}
    for page, text, _ in rows:
        for line in [x for x in text.split("\n") if x.startswith("|")][1:]:
            cells = [c.strip() for c in line.strip("| ").split("|")]
            values = [c for c in cells[1:] if re.search(r"\d", c)]
            if len(values) == 1 and re.search(r"[^\W\d_]{3}", cells[0]):
                out.setdefault(flat(cells[0]), []).append((page, cells[0], values[0]))
    return {k: v[0] for k, v in out.items() if len(v) == 1}


def stated(sources, old, new, mine, theirs, known):
    said = {n for _, now, _, before in known for n in re.findall(r"\d[\d.,]*\d|\d", f"{now} {before}")}
    out, former = [], label_rows(theirs)
    for label, (page, name, value) in label_rows(mine).items():
        if label in former and value_moved(value, former[label][2]) and not set(re.findall(r"\d[\d.,]*\d|\d", value)) <= said:
            out.append((sources.number(new, page), f"{name}: {value}", sources.number(old, former[label][0]), former[label][2]))
    told = []
    for page, text, _ in mine:
        for s in re.split(r"(?<=[.!?])\s+(?=[A-Z])", " ".join(text.split())) if not text.lstrip().startswith("|") else ():
            m = FROM_TO.search(s)
            if m and len(s) < 320 and m[1] != m[3] and (m[2] == m[4] or m[1][0] in "£$€") and not {m[1].strip("£$€"), m[3].strip("£$€")} <= said:
                told.append((sources.number(new, page), s.rstrip("."), None, None))
    return out[:STATED] + told[:STATED]


def chosen(changes, picked):
    numbers = lambda t: set(re.findall(r"\d[\d.,]*\d|\d", t))  # noqa: E731
    told = [k for k, c in enumerate(changes) if c[3] is None]
    seen, first = [numbers(changes[k][1]) for k in told], []
    for k, (_, now, m, before) in enumerate(changes):
        value = now.partition(": ")[2]
        if m and before and value_moved(value, before) and not any(numbers(value) <= s for s in seen):
            seen.append(numbers(value))
            first.append(k)
    first = (told + first)[:VALUES]
    return (first + [k for k in picked if k not in first])[:MOST]


def named(store, doc, most=3000):
    """What a document says itself about what is new in it: the text under such a heading."""
    rows = store.db.execute("SELECT section, text FROM passages WHERE doc = ? AND kind IN ('text', 'table') AND text != '' ORDER BY page, id", (doc,)).fetchall()
    return "\n".join(f"{s.rpartition(' > ')[2]}: {t}" for s, t in rows if NAMED.search(s.partition(" > ")[2] or s))[:most]


def pair(sources, docs, question):
    """(former document, new document) if the question is about what changed between two, else None."""
    if not ASKS_CHANGES.search(question):
        return None
    for old, (new, _) in sources.old.items():
        if old in docs and (new in docs or len(docs) == 1) or new in docs and len(docs) == 1:
            return old, new
    if len(docs) == 2:
        when = dict(sources.store.db.execute("SELECT id, dated FROM docs WHERE id IN (?, ?)", docs))
        if all(when.values()) and when[docs[0]] != when[docs[1]]:
            return tuple(sorted(docs, key=when.get))
    return None


def meant(chat, listing, question, before, known):
    """The documents that have to be read as a whole; empty for an ordinary question."""
    if not HINT.search(question):
        return []
    said = chat.ask([{"role": "user", "content": WHICH.format(listing=listing, question=question, before="".join(f"{b} / " for b in before))}], max_tokens=30)
    return [d for d in dict.fromkeys(int(n) for n in re.findall(r"#\s*(\d+)", said)) if d in known][:3]


def paragraphs(store, doc):
    """[(page, text)] in order, with the descriptions of the pictures at the end of their page."""
    out = []
    for page, text in store.db.execute("SELECT page, text FROM pages WHERE doc = ? ORDER BY page", (doc,)):
        out += [(page, t.strip()) for t in re.split(r"\n\s*\n", text) if t.strip()]
        out += [(page, f"[picture: {t.strip()[:900]}]") for (t,) in store.db.execute("SELECT text FROM passages WHERE doc = ? AND page = ? AND kind = 'figure' ORDER BY id", (doc, page)) if t.strip()]
    return out


def one_page(sources, doc, number, most):
    """One page as the model reads it: where it comes from, under which headings it begins, its text and what its pictures show."""
    db = sources.store.db
    text = db.execute("SELECT text FROM pages WHERE doc = ? AND page = ?", (doc, number)).fetchone()[0]
    under = db.execute("SELECT section FROM passages WHERE doc = ? AND page = ? AND kind IN ('text', 'table') ORDER BY id LIMIT 1", (doc, number)).fetchone()
    blocks = evidence.split(text)
    under = (under and " > ".join(under[0].split(" > ")[1:])) or (evidence.titles(db, doc, number, blocks, len(blocks[:1])) if blocks else "")
    for (shown,) in db.execute("SELECT text FROM passages WHERE doc = ? AND page = ? AND kind = 'figure' LIMIT 4", (doc, number)):
        if shown and shown not in text:
            text += f"\n\n[picture: {shown[:1200]}]"
    return (f"{sources.name(sources.number(doc, number))}\n" + (f"The page begins under: {under}\n" if under else "") + "\n" + text.strip())[:most]


def sum_up(chat, sources, docs, question):
    """Goes through whole documents in PARTS parts of at most PART characters. Returns [(source number, point)]."""
    db, jobs, where = sources.store.db, [], []
    for doc in docs:
        pages = [p for (p,) in db.execute("SELECT page FROM pages WHERE doc = ? AND trim(text) != '' ORDER BY page", (doc,))]
        some = max(1, -(-len(pages) * len(docs) // PARTS))
        for k in range(0, len(pages), some):
            numbers = [sources.number(doc, p) for p in pages[k:k + some]]
            text = "\n\n".join(one_page(sources, doc, p, PART // some + 200) for p in pages[k:k + some])
            talk = [{"role": "system", "content": SUM_UP.replace("{question}", question)}, {"role": "user", "content": f"This part:\n\n{text}\n\nNow its points for the question: {question}"}]
            jobs.append(lambda talk=talk: chat.ask(talk, SUM_UP_SCHEMA, 700))
            where.append(numbers)
    texts, out = sources.texts(), []
    for numbers, got in zip(where, each(jobs)):
        for point in (got or {"points": []})["points"]:
            want = set(re.findall(r"\d[\d.,]*\d|\d", point))
            n = max(numbers, key=lambda n: sum(w in texts[n] for w in want) * 100 + len(set(evidence.words(point)) & set(evidence.words(texts[n]))))
            if all(w in texts[n] for w in want):  # no number that the page doesn't have
                out.append((n, " ".join(point.split())))
    return out


def flat(text):
    return " ".join(re.findall(r"[^\W_]+(?:[.,][0-9]+)*", text.casefold()))


def read(chat, sources, docs, question, room, also=()):
    """(text for the prompt, what to do with it). Documents that don't fit are summed up part by part first."""
    two = pair(sources, docs, question)
    changes = compared(chat, sources, *two, question) if two else []
    if changes:
        lines = [f"- {now} [{n}]" + ("" if before is None else f" (formerly: {before} [{m}])" if m else " (the former text has nothing on this)") for n, now, m, before in changes]
        if len(lines) > MOST:  # written out, forty changes are no answer to anybody
            own = named(sources.store, two[1])
            said = chat.ask([{"role": "user", "content": PICK.format(question=question, most=MOST, own=OWN.format(text=own) if own else "", lines="\n".join(f"{k}. {x[2:]}" for k, x in enumerate(lines, 1))[:room])}], max_tokens=60) or ""
            picked = [int(n) - 1 for n in dict.fromkeys(re.findall(r"\d+", said)) if 0 < int(n) <= len(lines)][:MOST]
            lines = [lines[k] for k in chosen(changes, picked)] if len(picked) > 2 else lines
        while sum(map(len, lines)) > room:
            lines = [x for k, x in enumerate(lines) if k % 4 != 3]
        new, old = (sources.store.db.execute("SELECT title, dated FROM docs WHERE id = ?", (d,)).fetchone() for d in reversed(two))
        return f"What \"{new[0]}\" ({day(new[1])}) says differently from \"{old[0]}\" ({day(old[1])}), found by reading both from beginning to end:\n" + "\n".join(lines), CHANGES
    docs = [*docs, *(d for d in also if d not in docs)]
    texts = {d: paragraphs(sources.store, d) for d in docs}
    if sum(len(t) + 2 for parts in texts.values() for _, t in parts) > room:
        points = sum_up(chat, sources, docs, question)
        while sum(len(t) + 6 for _, t in points) > room:
            points = [p for k, p in enumerate(points) if k % 4 != 3]
        return "\n".join(f"[{n}] {t}" for n, t in points) + "\n\n" + "\n".join(f"[{n}] is {sources.name(n)}" for n in dict.fromkeys(n for n, _ in points)), SAY
    out = []
    for doc, parts in texts.items():
        for page in dict.fromkeys(p for p, _ in parts):
            n = sources.number(doc, page)
            out.append(f"[{n}] {sources.name(n)}\n" + "\n\n".join(t for p, t in parts if p == page))
    return "\n\n".join(out), CHANGES if ASKS_CHANGES.search(question) else SAY
