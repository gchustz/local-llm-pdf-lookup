"""Index one PDF: read every page, lay it out, cut passages, embed them, then look at the pictures."""
import hashlib
import io
import pathlib

from . import document, layout
from .packs import Pack
from .reader import Locked, Reader, ReaderError

BATCH = 16  # passages sent to the search model at a time; the progress moves after each


def look_hash(png):
    """A coarse fingerprint, so a logo or ornament that comes back on many pages is kept once."""
    from PIL import Image
    small = Image.open(io.BytesIO(png)).convert("L").resize((12, 12))
    cells = list(small.get_flattened_data())
    mean = sum(cells) / len(cells)
    return tuple(c > mean for c in cells)


def needs_close_reading(page, status):
    """Fast OCR gets prose right and slips on numbers and tables, and its own confidence doesn't show where."""
    if status != "ocr":
        return status == "image-only"
    runs = [s.text for ss in page.by_dir.values() for s in ss]
    numbers = sum(any(c.isdigit() for c in w) for r in runs for w in r.split())
    short = sum(len(r) < 25 for r in runs)
    return page.score < 0.95 or numbers >= 8 or (len(runs) >= 12 and short > 0.45 * len(runs))


def blank(w=612.0, h=792.0):
    """Stands in for a page that could not be read."""
    p = layout.Page.__new__(layout.Page)
    p.frame, p.w, p.h, p.by_dir, p.letters, p.score = None, w, h, {}, 0, 0.0
    p.across, p.down, p.fills, p.images, p.figs = [], [], [], [], []
    return p


def ingest(store, embedder, path, progress=lambda done, total, what: None, pack=Pack()):
    """Returns {status: pages}, or None if the same file was already indexed."""
    path = pathlib.Path(path)
    with open(path, "rb") as f:  # in pieces: a scanned book can be larger than the free memory
        sha = hashlib.file_digest(f, "sha256").hexdigest()
    try:
        reader = Reader(path)
    except ReaderError as e:
        doc = store.add_doc(sha, path, path.stem)
        if doc is not None:
            store.finish_doc(doc, 0, "failed", "it needs a password. Save a copy without one and add that." if isinstance(e, Locked)
                             else "the file is empty." if path.stat().st_size == 0 else "the file is damaged or is not a PDF.")
        return {"failed": 1}
    with reader:
        info = reader.info
        doc = store.add_doc(sha, path, path.stem, author=info["author"])
        if doc is None:
            return None
        pages, states = [], []
        for i in range(info["pages"]):
            try:
                raw, status, note = reader.page(i)
            except ReaderError as e:
                raw, status, note = blank(), "failed", str(e)
            pages.append(raw)
            states.append((status, note))
            progress(i + 1, info["pages"], "reading")
        blocks = document.layout(pages)
        title = document.best_title(info["title"], blocks, path.stem)
        store.set_title(doc, title)
        for i, (p, b, (status, note)) in enumerate(zip(pages, blocks, states), 1):
            store.add_page(doc, i, status, document.page_text(b), note, (p.w, p.h), p.score, needs_close_reading(p, status))
            if status == "ocr":
                store.add_lines(doc, i, p.runs())
            if found := pack.entities(b):
                store.set_entities(doc, i, found)
        todo, figures = [], []
        for i, made in enumerate(document.passages(blocks, {k for k, (status, _) in enumerate(states) if status != "text"}), 1):
            for kind, section, text, box in made:
                (figures if kind == "figure" else todo).append((i, kind, section, text, box))
        for k in range(0, len(todo), BATCH):
            part = todo[k:k + BATCH]
            vecs = embedder.texts([(title, f"{section}\n{text}" if section else text) for _, _, section, text, _ in part])
            store.add_passages(doc, [(*item, v) for item, v in zip(part, vecs)])
            progress(k + len(part), len(todo), "indexing")
        seen = {}
        for n, (page, _, section, text, box) in enumerate(figures, 1):
            try:
                # a drawn chart has its labels in the page's own text; only in a photo or a bitmap do they have to be recognised
                drawn = text.count("|") >= 3 and not any(layout.overlap(box, b) > 0.3 for b in pages[page - 1].images)
                png, words = reader.crop(page - 1, box, words=states[page - 1][0] == "text" and not drawn)
            except ReaderError:
                continue
            mark = look_hash(png)
            seen[mark] = seen.get(mark, 0) + 1
            if seen[mark] > 2:
                continue
            text = "\n".join(x for x in (text, words) if x)
            rows = [(page, "picture", section, "", box, embedder.image(png))]
            if text:
                rows.append((page, "figure", section, text, box, embedder.texts([(title, f"{section}\nPicture: {text}")])[0]))
            store.add_passages(doc, rows)
            progress(n, len(figures), "pictures")
    store.finish_doc(doc, info["pages"], "done", info["note"])
    counts = {}
    for status, _ in states:
        counts[status] = counts.get(status, 0) + 1
    return counts
