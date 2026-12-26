"""Files that real collections contain: every one must end with a status for each page, and none may stop the app."""
import io
import pathlib
import json
import time

import pikepdf
import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

from pdfrag.ingest import ingest
from pdfrag.store import Store
from test_ingest import Vectors

WORDS = "The valve must be closed before the cover of the pump is removed."


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "library.db")


def make(path, draw, size=(612, 792), pages=1):
    c = canvas.Canvas(str(path), pagesize=size)
    for i in range(pages):
        draw(c, i)
        c.showPage()
    c.save()
    return path


def states(store):
    return store.db.execute("SELECT docs.status, docs.pages, count(pages.page) FROM docs LEFT JOIN pages ON pages.doc = docs.id GROUP BY docs.id").fetchall()


def text(store):
    return " ".join(t for (t,) in store.db.execute("SELECT text FROM passages"))


def test_text_layers_in_other_scripts(store, tmp_path):
    for name in ("HeiseiMin-W3", "STSong-Light", "HYSMyeongJo-Medium"):
        pdfmetrics.registerFont(UnicodeCIDFont(name))

    def draw(c, i):
        if i in (0, 4):
            c.drawString(72, 700, WORDS)
            return
        c.setFont(("HeiseiMin-W3", "STSong-Light", "HYSMyeongJo-Medium")[i - 1], 12)
        for k in range(20):
            c.drawString(72, 700 - 20 * k, ("日本語の文章がここにあります。番号 12", "这里有一段中文文字。编号 34", "여기에 한국어 문장이 있습니다. 번호 56")[i - 1])
    got = ingest(store, Vectors(), make(tmp_path / "mixed.pdf", draw, pages=5))
    assert sum(got.values()) == 5 and "failed" not in got and "valve" in text(store)


@pytest.mark.parametrize("size", [(14400, 14400), (3370, 2384), (30, 30), (3, 3), (200, 14000)])
def test_page_sizes(store, tmp_path, size):
    def draw(c, i):
        c.setFont("Helvetica", max(1, min(size) / 60))
        c.drawString(size[0] / 20, size[1] / 2, WORDS)
        c.rect(size[0] / 10, size[1] / 10, size[0] / 5, size[1] / 5, fill=1)
    got = ingest(store, Vectors(), make(tmp_path / "size.pdf", draw, size))
    assert sum(got.values()) == 1 and states(store) == [("done", 1, 1)]


def test_turned_and_cropped_pages(store, tmp_path):
    f = make(tmp_path / "turned.pdf", lambda c, i: [c.drawString(72, 700 - 20 * k, WORDS) for k in range(12)], pages=4)
    with pikepdf.open(f, allow_overwriting_input=True) as pdf:
        for i, p in enumerate(pdf.pages):
            p.Rotate = 90 * i
            p.CropBox = [50, 300, 600, 760]
        pdf.save(f)
    got = ingest(store, Vectors(), f)
    assert got == {"text": 4} and text(store).count("valve must be closed") == 4 * 12


def test_passwords(store, tmp_path):
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.drawString(72, 700, WORDS)
    c.save()
    for name, user in (("open.pdf", ""), ("locked.pdf", "secret")):
        with pikepdf.open(buf) as pdf:
            pdf.save(tmp_path / name, encryption=pikepdf.Encryption(user=user, owner="owner"))
    assert ingest(store, Vectors(), tmp_path / "open.pdf") == {"text": 1}
    ingest(store, Vectors(), tmp_path / "locked.pdf")
    assert "password" in store.db.execute("SELECT note FROM docs WHERE status = 'failed'").fetchone()[0]


def test_a_password_once_entered_opens_the_file_and_its_like_until_it_is_removed(tmp_path, monkeypatch):
    from pdfrag import reader
    from pdfrag.app import App
    monkeypatch.setenv("PDFRAG_LLAMA", str(tmp_path / "llama-server"))
    reader.KEYS.clear()
    for k, word in enumerate(("secret", "secret", "other")):
        buf = io.BytesIO()
        c = canvas.Canvas(buf)
        c.drawString(72, 700, f"{WORDS} {k}")
        c.save()
        with pikepdf.open(buf) as pdf:
            pdf.save(tmp_path / f"{k}.pdf", encryption=pikepdf.Encryption(user=word, owner="owner"))
    app = App(tmp_path / "home")
    try:
        for k in range(3):
            assert ingest(app.store, Vectors(), tmp_path / f"{k}.pdf") == {"failed": 1}
        ids = {pathlib.Path(p).stem: i for i, p in app.store.db.execute("SELECT id, path FROM docs")}
        assert app.unlock(ids["0"], "Secret") == 0 == app.unlock(ids["0"], "") and reader.KEYS == {}
        assert app.unlock(ids["0"], "secret", others=True) == 2
        while not app.jobs.empty():
            assert ingest(app.store, Vectors(), app.jobs.get()) == {"text": 1}
        assert len(app.store.locked()) == 2 and not app.closed()
        done = [i for (i,) in app.store.db.execute("SELECT id FROM docs WHERE status = 'done' ORDER BY id")]
        assert app.picture(done[0], 1).startswith(b"\x89PNG")
        assert "secret" not in json.dumps(app.state(), default=str)
        app.close()
        assert not any(b"secret" in f.read_bytes() for f in (tmp_path / "home").rglob("*") if f.is_file())
        reader.KEYS.clear()
        app = App(tmp_path / "home")
        assert [d["closed"] for d in app.library() if d["status"] == "done"] == [True, True]
        with pytest.raises(reader.ReaderError):
            app.picture(done[0], 1)
        assert app.unlock(done[0], "wrong") == 0 and app.unlock(done[0], "secret") == 1
        assert sum(d["closed"] for d in app.library()) == 1 and app.unlock(done[1], "secret") == 1
        assert app.picture(done[0], 1).startswith(b"\x89PNG") and app.jobs.empty() and not app.closed()
        app.remove(done[:1])
        assert list(reader.KEYS) == ["secret"]
        app.remove(done[1:])
        assert reader.KEYS == {} and app.store.locked() == set()
    finally:
        app.close()
        reader.KEYS.clear()


def test_blank_pages_and_one_very_full_page(store, tmp_path):
    def draw(c, i):
        if i == 1:
            c.setFont("Helvetica", 2)
            for k in range(380):
                c.drawString(10, 780 - 2 * k, (WORDS + " ") * 9)
    t = time.time()
    got = ingest(store, Vectors(), make(tmp_path / "full.pdf", draw, pages=3))
    assert sum(got.values()) == 3 and text(store).count("valve") > 3000 and time.time() - t < 60


def test_long_document(store, tmp_path):
    t = time.time()
    got = ingest(store, Vectors(), make(tmp_path / "long.pdf", lambda c, i: c.drawString(72, 700, f"Page {i + 1}. {WORDS}"), pages=1500))
    assert got == {"text": 1500} and time.time() - t < 120


def test_damaged_page_inside_a_good_file(store, tmp_path):
    f = make(tmp_path / "part.pdf", lambda c, i: c.drawString(72, 700, f"Part {i}. {WORDS}"), pages=3)
    with pikepdf.open(f, allow_overwriting_input=True) as pdf:
        pdf.pages[1].Contents = pdf.make_stream(b"BT /F1 12 Tf (never closed Tj \xff\xfe q q q 1 0 0")
        pdf.pages[1].Resources = pikepdf.Dictionary()
        pdf.save(f)
    got = ingest(store, Vectors(), f)
    assert sum(got.values()) == 3 and got["text"] == 2 and "Part 2" in text(store)


def test_file_names(store, tmp_path):
    for name in ("Übersicht – été №5 (final) #2 100%.pdf", "日本.pdf", "a'b;c.pdf", "x" * 200 + ".pdf"):
        assert ingest(store, Vectors(), make(tmp_path / name, lambda c, i, n=name: c.drawString(72, 700, f"{len(n)} {WORDS}"))) == {"text": 1}
