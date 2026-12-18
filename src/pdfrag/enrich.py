"""Background work with the chat model after a document is searchable: a card for the document, words for its pictures."""
import base64
import collections
import functools
import json
import re

from . import document, layout
from .answer import with_legend
from .packs import Pack
from .reader import Reader, ReaderError

CARD = {"type": "object", "additionalProperties": False, "required": ["title", "kind", "date", "about", "topics", "replaces"], "properties": {
    "title": {"type": "string"}, "kind": {"type": "string"}, "date": {"type": "string"}, "about": {"type": "string"},
    "topics": {"type": "array", "items": {"type": "string"}, "maxItems": 12}, "replaces": {"type": "string"}}}
CARD_ASK = """Fill in a library card for this document.
title: as printed. kind: what it is, in two to five words. date: the date that it carries (issue, edition, signing or effective date), written as
YYYY-MM-DD, YYYY-MM or YYYY; "" if it has none. about: two sentences on what it covers and who it is for. topics: the specific things
that someone would look up in it. replaces: the document or edition that it amends, corrects or replaces, "" if it doesn't say."""
PICTURE_ASK = """Describe this picture so that someone who half remembers it can find it, and so that questions about it can be answered.
Start with what kind of picture it is and what it shows. Then give the details that you can see: people, creatures and objects with
their colours (part by part, if a thing has several), clothes, poses and numbers; what is left, right, above, in front or behind; the background. Say "their own left" or
"their own right" for a body side. Read every label, number and axis exactly, also stamps, signs, dates carved or written on things, handwriting, and the hands of a clock. For a map or plan, say where each labelled place lies. For a chart,
give its values and the trend. For a wiring or technical drawing, say what connects to what. Only what is visible, in at most 200 words, no introduction."""


# Without the line on headings it writes them as plain lines, and then nobody knows which meeting or invoice a passage belongs to.
SCAN_ASK = """Transcribe this page to Markdown, word for word and in reading order. Put each heading on a line of its own that starts with #, ## or ###, by its rank on the page.
Write tables as Markdown tables, one row per line. Don't describe pictures, don't correct or add any words. If there is no text on the page, write only: NO TEXT"""


def tokens(text):
    return re.findall(r"[^\W_]{3,}", text.casefold())


def stuck(text):
    """Does the model write exactly the same over and over? Returns the text up to there, else None. Rows of a table differ at least in a number."""
    step = len(text) - 60 - text.rfind(text[-60:], 0, len(text) - 1)
    far = max(480, 4 * step)
    if step > len(text) - 60 or len(text) < far + step or text[-far:] != text[-far - step:-step]:
        return None
    start = len(text) - far - step
    while start and text[start - 1] == text[start - 1 + step]:
        start -= 1
    return text[:start + step]


def transcribe(chat, pictures, limit):
    """Returns (text, did it come to an end by itself) for a page in one or more pictures."""
    out, fine = [], True
    for picture in pictures:
        ended = True

        def check(text, n):
            nonlocal ended
            cut = stuck(text)
            ended = cut is None and n < limit - 5
            return cut
        text = chat.ask([{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(picture).decode()}},
                                                      {"type": "text", "text": SCAN_ASK}]}], max_tokens=limit, check=check) or ""
        fine = fine and ended
        if not re.fullmatch(r"\W*no text\W*", text, re.I):
            out.append(text.strip())
    return "\n\n".join(out), fine


def rescan(store, embedder, chat, doc, progress=lambda done, total, what: None, pack=Pack()):
    """Read the scanned pages that need it again with the vision model, which keeps tables and numbers right where fast OCR doesn't."""
    path, title = store.db.execute("SELECT path, title FROM docs WHERE id = ?", (doc,)).fetchone()
    todo = store.db.execute("SELECT page, text, score FROM pages WHERE doc = ? AND close = 1 ORDER BY page", (doc,)).fetchall()
    if not todo:
        return
    blocks, had = {}, store.finished(doc, "scan")
    with Reader(path) as reader:
        for n, (page, old, score) in enumerate(todo, 1):
            if str(page) in had:  # read before the app was closed
                if had[str(page)]:
                    blocks[page] = document.from_markdown(had[str(page)])
                continue
            parts, gaps, tilt = 1, [], 0.0
            if len(old) > 4500:  # a newspaper page has too much on it for one look
                runs = store.db.execute("SELECT l.runs, p.width, p.height FROM lines l JOIN pages p ON p.doc = l.doc AND p.page = l.page WHERE l.doc = ? AND l.page = ?", (doc, page)).fetchone()
                tilt, gaps = layout.columns(json.loads(runs[0]), *runs[1:]) if runs else (0.0, [])
                parts = min(4, 1 + len(old) // (len(gaps) + 1) // 4500)
            each = len(old) // parts // (len(gaps) + 1)
            try:
                text, fine = transcribe(chat, reader.scan(page - 1, parts, gaps, tilt), max(1800, min(3500, 800 + each)))
                if not fine:  # it lost its place: less at a time helps
                    text, fine = transcribe(chat, reader.scan(page - 1, parts + 1, gaps, tilt), 2400)
            except ReaderError:
                continue
            before, after = collections.Counter(tokens(old)), collections.Counter(tokens(text))
            same = sum((before & after).values()) / max(1, sum(before.values()))
            loops = after and max(after.values()) > 60 and max(after.values()) > 0.2 * sum(after.values())
            # It has to agree with the fast reading, as far as that one can be trusted: on a poor scan half of its words are wrong.
            good = text.strip() and not loops and (same > (0.5 if score > 0.9 or not fine else 0.15) or sum(before.values()) < 25)
            if good:
                blocks[page] = document.from_markdown(text)
            store.finish(doc, "scan", page, text if good else "")
            progress(n, len(todo), "reading scans closely")
    ends = collections.Counter(document._key(b.text) for p in blocks.values() for b in {id(b): b for b in p[:1] + p[-1:]}.values() if b.text)
    for page, p in blocks.items():  # running headers and page numbers
        while p and p[-1].kind != "table" and (ends[document._key(p[-1].text)] > 2 or document.PAGE_NUMBER.fullmatch(p[-1].text.casefold())):
            p.pop()
        while p and p[0].kind != "table" and (ends[document._key(p[0].text)] > 2 or document.PAGE_NUMBER.fullmatch(p[0].text.casefold())):
            p.pop(0)
    for page, p in blocks.items():  # a table that goes on at the top of this page gets its header row back
        last = blocks.get(page - 1) or [None]
        a, b = last[-1], p[0] if p else None
        if a and b and a.kind == b.kind == "table" and a.header and len(a.rows[0]) == len(b.rows[0]):
            if [c.casefold() for c in b.rows[0]] != [c.casefold() for c in a.rows[0]]:
                b.rows.insert(0, a.rows[0])
            b.header = True
    for page, made in zip(blocks, document.passages(blocks, blocks)):
        old = [(set(tokens(t)), json.loads(b)) for t, b in
               store.db.execute("SELECT text, box FROM passages WHERE doc = ? AND page = ? AND kind IN ('text', 'table')", (doc, page))]
        items = []
        for kind, section, text, _ in made:
            words = set(tokens(text))
            box = max(old, key=lambda o: len(o[0] & words), default=(None, [0, 0, 0, 0]))[1]  # where the fast OCR saw these words
            items.append((kind, section, text, box))
        vecs = embedder.texts([(title, f"{s}\n{t}" if s else t) for _, s, t, _ in items]) if items else []
        store.set_entities(doc, page, pack.entities(blocks[page]))
        store.replace_page(doc, page, document.page_text(blocks[page]), "read closely", [(page, *i, v) for i, v in zip(items, vecs)])


def card(store, embedder, chat, doc):
    """A summary of the document from its first pages and its headings."""
    title, path = store.db.execute("SELECT title, path FROM docs WHERE id = ?", (doc,)).fetchone()
    start = "\n\n".join(t for (t,) in store.db.execute("SELECT text FROM pages WHERE doc = ? ORDER BY page LIMIT 3", (doc,)))[:5000]
    sections = []
    for (s,) in store.db.execute("SELECT section FROM passages WHERE doc = ? AND section != '' ORDER BY id", (doc,)):
        if s not in sections:
            sections.append(s)
    heads = "\n".join(s.rpartition(" > ")[2] for s in sections)[:4000]
    out = chat.ask([{"role": "user", "content": f"File title: {title}\n\nFirst pages:\n{start}\n\nHeadings:\n{heads}\n\n{CARD_ASK}"}], CARD, 500)
    text = f"{out['title']}. {out['kind']}. {out['about']} Topics: {', '.join(out['topics'])}."
    nameless = title == re.split(r"[\\/]", path)[-1].rpartition(".")[0]  # nothing better than the name of the file was found
    if out["title"].strip() and (nameless or store.db.execute("SELECT status FROM pages WHERE doc = ? ORDER BY page LIMIT 1", (doc,)).fetchone() in (("ocr",), ("image-only",))):
        title = " ".join(out["title"].split())[:200]
    with store.writing():
        store.db.execute("UPDATE docs SET card = ?, dated = ?, title = ? WHERE id = ?", (json.dumps(out, ensure_ascii=False), out["date"], title, doc))
    store.replace_passage(doc, 1, "card", "", text, [0, 0, 0, 0], embedder.texts([(title, text)])[0])


def pictures(store, embedder, chat, doc, progress=lambda done, total, what: None):
    """Give each picture a description that can be searched like text."""
    path, title = store.db.execute("SELECT path, title FROM docs WHERE id = ?", (doc,)).fetchone()
    todo = store.db.execute("SELECT page, section, box FROM passages WHERE doc = ? AND kind = 'picture' ORDER BY id", (doc,)).fetchall()
    if not todo:
        return
    had = store.finished(doc, "picture")
    with Reader(path) as reader:
        for n, (page, section, box) in enumerate(todo, 1):
            if f"{page} {box}" in had:
                continue
            old = store.db.execute("SELECT text FROM passages WHERE doc = ? AND page = ? AND kind = 'figure' AND box = ?", (doc, page, box)).fetchone()
            try:
                png, _ = reader.crop(page - 1, with_legend(store.db, doc, page, json.loads(box)), False, 1800)  # with 1,000 a brown ladle with an orange handle was an orange ladle
            except ReaderError:
                continue
            known = f"It is in \"{title}\"" + (f", section \"{section}\"" if section else "") + (f". Printed with it: {old[0]}" if old else "") + "."
            words = chat.ask([{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}},
                {"type": "text", "text": f"{PICTURE_ASK}\n\n{known}"}]}], max_tokens=420)
            text = (old[0] + "\n" if old else "") + words.strip()
            store.replace_passage(doc, page, "figure", section, text, json.loads(box), embedder.texts([(title, f"{section}\nPicture: {text}")])[0])
            store.finish(doc, "picture", f"{page} {box}")
            progress(n, len(todo), "describing pictures")


def enrich(store, embedder, chat, doc, progress=lambda done, total, what: None, pack=Pack()):
    """Can be stopped at any time, and goes on with the page or the picture that comes next."""
    steps = [("scans", functools.partial(rescan, pack=pack)), ("pictures", pictures)] if chat.sees else []
    steps.insert(1, ("card", lambda store, embedder, chat, doc, _: card(store, embedder, chat, doc)))
    for name, step in steps:
        if name not in store.finished(doc, "step"):
            step(store, embedder, chat, doc, progress)
            store.finish(doc, "step", name)
    with store.writing():
        store.db.execute("UPDATE docs SET enriched = 1 WHERE id = ?", (doc,))
        store.db.execute("DELETE FROM work WHERE doc = ?", (doc,))
