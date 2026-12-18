"""Real PDFs through the real reader and store, with made-up vectors in place of the embedding model."""
import numpy as np
import pytest
from reportlab.pdfgen import canvas

from pdfrag.ingest import ingest
from pdfrag.store import Store


class Vectors:
    def texts(self, items):
        v = np.random.default_rng(len(items)).normal(size=(len(items), 768)).astype(np.float32)
        return v / np.linalg.norm(v, axis=1, keepdims=True)

    def image(self, _):
        return self.texts([0])[0]

    def query(self, _):
        return self.texts([0])[0]

    def free(self, _):
        return True

    def close(self):
        pass


def pdf(path, *pages):
    c = canvas.Canvas(str(path))
    for text in pages:
        c.setFont("Helvetica", 12)
        for k, line in enumerate(text.split("\n")):
            c.drawString(72, 720 - 16 * k, line)
        c.showPage()
    c.save()
    return path


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "library.db")


def test_changed_file_replaces_its_old_version_and_keeps_the_read_mark(store, tmp_path):
    f = pdf(tmp_path / "manual.pdf", "The oil capacity of the pump is nine litres in total.")
    assert ingest(store, Vectors(), f) == {"text": 1}
    with store.db as db:
        db.execute("UPDATE docs SET read = 0")
    assert ingest(store, Vectors(), f) is None
    pdf(f, "The oil capacity of the pump is fourteen litres in total.")
    ingest(store, Vectors(), f)
    assert store.db.execute("SELECT read FROM docs").fetchall() == [(0,)]
    text = " ".join(t for (t,) in store.db.execute("SELECT text FROM passages"))
    assert "fourteen" in text and "nine" not in text


def test_moved_file_is_not_indexed_twice(store, tmp_path):
    f = pdf(tmp_path / "a.pdf", "One page with a few words on it.")
    ingest(store, Vectors(), f)
    g = f.rename(tmp_path / "b.pdf")
    assert ingest(store, Vectors(), g) is None
    assert store.db.execute("SELECT path FROM docs").fetchall() == [(str(g),)]


def test_broken_and_empty_files_end_with_a_reason(store, tmp_path):
    for name, data in (("empty.pdf", b""), ("text.pdf", b"hello"), ("cut.pdf", pdf(tmp_path / "x.pdf", "words " * 12).read_bytes()[:300])):
        f = tmp_path / name
        f.write_bytes(data)
        ingest(store, Vectors(), f)
        status, note = store.db.execute("SELECT status, note FROM docs WHERE path = ?", (str(f),)).fetchone()
        assert status == "failed" and note, name


def test_page_in_another_script_does_not_stop_the_book(store, tmp_path):
    """Other languages are not a goal, but a stray page must not break anything."""
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (1240, 1754), "white")
    d = ImageDraw.Draw(im)
    for k in range(12):  # shapes that no recogniser knows, like an unknown script
        for j in range(9):
            x, y = 120 + 110 * j, 150 + 120 * k
            d.arc((x, y, x + 70, y + 60), 30 * j, 200 + 20 * k, fill="black", width=6)
            d.line((x, y + 40, x + 60, y + 10 * (j % 4)), fill="black", width=5)
    im.save(tmp_path / "scan.png")
    f = tmp_path / "mixed.pdf"
    c = canvas.Canvas(str(f))
    c.drawString(72, 720, "An ordinary English page comes first in this book.")
    c.showPage()
    c.drawImage(str(tmp_path / "scan.png"), 0, 0, 595, 842)
    c.showPage()
    c.drawString(72, 720, "And another English page comes last in this book.")
    c.save()
    got = ingest(store, Vectors(), f)
    assert sum(got.values()) == 3 and got["text"] == 2 and "failed" not in got


def test_readers_stay_and_change_files(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from pdfrag.reader import ReaderError, Readers
    paths = [tmp_path / f"{n}.pdf" for n in range(5)]
    for n, p in enumerate(paths):
        pdf(p, f"This is file number {n} and nothing else.")
    readers = Readers(most=2)
    words = lambda r: " ".join(t for _, t in r.runs(0))
    with ThreadPoolExecutor(6) as pool:
        out = list(pool.map(lambda k: readers.use(paths[k % 5], words), range(30)))
    assert all(f"number {k % 5} " in t for k, t in enumerate(out))
    assert len(readers.free) == 2 and not readers.busy
    ours = {r.proc.pid for _, r in readers.free}
    (tmp_path / "bad.pdf").write_bytes(b"no PDF at all")
    for bad in (tmp_path / "bad.pdf", tmp_path / "gone.pdf"):
        with pytest.raises(ReaderError):
            readers.use(bad, words)
    assert "number 3" in readers.use(paths[3], words) and not readers.busy
    readers.let_go(paths[3])
    assert all(p != str(paths[3]) for (p, _), _ in readers.free)
    kept = [r for _, r in readers.free]
    readers.close()
    assert ours and not any(r.proc.is_alive() for r in kept)
