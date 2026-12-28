"""Index one PDF: read every page, lay it out, cut passages, embed them, then look at the pictures."""
import contextlib
import io
import pathlib

from . import document, layout
from .packs import Pack
from .reader import DOUBT, KEYS, LAYER, Locked, Reader, ReaderError
from .store import about

BATCH = 16  # passages sent to the search model at a time; the progress moves after each


def look_hash(png):
    """A coarse fingerprint, so a logo or ornament that comes back on many pages is kept once."""
    from PIL import Image
    small = Image.open(io.BytesIO(png)).convert("L").resize((12, 12))
    cells = list(small.get_flattened_data())
    mean = sum(cells) / len(cells)
    return tuple(c > mean for c in cells)


def needs_close_reading(page, status):
    """Every scanned page is read on the GPU during enrichment; born-digital text pages are already complete."""
    return status in ("ocr", "image-only")


def trust_layers(pages, states):
    """The invisible text over a scan can be as good as print, and then reading the scan again takes time for nothing. Pages whose text shows no sign of
    misread letters count as text, unless one in five of the others does: where many words are wrong, numbers are too."""
    layered = [k for k, (_, note) in enumerate(states) if note == LAYER]
    clean = [k for k in layered if not DOUBT.search(" ".join(s.text for segs in pages[k].by_dir.values() for s in segs))]
    if len(clean) > 0.8 * len(layered):
        for k in clean:
            states[k] = "text", ""


def blank(w=612.0, h=792.0):
    """Stands in for a page that could not be read."""
    p = layout.Page.__new__(layout.Page)
    p.frame, p.w, p.h, p.by_dir, p.letters, p.score = None, w, h, {}, 0, 0.0
    p.across, p.down, p.fills, p.images, p.figs = [], [], [], [], []
    return p


def same_file(store, path, before, doc=None):
    """What was read must be the file whose checksum was taken. If it was changed since, this reading goes, and the OSError lets the caller start over."""
    with contextlib.suppress(OSError):
        if about(path) == before:
            return
    if doc is not None:
        store.drop_doc(doc)
    raise OSError("the file was changed while it was read")


def ingest(store, embedder, path, progress=lambda done, total, what: None, pack=Pack()):
    """Returns {status: pages}, or None if the same file was already indexed."""
    path = pathlib.Path(path)
    before = about(path)
    sha = store.sum_of(path, afresh=True)
    try:
        reader = Reader(path)
    except ReaderError as e:
        same_file(store, path, before)
        doc = store.add_doc(sha, path, path.stem, again=False)
        if doc is not None:
            store.finish_doc(doc, 0, "failed", "it needs a password." if isinstance(e, Locked)
                             else "the file is empty." if path.stat().st_size == 0 else "the file is damaged or is not a PDF. If it opens in another program, save a new copy there and add that; if not, download or copy it again.",
                             check=lambda: progress(1, 1, "reading"))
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
        same_file(store, path, before, doc)
        if info["password"]:
            KEYS.setdefault(info["password"], set()).add(sha)
            store.mark_locked(sha)
        trust_layers(pages, states)
        blocks = document.layout(pages)
        title = document.best_title(info["title"], blocks, path.stem)
        store.set_title(doc, title)
        for i, (p, b, (status, note)) in enumerate(zip(pages, blocks, states), 1):
            store.add_page(doc, i, status, document.page_text(b), note, (p.w, p.h), p.score, needs_close_reading(p, status))
            if status == "ocr" and p.runs():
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
                png, _ = reader.crop(page - 1, box, words=False)
            except ReaderError:
                continue
            mark = look_hash(png)
            seen[mark] = seen.get(mark, 0) + 1
            if seen[mark] > 2:
                continue
            rows = [(page, "picture", section, "", box, embedder.image(png))]
            if text:
                rows.append((page, "figure", section, text, box, embedder.texts([(title, f"{section}\nPicture: {text}")])[0]))
            store.add_passages(doc, rows)
            progress(n, len(figures), "pictures")
        if figures:
            same_file(store, path, before, doc)
    store.finish_doc(doc, info["pages"], "done", info["note"], check=lambda: progress(len(todo) or 1, len(todo) or 1, "indexing"))
    counts = {}
    for status, _ in states:
        counts[status] = counts.get(status, 0) + 1
    return counts
