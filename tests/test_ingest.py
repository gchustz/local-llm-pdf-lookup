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


def test_speckle_detection_and_smoothing_leaves_clean_pages_alone():
    from PIL import Image
    from pdfrag.reader import _noise_ratio, _smooth_speckled
    clean = Image.new("RGB", (200, 200), "white")
    assert _noise_ratio(clean) == 0.0
    assert _smooth_speckled(clean) is clean
    rng = np.random.default_rng(7)
    arr = np.where(rng.random((200, 200)) < 0.08, 0, 255).astype(np.uint8)
    speckled = Image.fromarray(arr).convert("RGB")
    assert _noise_ratio(speckled) > 0.04
    smoothed = _smooth_speckled(speckled)
    assert smoothed is not speckled and _noise_ratio(smoothed) < 0.005


def test_needs_close_reading_and_no_cpu_ocr_imports():
    import sys
    from types import SimpleNamespace
    from pdfrag.ingest import needs_close_reading
    p = SimpleNamespace(score=0.0, by_dir={})
    assert needs_close_reading(p, "ocr")
    assert needs_close_reading(p, "image-only")
    assert not needs_close_reading(p, "text")
    assert not needs_close_reading(p, "failed")
    assert "rapidocr" not in sys.modules and "onnxruntime" not in sys.modules


def test_figure_text_filtering():
    from pdfrag.enrich import _clean_figure_text
    soup = " ".join(["004 31 35633 04 26822 89"] * 12)
    assert _clean_figure_text(soup, "ocr") == ""
    assert _clean_figure_text("1061 | DK", "ocr") == ""
    assert _clean_figure_text("1061 | DK", "text") == ""
    assert _clean_figure_text("目 | 目=", "text") == ""
    assert _clean_figure_text("Plate 14. The Glass Shepherd.\nST | RING F", "text") == "Plate 14. The Glass Shepherd."
    chart = "Figure 2.6.\n0h | 1h | 2h | 3h | A (zero range) | 0.5 m | 1.0 m"
    assert _clean_figure_text(chart, "text") == chart


def test_geometry_ruled_table_rejects_notebook_lines_and_aligns_boxes():
    from PIL import Image, ImageDraw
    from pdfrag import layout, places

    # Uniform full-page lined notebook paper (18 evenly spaced horizontal rules, 0 vertical rules) -> NOT a ruled table
    nb = Image.new("RGB", (600, 800), "white")
    d = ImageDraw.Draw(nb)
    for k in range(18):
        y = 60 + k * 40
        d.line((40, y, 560, y), fill=(60, 60, 60), width=2)
    assert layout.has_ruled_table(nb)[0] is False

    # Genuine bordered table (5 horizontal rules + 3 vertical rules in top half) -> IS a ruled table
    tb = Image.new("RGB", (600, 800), "white")
    d = ImageDraw.Draw(tb)
    for y in (80, 120, 160, 200, 240):
        d.line((50, y, 550, y), fill="black", width=2)
    for x in (50, 250, 550):
        d.line((x, 80, x, 240), fill="black", width=2)
    has_tbl, top_half = layout.has_ruled_table(tb)
    assert has_tbl is True and top_half is True

    # Capacity-weighted line alignment maps short label+value lines and full-width prose to their physical boxes
    boxes = [
        (50.0, 60.0, 140.0, 72.0),   # short label (~15 chars)
        (50.0, 76.0, 140.0, 88.0),   # short value (~15 chars)
        (50.0, 120.0, 540.0, 132.0), # full-width line 1
        (50.0, 136.0, 540.0, 148.0), # full-width line 2
    ]
    part = "Bench Mark No. 1 is a cross chiselled upon the stone door sill of Mill No. 2 at elevation 412.7 feet above datum."
    text = f"Invoice Total Due: £2,580.00\n\n{part}"
    runs = layout.align_text_to_boxes(text, boxes)
    assert len(runs) >= 3
    found = places.find(part, runs)
    assert found and all(b[1] >= 115.0 for b in found)
    strong = places.holding(runs, found, ["412.7"])
    assert strong and strong[0][1] >= 130.0


def test_option_2b_html_table_merge_and_gated_rescan(store, tmp_path, monkeypatch):
    from pdfrag import enrich

    html = "<table><tr><th>Item</th><th>Price</th></tr><tr><td>Rope</td><td>£12.50</td></tr></table>"
    md = enrich.html_tables_to_markdown(html)
    assert len(md) == 1 and "| Rope | £12.50 |" in md[0]
    merged = enrich._merge_text_and_table("Summary note below.", html, top_first=True)
    assert merged.startswith("| Item | Price |") and merged.endswith("Summary note below.")
    # Deduplicates when text already contains the table words
    assert enrich._merge_text_and_table("Item Price Rope £12.50", html) == "Item Price Rope £12.50"

    assert enrich._unseen_word_share("Bench Mark cross stone door sill", "Bench Mark cross stone door sill") == 0.0
    assert enrich._unseen_word_share("brass plate Orleans Fulton Iowa", "stone door sill Corriwen Pellam") > 0.8

    # End-to-end Option 2b routing with fake Ocr + fake Chat + fake Reader
    doc = store.add_doc("sha-2b", tmp_path / "bundle.pdf", "Bundle")
    store.add_page(doc, 1, "ocr", "", "", (612.0, 792.0), 0.0, True)  # noisy prose -> stays GLM-OCR
    store.add_page(doc, 2, "ocr", "", "", (612.0, 792.0), 0.0, True)  # clean ruled table ALREADY read by GLM-OCR -> skips Gemma
    store.add_page(doc, 3, "ocr", "", "", (612.0, 792.0), 0.0, True)  # clean ruled table missed by GLM-OCR -> accepts faithful Gemma table
    store.add_page(doc, 4, "ocr", "", "", (612.0, 792.0), 0.0, True)  # clean ruled table missed by GLM-OCR -> rejects hallucinated Gemma
    store.finish_doc(doc, 4)

    lboxes = [(50.0, 100.0 + 20.0 * k, 520.0, 114.0 + 20.0 * k) for k in range(5)]

    class FakeReader:
        def __init__(self, path): pass
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def scan_info(self, i):
            return {
                "jpegs": [f"pg{i + 1}".encode()],
                "noisy": i == 0,
                "tilt": 0.0,
                "gaps": [],
                "has_table": i in (1, 2, 3),
                "table_top": False,
                "line_boxes": lboxes,
                "pw": 612.0,
                "ph": 792.0,
            }
        def scan(self, i, *_): return [f"pg{i + 1}".encode()]
        def crop(self, i, *_): return b"PNG", ""

    class FakeOcr:
        def read(self, img, prompt="Text Recognition:", **_):
            pg = img.decode()
            if pg == "pg1":
                return "Bench Mark No. 1 is a cross chiselled upon the stone door sill at 412.7 feet."
            if pg == "pg2":
                return "<table><tr><th>Code</th><th>Total</th></tr><tr><td>INV-7405</td><td>£2,580.00</td></tr></table>" if "Table" in prompt else "Invoice summary for Hollin Ridge Joinery."
            if pg == "pg3":
                return "" if "Table" in prompt else "Invoice summary for Brannock Hardwoods timber supply schedule."
            if pg == "pg4":
                return "" if "Table" in prompt else "Survey notes for Corriwen Falls town clerk Pellam County."
            return ""

    class FakeChat:
        sees = True
        calls = []
        def ask(self, msgs, **_):
            b64 = msgs[0]["content"][0]["image_url"]["url"].split(",")[1]
            pg = __import__("base64").b64decode(b64).decode()
            self.calls.append(pg)
            if pg == "pg3":
                return "Invoice summary for Brannock Hardwoods timber supply schedule.\n\n| Code | Total |\n| --- | --- |\n| INV-7405 | £1,450.00 |"
            if pg == "pg4":
                return "Orleans Fulton Iowa Brass Plate Invented prose.\n\n| Lot | Owner |\n| --- | --- |\n| 17 | Fake |"
            return ""

    monkeypatch.setattr(enrich, "Reader", FakeReader)
    chat = FakeChat()
    enrich.rescan(store, Vectors(), chat, doc, ocr=FakeOcr())

    # Page 1 (noisy) and Page 2 (GLM-OCR already read table) never sent to Gemma; pages 3 and 4 checked by Gemma
    assert chat.calls == ["pg3", "pg4"]
    pages = dict(store.db.execute("SELECT page, text FROM pages WHERE doc = ?", (doc,)))
    assert "412.7" in pages[1] and "stone door sill" in pages[1]
    assert "| INV-7405 | £2,580.00 |" in pages[2]
    assert "| INV-7405 | £1,450.00 |" in pages[3]
    assert "Orleans" not in pages[4] and "Corriwen Falls" in pages[4]
    # Exact highlight runs saved for every scanned page
    assert store.db.execute("SELECT count(*) FROM lines WHERE doc = ?", (doc,)).fetchone()[0] == 4
    assert store.db.execute("SELECT count(*) FROM pages WHERE doc = ? AND close = 1", (doc,)).fetchone()[0] == 0


def test_join_strips_and_scan_plan():
    from pdfrag.enrich import _join_strips, _scan_plan
    joined = _join_strips([
        "First line of text here.\nShared boundary sentence at the seam.",
        "Shared boundary sentence at the seam.\nSecond strip continues cleanly.",
    ])
    assert joined.count("Shared boundary sentence") == 1
    assert "Second strip continues cleanly." in joined
    # Multi-column broadsheet splits by columns without over-splitting clean columns vertically
    parts, gaps, _ = _scan_plan("x" * 10000, 0.88, ('[[20, 100, 190, 112, "a"], [220, 100, 390, 112, "b"], [420, 100, 580, 112, "c"], [610, 100, 770, 112, "d"]]', 791.0, 1134.0))
    assert len(gaps) == 3 and parts == 1
    # Degraded low-score scan gets 3-4 strips; clean dense numeric scan stays 1 strip (relies on _verify_numbers, avoiding seam cuts)
    assert _scan_plan("word " * 100, 0.78, None)[0] == 3
    assert _scan_plan("word " * 600, 0.78, None)[0] == 4
    assert _scan_plan(" ".join(str(i) for i in range(40)), 0.96, None)[0] == 1
    assert _scan_plan("plain prose " * 50, 0.96, None)[0] == 1


def test_verify_numbers_disagreement_and_patching():
    from pdfrag.enrich import _find_number_disagreements, _verify_numbers

    # Local context picks Section 18 (not Section 14) in the same paragraph, catches invoice code + time colon, skips OCR garbles (7:3O, 3.l)
    runs = [
        [40.0, 100.0, 500.0, 114.0, "written notice under Section 19 for paving, snow clearance, or utility work."],
        [40.0, 130.0, 420.0, 144.0, "Please quote invoice number INV-7405 on all transfers. Met at 7:3O P.M. under Section 3.l."],
        [40.0, 160.0, 300.0, 174.0, "Adjourned at 8:55 P.M. Margin note on card 27."],
    ]
    text = (
        "Subletting is governed under Section 14. Landlord may suspend access on written notice under Section 18 for paving, snow clearance, or utility work.\n"
        "Please quote invoice number INV-7425 on all transfers. Met at 7:30 P.M. under Section 3.1.\n"
        "Adjourned at 8.55 P.M. Margin note on card 21."
    )
    ds = _find_number_disagreements(runs, text, 612.0, 792.0)
    pairs = [(gt, rt) for _, _, _, gt, rt, _ in ds]
    assert ("18", "19") in pairs
    assert ("14", "19") not in pairs
    assert ("INV-7425", "INV-7405") in pairs
    assert ("8.55", "8:55") in pairs
    assert ("21", "27") in pairs
    # OCR garbles (7:3O, 3.l) are skipped
    assert not any(rt in ("7:3O", "3.l") for _, rt in pairs)

    class FakeReader:
        def crop(self, page_idx, box, *args):
            return b"PNG", ""

    class FakeChat:
        def ask(self, msgs, max_tokens=24):
            prompt = msgs[0]["content"][1]["text"]
            if "INV-7405" in prompt:
                return "INV-7405"
            if "'19'" in prompt:
                return "19"
            if "8:55" in prompt:
                return "8:55 P.M."  # model appends unit -> parser extracts 8:55
            if "'27'" in prompt:
                return "21"  # confirms vision reading -> keeps 21
            return ""

    fixed = _verify_numbers(FakeChat(), FakeReader(), 0, text, runs, 612.0, 792.0)
    assert "under Section 14." in fixed
    assert "under Section 19 for paving" in fixed
    assert "INV-7405" in fixed and "INV-7425" not in fixed
    assert "Adjourned at 8:55 P.M." in fixed
    assert "Margin note on card 21." in fixed


def test_verify_proper_names_disagreement_and_garble_skip():
    from pdfrag.enrich import _find_name_disagreements, _verify_numbers

    runs = [
        [40.0, 100.0, 500.0, 114.0, "Syndic Fenn's been rowing out to pay the Sedge Widow."],
        [40.0, 130.0, 420.0, 144.0, "Korvane T35e Service Bullotins - Brake System"],
    ]
    text = (
        "| 14 | Synde Fenn's been rowing out to pay the Sedge Widow. |\n"
        "Korvane T350 Service Bulletins - Brake System"
    )
    ds = _find_name_disagreements(runs, text, 612.0, 792.0)
    pairs = [(gt, rt) for _, _, _, gt, rt, _ in ds]
    assert ("Synde", "Syndic") in pairs
    assert ("Bulletins", "Bullotins") not in pairs  # line with OCR garble T35e skipped

    class FakeReader:
        def crop(self, page_idx, box, *args):
            return b"PNG", ""

    class FakeChat:
        def ask(self, msgs, max_tokens=24):
            return "Syndic" if "Syndic" in msgs[0]["content"][1]["text"] else ""

    fixed = _verify_numbers(FakeChat(), FakeReader(), 0, text, runs, 612.0, 792.0, score=0.98)
    assert "Syndic Fenn's been rowing" in fixed
    assert "Service Bulletins" in fixed


def test_normalize_ocr_tokens():
    from pdfrag.enrich import _normalize_ocr_tokens

    raw = "Roll dl2 for weather, 2dl0 for gold, ld4 hours and ld6 shillings. Lot 5o00 cost 1l2 dollars. Old model."
    fixed, count = _normalize_ocr_tokens(raw)
    assert count == 6
    assert fixed == "Roll d12 for weather, 2d10 for gold, 1d4 hours and 1d6 shillings. Lot 5000 cost 112 dollars. Old model."


def test_needs_table_fallback():
    from pdfrag.enrich import _needs_table_fallback

    clean_two = "| a | b |\n| --- | --- |\n| 1 | x |\n\nHeading\n\n| c | d |\n| --- | --- |\n| 2 | y |"
    assert not _needs_table_fallback(clean_two, expected_tables=2)
    assert _needs_table_fallback("| a | b |\n| --- | --- |\n| 1 | x |", expected_tables=2)
    assert _needs_table_fallback("plain text without pipes", expected_tables=1)
    flattened = "| a | b |\n| --- | --- |\n| 1 | x |\n\n7 Gilded Mermaid 8 Hungry Lantern 9 Wobbly Gannet"
    assert _needs_table_fallback(flattened, expected_tables=1)
    bare_rows = "12 First rumour\n13 Second rumour\n14 Third rumour\n\n| a | b |\n| --- | --- |\n| 1 | x |"
    assert _needs_table_fallback(bare_rows, expected_tables=1)


def test_ruled_table_clusters():
    from PIL import Image, ImageDraw
    from pdfrag import layout

    im = Image.new("RGB", (600, 800), (255, 255, 255))
    draw = ImageDraw.Draw(im)
    # Draw two stacked ruled tables separated by 180 px
    for base_y in (80, 420):
        for dy in range(0, 160, 32):
            draw.line((50, base_y + dy, 550, base_y + dy), fill=(0, 0, 0), width=2)
    n_tables, top = layout.ruled_table_clusters(im, (), 612.0, 792.0)
    assert n_tables == 2
    assert top is True


def test_restore_scan_headings():
    from pdfrag import layout

    boxes = [
        (50.0, 60.0, 420.0, 86.0),   # 26 pt H1
        (50.0, 92.0, 220.0, 114.0),  # 22 pt wrapped line 2
        (50.0, 140.0, 320.0, 152.0), # 12 pt byline
        (50.0, 185.0, 260.0, 205.0), # 20 pt H2
        (50.0, 215.0, 520.0, 229.0), # 14 pt body
        (50.0, 232.0, 520.0, 246.0), # 14 pt body
        (50.0, 250.0, 520.0, 264.0), # 14 pt body
        (50.0, 270.0, 180.0, 284.0), # 14 pt salutation
        (50.0, 290.0, 120.0, 304.0), # 14 pt "Yes"
    ]
    plain = (
        "Gullwrack Props Pack\n"
        "(Table Edition)\n\n"
        "Nell Quarrie · 2019-09-14\n\n"
        "Letters\n\n"
        "Dear Mags,\n\n"
        "Yes\n\n"
        "This is a complete body sentence that should never become a heading."
    )
    restored = layout.restore_scan_headings(plain, boxes)
    assert restored.startswith("# Gullwrack Props Pack (Table Edition)")
    assert "\n## Letters\n" in restored
    assert "# Dear Mags," not in restored
    assert "# Yes" not in restored
    assert "# This is a complete" not in restored
    # Already-headed text is returned untouched
    already = "# Existing Title\n\nBody text."
    assert layout.restore_scan_headings(already, boxes) == already


def test_card_protects_scanned_page1_h1_title(tmp_path):
    from pdfrag import enrich
    from pdfrag.store import Store

    class DummyEmb:
        def texts(self, items):
            return [__import__("numpy").zeros(4, dtype="float32") for _ in items]

    class FakeChat:
        def ask(self, *_a, **_kw):
            return {
                "title": "Letter One: Tobiah Grell to his sister",
                "kind": "Tabletop RPG Props",
                "date": "2019-09-14",
                "about": "Props pack.",
                "topics": ["letters"],
                "replaces": "",
            }

    s = Store(tmp_path / "t.db")
    doc = s.add_doc("h1", tmp_path / "handouts.pdf", "handouts")
    s.add_page(doc, 1, "ocr", "# Gullwrack Props Pack: Letters, Posters & Notices\n\n## Letter One: Tobiah Grell to his sister\n\nBody.", "read closely", (612, 792), 1.0, False)
    s.finish_doc(doc, 1)
    enrich.card(s, DummyEmb(), FakeChat(), doc)
    title, card_json = s.db.execute("SELECT title, card FROM docs WHERE id = ?", (doc,)).fetchone()
    assert title == "Gullwrack Props Pack: Letters, Posters & Notices"
    assert __import__("json").loads(card_json)["title"] == title


def test_pictures_clock_closeup_and_stuck_guard(tmp_path, monkeypatch):
    import io
    from PIL import Image
    from pdfrag import enrich
    from pdfrag.store import Store

    buf = io.BytesIO()
    Image.new("RGB", (200, 200), (240, 240, 240)).save(buf, "PNG")
    png_bytes = buf.getvalue()

    class FakeReader:
        def __init__(self, path): pass
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def crop(self, *_a): return png_bytes, ""

    class DummyEmb:
        def texts(self, items):
            return [__import__("numpy").zeros(4, dtype="float32") for _ in items]

    calls = []

    class FakeChat:
        def ask(self, msgs, max_tokens=500, check=None):
            assert check is not None
            content = msgs[0]["content"]
            prompt = content[-1]["text"]
            n_imgs = sum(1 for c in content if c["type"] == "image_url")
            calls.append((n_imgs, prompt[:24]))
            if prompt.startswith("Look ONLY at the clock"):
                return "1. IV\n2. II\n3. 4:10 (four ten)"
            return "A lighthouse room with a round wall clock showing Roman numerals."

    monkeypatch.setattr(enrich, "Reader", FakeReader)
    monkeypatch.setattr(enrich, "with_legend", lambda db, doc, page, box: box)
    s = Store(tmp_path / "p.db")
    doc = s.add_doc("p1", tmp_path / "comic.pdf", "Comic")
    s.add_page(doc, 1, "text", "", "", (612, 792), 1.0, False)
    vec = DummyEmb().texts([0])[0]
    s.add_passages(doc, [(1, "picture", "", "", [10.0, 10.0, 210.0, 210.0], vec)])
    s.finish_doc(doc, 1)

    enrich.pictures(s, DummyEmb(), FakeChat(), doc)
    assert len(calls) == 2
    assert calls[0][0] == 1
    assert calls[1][0] == 5  # whole picture + 4 overlapping quadrants for dial-anchored clock close-up
    stored = s.db.execute("SELECT text FROM passages WHERE doc = ? AND kind = 'figure'", (doc,)).fetchone()[0]
    assert "4:10" in stored and "Close-up clock reading:" in stored


def test_ruled_table_clusters_booktabs_skew_and_stamp():
    from PIL import Image, ImageDraw
    from pdfrag import layout

    # 1-degree tilted single crisp header rule (booktabs / short continuation table) with an overlapping small red stamp box
    im = Image.new("RGB", (600, 800), (255, 255, 255))
    draw = ImageDraw.Draw(im)
    draw.line((40, 80, 560, 89), fill=(25, 35, 55), width=2)  # ~1 deg tilted slate-blue header rule
    stamp_box = (120.0, 220.0, 460.0, 360.0)  # small stamp (< 20% of page)
    n_tables, top = layout.ruled_table_clusters(im, [stamp_box], 612.0, 792.0)
    assert n_tables == 1
    assert top is True

    # Uniform faint lined notebook paper must still be rejected
    nb = Image.new("RGB", (600, 800), (255, 255, 255))
    ndraw = ImageDraw.Draw(nb)
    for y in range(60, 740, 28):
        ndraw.line((30, y, 570, y), fill=(195, 205, 220), width=1)
    assert layout.ruled_table_clusters(nb, (), 612.0, 792.0)[0] == 0


def test_looks_like_figure_accepts_sparse_monochrome_line_chart():
    from PIL import Image, ImageDraw
    from pdfrag import layout

    # Sparse monochrome line chart (y-axis + x-axis + trend line) must be kept as a figure
    im = Image.new("RGB", (600, 800), (255, 255, 255))
    draw = ImageDraw.Draw(im)
    draw.line((120, 260, 120, 440), fill=(0, 0, 0), width=2)  # vertical y-axis
    draw.line((120, 440, 500, 440), fill=(0, 0, 0), width=2)  # horizontal x-axis
    draw.line((140, 290, 480, 400), fill=(0, 0, 0), width=2)  # downward trend line
    assert layout._looks_like_figure(im, (90.0, 240.0, 520.0, 460.0), 612.0, 792.0) is True


def test_clean_pic_ocr_and_pictures_merges_labels(tmp_path, monkeypatch):
    import io
    from PIL import Image
    from pdfrag import enrich
    from pdfrag.store import Store

    assert enrich._clean_pic_ocr("```markdown\n```") == ""
    assert enrich._clean_pic_ocr("NO TEXT") == ""
    assert enrich._clean_pic_ocr("100") == ""
    assert enrich._clean_pic_ocr("BAY A\nHalVORine 12 mg tabs\nBAY B\nHalVERine 25 g sachets\nBAY A") == (
        "BAY A | HalVORine 12 mg tabs | BAY B | HalVERine 25 g sachets"
    )

    # Wide landscape figure (1000x700) splits into 2 overlapping halves for ocr_pictures, then merges into pictures().
    buf = io.BytesIO()
    Image.new("RGB", (1000, 700), (245, 245, 245)).save(buf, "PNG")
    png_bytes = buf.getvalue()

    class FakeReader:
        def __init__(self, path): pass
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def crop(self, *_a): return png_bytes, ""

    class FakeOcr:
        def __init__(self):
            self.calls = 0
        def read(self, jpg, **_kw):
            self.calls += 1
            return "BAY A\nHalVORine 12 mg" if self.calls == 1 else "BAY B\nHalVERine 25 g sachets"

    class DummyEmb:
        def texts(self, items):
            return [__import__("numpy").zeros(4, dtype="float32") for _ in items]

    prompts = []

    class FakeChat:
        def ask(self, msgs, max_tokens=500, check=None):
            prompts.append(msgs[0]["content"][-1]["text"])
            return "A medicine cupboard with Bay A and Bay B."

    monkeypatch.setattr(enrich, "Reader", FakeReader)
    monkeypatch.setattr(enrich, "with_legend", lambda db, doc, page, box: box)
    s = Store(tmp_path / "m.db")
    doc = s.add_doc("m1", tmp_path / "formulary.pdf", "Formulary")
    s.add_page(doc, 1, "text", "Body", "", (612, 792), 1.0, False)
    vec = DummyEmb().texts([0])[0]
    s.add_passages(doc, [(1, "picture", "Safety", "", [20.0, 20.0, 520.0, 370.0], vec)])
    s.finish_doc(doc, 1)

    fake_ocr = FakeOcr()
    enrich.ocr_pictures(s, fake_ocr, doc)
    assert fake_ocr.calls == 2  # wide landscape split into left/right halves
    enrich.pictures(s, DummyEmb(), FakeChat(), doc)
    stored = s.db.execute("SELECT text FROM passages WHERE doc = ? AND kind = 'figure'", (doc,)).fetchone()[0]
    assert "HalVERine 25 g sachets" in stored
    assert "HalVERine 25 g sachets" in prompts[0]


def test_read_scan_does_not_mutate_digital_page_with_large_cover_image(monkeypatch):
    from types import SimpleNamespace
    from PIL import Image
    from pdfrag import layout, reader

    worker = reader._Worker.__new__(reader._Worker)
    worker.pdf = [object()]
    fake_raw = layout.Page.__new__(layout.Page)
    fake_raw.frame = SimpleNamespace(w=612.0, h=792.0)
    fake_raw.w, fake_raw.h = 612.0, 792.0
    fake_raw.by_dir = {0: [layout.Seg(50, 50, 350, 66, 64, 14, "Upstairs at the Kettle 2023-09-18 by Rafferty Nkemelu")]}
    fake_raw.letters = 53
    fake_raw.score = 1.0
    fake_raw.across, fake_raw.down, fake_raw.fills, fake_raw.figs = [], [], [], []
    # 62% cover illustration on a born-digital page must NOT trigger OCR override or wipe fake_raw.by_dir
    fake_raw.images = [(60.0, 140.0, 550.0, 750.0)]

    monkeypatch.setattr(layout, "Page", lambda _p: fake_raw)
    monkeypatch.setattr(worker, "notes", lambda _i, _f: [])
    monkeypatch.setattr(worker, "render", lambda _i, dpi=150: (Image.new("RGB", (600, 800), (255, 255, 255)), dpi / 72))
    raw, status, _ = worker.page(0)
    assert status == "text"
    assert raw.by_dir[0][0].text == "Upstairs at the Kettle 2023-09-18 by Rafferty Nkemelu"
