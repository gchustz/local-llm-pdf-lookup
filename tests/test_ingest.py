"""Real PDFs through the real reader and store, with made-up vectors in place of the embedding model."""
import hashlib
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
    # Deduplicates when text already contains a Markdown pipe table; upgrades flattened plain lines to the Markdown table.
    assert enrich._merge_text_and_table("| Item | Price |\n| --- | --- |\n| Rope | £12.50 |", html) == "| Item | Price |\n| --- | --- |\n| Rope | £12.50 |"
    upgraded = enrich._merge_text_and_table("Item Price Rope £12.50\n\nBody note below.", html)
    assert "| Item | Price |" in upgraded and "| Rope | £12.50 |" in upgraded and "Body note below." in upgraded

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
    import io, math
    from PIL import Image, ImageDraw
    from pdfrag import clock, enrich
    from pdfrag.store import Store

    def draw_clock(hh, mm, one_hand=False):
        im = Image.new("RGB", (240, 240), (235, 232, 224))
        dr = ImageDraw.Draw(im)
        cx, cy, r = 120, 120, 76
        dr.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(250, 248, 242), outline=(25, 25, 25), width=5)
        ah = math.radians(((hh % 12) + mm / 60.0) * 30.0)
        am = math.radians(mm * 6.0)
        dr.line([cx, cy, cx + 0.48 * r * math.sin(ah), cy - 0.48 * r * math.cos(ah)], fill=(25, 25, 25), width=7)
        if not one_hand:
            dr.line([cx, cy, cx + 0.72 * r * math.sin(am), cy - 0.72 * r * math.cos(am)], fill=(25, 25, 25), width=4)
        dr.ellipse([cx - 5, cy - 5, cx + 5, cy + 5], fill=(25, 25, 25))
        b = io.BytesIO()
        im.save(b, "PNG")
        return b.getvalue()

    clock_png = draw_clock(4, 10)
    gauge_png = draw_clock(4, 10, one_hand=True)

    class FakeReader:
        def __init__(self, path): pass
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def crop(self, _pg, _box, _rot, size):
            return (clock_png if size == 512 else clock_png), ""

    class DummyEmb:
        def texts(self, items):
            return [__import__("numpy").zeros(4, dtype="float32") for _ in items]

    calls = []

    class FakeChat:
        def ask(self, msgs, schema=None, max_tokens=500, check=None):
            assert check is not None
            content = msgs[0]["content"]
            prompt = content[-1]["text"]
            n_imgs = sum(1 for c in content if c["type"] == "image_url")
            calls.append((n_imgs, bool(schema), prompt[:24]))
            if schema is clock.CLOCK_GRID_SCHEMA:
                return {"has_clock": True, "cells": ["C3"]}
            if schema is clock.CLOCK_CONFIRM_SCHEMA:
                return {"has_clock": True}
            return "A lighthouse room with a round wall clock. Its hands point to 2:20."

    monkeypatch.setattr(enrich, "Reader", FakeReader)
    monkeypatch.setattr(enrich, "with_legend", lambda db, doc, page, box: box)
    s = Store(tmp_path / "p.db")
    doc = s.add_doc("p1", tmp_path / "comic.pdf", "Comic")
    s.add_page(doc, 1, "text", "", "", (612, 792), 1.0, False)
    vec = DummyEmb().texts([0])[0]
    s.add_passages(doc, [(1, "picture", "", "", [10.0, 10.0, 210.0, 210.0], vec)])
    s.finish_doc(doc, 1)

    enrich.pictures(s, DummyEmb(), FakeChat(), doc)
    assert len(calls) == 3
    assert all(n == 1 for n, _, _ in calls)
    stored = s.db.execute("SELECT text FROM passages WHERE doc = ? AND kind = 'figure'", (doc,)).fetchone()[0]
    assert stored.endswith("Close-up clock reading: 4:10")
    assert "2:20" not in stored

    # Ambiguous / single-hand clock crop withholds cleanly as "not certain" instead of guessing.
    assert clock.read_clock_geom(clock_png) == "4:10"
    assert clock.read_clock_geom(gauge_png) is None
    assert clock.read_clock_geom(draw_clock(11, 20)) == "11:20"
    assert clock.read_clock_geom(draw_clock(7, 45)) == "7:45"
    assert clock.read_clock_geom(draw_clock(12, 0)) is None  # overlapping hands withheld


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
    assert enrich._clean_pic_ocr("[Signature]\n[Date]\n[Company Name]\n[Address]\n[Phone Number]") == ""
    assert enrich._clean_pic_ocr("ther\nhim.") == ""
    assert enrich._clean_pic_ocr("XII I II III IV V VI VII VIII XIX") == "XII I II III IV V VI VII VIII XIX"
    assert enrich._clean_pic_ocr("Sea\nDri\nea\nDrift") == "Sea | Drift"
    assert enrich._clean_pic_ocr("BAY A\nHalVORine 12 mg tabs\nBAY B\nHalVERine 25 g sachets\nBAY A") == (
        "BAY A | HalVORine 12 mg tabs | BAY B | HalVERine 25 g sachets"
    )
    assert enrich._clean_pic_ocr("Harrowme\nTime (d\narrowmere Bay\nTime (days)") == "Harrowmere Bay | Time (days)"
    assert enrich._clean_pic_ocr("PAID 18/0\n8/06/24\nDK") == "PAID 18/06/24 | DK"
    assert enrich._clean_pic_ocr("0 h\n1 h\n10 h\n11 h\nFile IR-3\nFile IR-3S") == "0 h | 1 h | 10 h | 11 h | File IR-3 | File IR-3S"
    assert enrich._clean_pic_ocr("GULLWRACK HARBOUR\nHarbourmaster's Stairs\n£5 ON THE DOOR\nDOORS 7.30") == (
        "GULLWRACK HARBOUR | Harbourmaster's Stairs | £5 ON THE DOOR | DOORS 7.30"
    )
    assert enrich._clean_pic_ocr("Unit 4\nit 4\nTarget trough range 2.0 - 6.0 mg/L\n.0 - 6.0 mg/L") == (
        "Unit 4 | Target trough range 2.0 - 6.0 mg/L"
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

    # Plain-prose OCR hallucinations (lone words like "Bacteria" or wordless-panel captions) are withheld from the prompt
    # and dropped unless the picture description independently quotes them; genuine quoted labels are kept.
    assert not enrich._confirm_pic_ocr("Rain on the ground | Hand gripping a pole | Window view of water", "A silent comic panel in the rain with no text.")
    assert not enrich._confirm_pic_ocr("Graph showing a curve that decreases as the volume increases.", 'A chart with axes "Time" and "Concentration".')
    assert not enrich._confirm_pic_ocr("Uni | nit 4", "A company annual report cover.")
    assert enrich._confirm_pic_ocr("Fennel seed | Smoked paprika | Orange zest", 'Spice jars labelled "Fennel seed", "Smoked paprika", and "Orange zest".')
    assert enrich._confirm_pic_ocr("XII I II III IV V VI VII VIII XIX", "A lighthouse clock face with Roman numerals.")
    s.add_passages(doc, [(1, "picture", "Bowls", "", [20.0, 400.0, 300.0, 650.0], vec)])
    s.finish(doc, "pic_ocr", "1 [20.0, 400.0, 300.0, 650.0]", "Bacteria")
    enrich.pictures(s, DummyEmb(), FakeChat(), doc)
    bowl_txt = s.db.execute("SELECT text FROM passages WHERE doc = ? AND kind = 'figure' AND box = '[20.0, 400.0, 300.0, 650.0]'", (doc,)).fetchone()[0]
    assert "Bacteria" not in bowl_txt
    assert "Bacteria" not in prompts[-1]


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


def test_v16_single_col_cell_band_merge_noisy_dates_and_picture_captions(tmp_path, monkeypatch):
    from pdfrag import document, enrich
    from pdfrag.store import Store

    # 1. Single-column bordered cells stay plain text instead of fragmenting into 1-column tables.
    md = "# Wanted Poster\n\nReward\n\n| 200 gold crowns, paid in full on delivery |\n\nDeliver him to\n\n| The Reeve's Hall |"
    blks = document.from_markdown(md)
    assert not any(b.kind == "table" for b in blks)
    joined = "\n".join(b.text for b in blks)
    assert "200 gold crowns" in joined and "Reeve's Hall" in joined

    # 2. _merge_missing_band prepends missing top/caption lines without duplicating existing lines,
    #    and inserts a top-band footnote right after a leading Markdown table to keep reading order.
    base = "Notes on sampling and interpretation\n\nSerum samples are collected in gel tubes."
    band = "Creatinine, serum 45-110\nPotassium, serum 3.5-5.1\nNotes on sampling and interpretation"
    merged = enrich._merge_missing_band(base, band, position="top_gap")
    assert merged.startswith("Creatinine, serum 45-110") and merged.count("Notes on sampling") == 1
    tbl_base = "| Code | Qty |\n| --- | --- |\n| A1 | 2 |\n\nNotes below."
    tbl_merged = enrich._merge_missing_band(tbl_base, "FSC Mix 70% applies to code A1.", position="top")
    assert tbl_merged.startswith("| Code | Qty |") and tbl_merged.index("FSC Mix 70%") < tbl_merged.index("Notes below.")

    # 2b. _format_radial_reading normalizes spaced ranges and derives anticlockwise/clockwise deterministically from 0 h / 3 h positions.
    rad = enrich._format_radial_reading("1. Range: 0 h - 11 h\n2. 0 h sits at the top; 3 h sits on the left.\n3. clockwise")
    assert "0-11 h" in rad and "anticlockwise (Northern Hemisphere)" in rad

    # 3. _verify_noisy_dates patches same-decade last-digit year slips while rejecting decade/century hallucinations.
    class FakeReader:
        def scan(self, page_idx, parts, gaps, tilt):
            return [b"s0", b"s1", b"s2"]

    replies = iter([
        "thirteen day of June, 1956\nResolution No. 14, 1958",
        "Resolution No. 14, 1925\nResolution No. 15, 1925\npublic hearing in October 1925",
        "NONE",
    ])

    class FakeChat:
        def ask(self, *_a, **_kw):
            return next(replies)

    noisy_ocr = (
        "Dated this thirteenth day of June, 1926.\n"
        "Galloway Lane | Elm Street | Council Resolution No. 14, 1926\n"
        "Tanner's Bottom | Riverside | Council Resolution No. 15, 1926\n"
        "Adopted after the public hearing in October 1926."
    )
    fixed = enrich._verify_noisy_dates(FakeChat(), FakeReader(), 1, noisy_ocr)
    assert "thirteenth day of June, 1926." in fixed  # rejected 1956 (different decade)
    assert "Resolution No. 14, 1925" in fixed
    assert "Resolution No. 15, 1925" in fixed
    assert "October 1925." in fixed

    # 4. Scanned-page pictures() attaches adjacent OCR caption and triggers selective radial/character follow-ups.
    assert enrich._RADIAL_CUE.search("0 h | 1 h | 2 h | 3 h | 11 h")
    assert not enrich._RADIAL_CUE.search("North Sea map with arrows")
    assert enrich._CHARACTER_CUE.search("Character design sheet: Front Three-quarter Side Back")

    class PicReader:
        def __init__(self, path): pass
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def crop(self, *_a): return b"fake-png", ""

    class DummyEmb:
        def texts(self, items):
            return [__import__("numpy").zeros(4, dtype="float32") for _ in items]

    prompts = []

    class PicChat:
        def ask(self, msgs, max_tokens=500, check=None):
            prompts.append(msgs[0]["content"][-1]["text"])
            return "A trend chart showing eGFR falling from 64 to 28."

    monkeypatch.setattr(enrich, "Reader", PicReader)
    monkeypatch.setattr(enrich, "with_legend", lambda db, doc, page, box: box)
    s = Store(tmp_path / "cap.db")
    doc = s.add_doc("c1", tmp_path / "labs.pdf", "Labs")
    s.add_page(doc, 3, "ocr", "Figure 1. TP-031 Arlo Venn: eGFR trend", "read closely", (612, 792), 0.9, False)
    vec = DummyEmb().texts([0])[0]
    s.add_passages(doc, [
        (3, "picture", "Renal panel", "", [60.0, 200.0, 540.0, 420.0], vec),
        (3, "text", "Renal panel", "Figure 1. TP-031 Arlo Venn: eGFR trend", [60.0, 430.0, 500.0, 446.0], vec),
    ])
    s.finish_doc(doc, 3)
    enrich.pictures(s, DummyEmb(), PicChat(), doc)
    stored = s.db.execute("SELECT text FROM passages WHERE doc = ? AND kind = 'figure'", (doc,)).fetchone()[0]
    assert "TP-031" in stored and "TP-031" in prompts[0]


def test_rescan_anchors_text_without_line_boxes_to_picture_panel(tmp_path, monkeypatch):
    import json
    from pdfrag import enrich, places
    from pdfrag.store import Store

    class FakeReader:
        def __init__(self, path): pass
        def __enter__(self): return self
        def __exit__(self, *_): pass

    class DummyEmb:
        def texts(self, items):
            return [__import__("numpy").zeros(4, dtype="float32") for _ in items]

    class DummyChat:
        sees = False

    monkeypatch.setattr(enrich, "Reader", FakeReader)
    s = Store(tmp_path / "comic.db")
    doc = s.add_doc("k1", tmp_path / "comic.pdf", "Comic")
    vec = DummyEmb().texts([0])[0]
    # Page 1: comic panel with speech-balloon OCR text and no standalone line boxes.
    s.add_page(doc, 1, "ocr", "", "", (595.0, 842.0), 0.9, True)
    s.add_passages(doc, [(1, "picture", "", "", [27.0, 27.0, 567.0, 351.0], vec)])
    s.finish(doc, "ocr", 1, json.dumps({
        "text": "Do you know what I'd quite like to do this morning?\nI'd quite like to go down to the baths.",
        "has_table": False, "table_count": 0, "noisy": False, "gaps": [], "tilt": 0.0, "line_boxes": [],
    }))
    # Page 2: scanned text page with empty line boxes and no picture box keeps [0, 0, 0, 0].
    s.add_page(doc, 2, "ocr", "", "", (595.0, 842.0), 0.9, True)
    s.finish(doc, "ocr", 2, json.dumps({
        "text": "Standalone scanned note without line geometry.",
        "has_table": False, "table_count": 0, "noisy": False, "gaps": [], "tilt": 0.0, "line_boxes": [],
    }))
    s.finish_doc(doc, 2)

    enrich.rescan(s, DummyEmb(), DummyChat(), doc)

    p1_box = json.loads(s.db.execute("SELECT box FROM passages WHERE doc = ? AND page = 1 AND kind = 'text'", (doc,)).fetchone()[0])
    assert p1_box == [27.0, 27.0, 567.0, 351.0]
    p1_runs = [(r[:4], r[4]) for r in json.loads(s.db.execute("SELECT runs FROM lines WHERE doc = ? AND page = 1", (doc,)).fetchone()[0])]
    assert places.merged(places.find("I'd quite like to go down to the baths.", p1_runs)) == [[27.0, 27.0, 567.0, 351.0]]

    p2_box = json.loads(s.db.execute("SELECT box FROM passages WHERE doc = ? AND page = 2 AND kind = 'text'", (doc,)).fetchone()[0])
    assert p2_box == [0, 0, 0, 0]
    assert s.db.execute("SELECT runs FROM lines WHERE doc = ? AND page = 2", (doc,)).fetchone() is None


def test_dp_align_respects_gaps_skips_footer_and_emits_confidence(tmp_path, monkeypatch):
    import json
    import numpy as np
    from pdfrag import enrich, layout
    from pdfrag.store import Store

    # 1. Paragraph breaks + isolated page footer at y=804 must stay on y=60..226 without stretching to footer.
    boxes = [
        (60.0, 60.0, 520.0, 74.0),   # para 1 line 1 (full)
        (60.0, 76.0, 240.0, 90.0),   # para 1 line 2 (short last line)
        (60.0, 108.0, 520.0, 122.0), # para 2 line 1 (after 18pt paragraph gap)
        (60.0, 124.0, 515.0, 138.0), # para 2 line 2 (full)
        (60.0, 140.0, 280.0, 154.0), # para 2 line 3 (short last line)
        (60.0, 172.0, 520.0, 186.0), # para 3 line 1 (after 18pt paragraph gap)
        (60.0, 188.0, 510.0, 202.0), # para 3 line 2 (full)
        (60.0, 204.0, 220.0, 218.0), # para 3 line 3 (short last line)
        (60.0, 804.0, 520.0, 814.0), # stripped running footer 586pt below
    ]
    text = (
        "First paragraph opens with a complete full-width line of ordinary prose and finishes on a short second line.\n\n"
        "Second paragraph starts clearly below the vertical paragraph break, continues right across a second full line of printed words, and closes halfway across the page.\n\n"
        "Third paragraph gives the page a realistic body length with another full line of ordinary text before ending cleanly near the left margin."
    )
    runs = layout.align_text_to_boxes(text, boxes, with_confidence=True)
    assert len(runs) == 8
    assert [r[0][1] for r in runs] == [60.0, 76.0, 108.0, 124.0, 140.0, 172.0, 188.0, 204.0]
    assert all(r[2] == 0 and type(r[2]) is int for r in runs)
    assert max(r[0][3] for r in runs) < 250.0  # never stretched down to the y=804 footer

    # Page with a skipped top header line falls back to margin 1 (within one line), not 0 or 3.
    with_hdr = [(60.0, 28.0, 190.0, 40.0), *boxes]
    runs_m1 = layout.align_text_to_boxes(text, with_hdr, with_confidence=True)
    assert len(runs_m1) == 8 and all(r[2] == 1 for r in runs_m1)

    # Sparse page (< 8 line boxes, e.g. poster or comic caption strip) stays at wide margin 3;
    # pages without enough line boxes (m_cnt > n_cnt) or only scattered scraps across a tall figure page emit margin 9 (place not known).
    sparse = layout.align_text_to_boxes("Short poster title.\n\nBottom caption.", boxes[:2], with_confidence=True)
    assert sparse and all(r[2] == 3 for r in sparse)
    no_boxes = layout.align_text_to_boxes("First speech.\n\nSecond speech.\n\nThird speech.", boxes[:2], with_confidence=True)
    assert no_boxes and all(r[2] == 9 for r in no_boxes)
    scattered = layout.align_text_to_boxes(
        "Line one.\n\nLine two.\n\nLine three.",
        [(60.0, 30.0, 140.0, 42.0), (60.0, 50.0, 140.0, 62.0), (60.0, 620.0, 140.0, 632.0), (60.0, 650.0, 140.0, 662.0)],
        with_confidence=True,
    )
    assert scattered and all(r[2] == 9 for r in scattered)

    # 2. _suppress_rules_exact strips thin continuous horizontal/vertical borders without erasing printed text.
    ink = np.zeros((100, 300), dtype=bool)
    ink[10, 20:260] = True            # horizontal rule (240 px continuous)
    ink[20:55, 20] = True             # vertical left box border (35 px continuous)
    ink[20:55, 260] = True            # vertical right box border
    for x in range(32, 240, 8):       # dashed character strokes (printed text line)
        ink[30:40, x:x + 4] = True
    cleaned = layout._suppress_rules_exact(ink)
    assert cleaned[10, 20:260].sum() == 0
    assert cleaned[20:55, 20].sum() == 0 and cleaned[20:55, 260].sum() == 0
    assert cleaned[30:40, 32:240].sum() == ink[30:40, 32:240].sum()

    # 3. store.add_lines preserves 6th confidence flag and enrich.realign() updates positions without altering text or vecs.
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    s = Store(tmp_path / "realign.db")
    doc = s.add_doc("r1", pdf, "Scan")
    vec = np.ones(4, dtype="float32") * 0.5
    s.add_page(doc, 1, "ocr", text, "read closely", (595.0, 842.0), 0.9, False)
    s.add_passages(doc, [
        (1, "text", "", text.split("\n\n")[0], [0, 0, 0, 0], vec),
        (1, "text", "", text.split("\n\n")[1], [0, 0, 0, 0], vec),
        (1, "text", "", text.split("\n\n")[2], [0, 0, 0, 0], vec),
    ])
    s.add_lines(doc, 1, [([0, 0, 10, 10], "stale")])
    s.finish_doc(doc, 1)

    before_text_vec = s.db.execute("SELECT id, text, vec FROM passages ORDER BY id").fetchall()

    class MockReader:
        def __init__(self, path): pass
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def scan_lines(self, idx):
            return {"line_boxes": boxes, "line_sigs": [], "pw": 595.0, "ph": 842.0}

    monkeypatch.setattr(enrich, "Reader", MockReader)
    assert enrich.realign(s) == 1

    after_text_vec = s.db.execute("SELECT id, text, vec FROM passages ORDER BY id").fetchall()
    assert after_text_vec == before_text_vec
    stored_lines = json.loads(s.db.execute("SELECT runs FROM lines WHERE doc = ? AND page = 1", (doc,)).fetchone()[0])
    assert len(stored_lines) == 8 and all(len(r) == 6 and r[5] == 0 and type(r[5]) is int for r in stored_lines)
    # Legacy boolean flags map cleanly to integer margins (True -> 0, False -> 3) while integers pass through.
    s.add_lines(doc, 1, [([0, 0, 10, 10], "a", True), ([0, 12, 10, 22], "b", 1), ([0, 24, 10, 34], "c", False)])
    mixed = json.loads(s.db.execute("SELECT runs FROM lines WHERE doc = ? AND page = 1", (doc,)).fetchone()[0])
    assert [r[5] for r in mixed] == [0, 1, 3] and all(type(r[5]) is int for r in mixed)
    pboxes = [json.loads(b) for (b,) in s.db.execute("SELECT box FROM passages WHERE doc = ? ORDER BY id", (doc,)).fetchall()]
    assert pboxes[0][1] == 60.0 and pboxes[0][3] == 90.0
    assert pboxes[1][1] == 108.0 and pboxes[1][3] == 154.0
    assert pboxes[2][1] == 172.0 and pboxes[2][3] == 218.0


def test_reconcile_clock_and_speckle_smoothing_guard():
    """CLOCK_ASK reconciliation drops hallucinated clocks on NO CLOCK and drops conflicting first-pass guesses when confirmed;
    _smooth_speckled smooths genuinely 1-bit speckled scans while leaving clean high-res line-art/text scans untouched."""
    import numpy as np
    from PIL import Image
    from pdfrag import enrich, reader

    p19 = (
        "To the right is a rectangular window. "
        "A gold clock hangs on the wall to the right of the lamp, showing a time of approximately 4:45. "
        "Several floating spheres are scattered in the air."
    )
    assert enrich._CLOCK_CUE.search(p19)
    out19 = enrich._reconcile_clock(p19, "NO CLOCK")
    assert "4:45" not in out19 and "gold clock" not in out19
    assert "rectangular window" in out19 and "floating spheres" in out19

    p16 = (
        "To the right, a white wall clock hangs. It has Roman numerals. "
        "The short hour hand points towards the IV, and the long minute hand points towards the IX. "
        "Its hands point to 10:10. Below the clock sits a small bench."
    )
    out16 = enrich._reconcile_clock(p16, "4:10")
    assert "IX" not in out16 and "10:10" not in out16 and out16.endswith("Close-up clock reading: 4:10")
    assert "white wall clock" in out16 and "small bench" in out16

    out_unc = enrich._reconcile_clock(p16, "not certain")
    assert "10:10" not in out_unc and out_unc.endswith("Close-up clock reading: not certain")

    # Unrelated times of day (e.g. a train timetable) are preserved when a clock reading is confirmed.
    station = "A station hall with a round clock on the wall. A board lists trains: Leeds departs 8:15, York 9:40. Two people wait."
    out_st = enrich._reconcile_clock(station, "4:10")
    assert "Leeds departs 8:15, York 9:40." in out_st and "Close-up clock reading: 4:10" in out_st

    # An empty close-up reply (e.g. after a model error) leaves the original description unchanged.
    assert enrich._reconcile_clock("The wall clock shows 4:10.", "") == "The wall clock shows 4:10."

    # A clean high-res scan with fine thin strokes (like a 2000+ px broadsheet) must NEVER trigger _smooth_speckled.
    clean_text = np.full((2000, 1400), 245, dtype=np.uint8)
    for y in range(60, 1940, 24):
        for x in range(80, 1320, 10):
            clean_text[y:y + 10, x:x + 2] = 40
    clean_im = Image.fromarray(clean_text).convert("RGB")
    assert reader._smooth_speckled(clean_im, dpi=200) is clean_im

    # A genuinely 1-bit speckled scan triggers smoothing cleanly.
    rng = np.random.default_rng(7)
    speckled = np.full((1000, 1000), 255, dtype=np.uint8)
    speckled[rng.random(speckled.shape) < 0.04] = 0
    speckled_im = Image.fromarray(speckled).convert("RGB")
    assert reader._smooth_speckled(speckled_im, dpi=200) is not speckled_im


def test_broadsheet_scan_info_keeps_200_dpi_before_slicing(tmp_path):
    """A large multi-column broadsheet (> 900 pt tall) is rendered at true 200 DPI before slicing half-columns instead of being shrunk to MAX_SIDE."""
    import io
    from PIL import Image, ImageDraw
    import pypdfium2
    from pdfrag.reader import Reader

    # Build a synthetic 791 x 1134 pt 2-column broadsheet PDF with two dense dark text columns separated by a center gutter.
    pw, ph = 791, 1134
    im = Image.new("RGB", (pw, ph), (255, 255, 255))
    draw = ImageDraw.Draw(im)
    for y in range(220, 1050, 18):
        draw.rectangle([40, y, 360, y + 7], fill=(20, 20, 20))
        draw.rectangle([430, y, 750, y + 7], fill=(20, 20, 20))
    pdf_path = tmp_path / "broadsheet.pdf"
    im.save(pdf_path, "PDF", resolution=72.0)

    with Reader(pdf_path) as rd:
        info = rd.scan_info(0)
    assert info["col_parts"] == 2
    assert len(info["jpegs"]) == 4  # 2 columns x 2 vertical halves
    sizes = [Image.open(io.BytesIO(b)).size for b in info["jpegs"]]
    # At true 200 DPI, 1134 pt = 3150 px -> 0.52 height = 1638 px (whereas MAX_SIDE=2600 capped it to 1352 px).
    assert all(h >= 1550 for _, h in sizes), f"expected true 200 DPI half-columns >= 1550 px tall, got {sizes}"


def test_readers_are_started_before_they_are_needed_without_holding_a_file(tmp_path):
    from pdfrag.reader import Readers
    mine = pdf(tmp_path / "mine.pdf", "A page of the user.")
    readers = Readers(most=2)
    try:
        readers.warm(tmp_path)
        assert len(readers.free) == 2 and {p for (p, _), _ in readers.free} == {str(tmp_path / "blank.pdf")}
        had = {r.proc.pid for _, r in readers.free}
        assert readers.use(mine, lambda r: (r.proc.pid in had, r.crop(0, (0, 0, 99, 99))[0][:4])) == (True, b"\x89PNG")
        readers.warm(tmp_path)
        assert len(readers.free) == 2
    finally:
        readers.close()


def test_merge_scan_figures_keeps_whole_images_and_separate_pictures():
    """merge_scan_figures collapses split boxes inside one embedded image or one framed scan while keeping separate pictures distinct."""
    from PIL import Image, ImageDraw
    from pdfrag import layout

    pw, ph = 595.0, 842.0
    blank = Image.new("RGB", (595, 842), (245, 245, 245))

    # 1. Sub-page embedded images: 3 slices inside image 2 merge into 1 while image 1 stays separate (4 -> 2).
    emb = [(28.0, 28.0, 567.0, 331.0), (28.0, 378.0, 567.0, 782.0)]
    split4 = [(27.0, 27.0, 567.0, 333.0), (27.0, 351.0, 567.0, 432.0), (27.0, 450.0, 567.0, 540.0), (27.0, 585.0, 567.0, 783.0)]
    merged_emb = layout.merge_scan_figures(split4, blank, pw, ph, emb)
    assert len(merged_emb) == 2
    assert merged_emb[1] == (27.0, 351.0, 567.0, 783.0)

    # 2. Full-page scan with continuous outer frame bridging a carved 30 pt interior gap merges (2 -> 1).
    framed = Image.new("RGB", (595, 842), (245, 245, 245))
    dr = ImageDraw.Draw(framed)
    dr.rectangle([65, 90, 520, 610], outline=(20, 20, 20), width=3)
    merged_frame = layout.merge_scan_figures([(63.0, 90.0, 513.0, 198.0), (72.0, 230.0, 522.0, 468.0)], framed, pw, ph)
    assert len(merged_frame) == 1 and merged_frame[0] == (63.0, 90.0, 522.0, 468.0)

    # 3. Two separate pictures separated by clean paper (no connecting side borders) stay separate (2 -> 2).
    separate = layout.merge_scan_figures([(72.0, 72.0, 513.0, 468.0), (54.0, 495.0, 540.0, 576.0)], blank, pw, ph)
    assert len(separate) == 2

    # 4. Overlapping boxes on a full-page scan merge into their union (2 -> 1).
    overlap_m = layout.merge_scan_figures([(117.0, 108.0, 513.0, 477.0), (348.0, 45.0, 582.0, 351.0)], blank, pw, ph)
    assert len(overlap_m) == 1 and overlap_m[0] == (117.0, 45.0, 582.0, 477.0)


def test_card_prefers_single_cover_header_date_over_subpart_date(tmp_path):
    """A single explicit ISO cover date on page 1 overrides an earlier sub-part date while preserving date ranges."""
    from pdfrag import enrich
    from pdfrag.store import Store

    class DummyEmb:
        def texts(self, items):
            return [__import__("numpy").zeros(4, dtype="float32") for _ in items]

    class FakeChat:
        def __init__(self, date_reply):
            self.date_reply = date_reply
        def ask(self, *_a, **_kw):
            return {
                "title": "Amendments No. 1 and No. 2 to Residential Lease",
                "kind": "Lease Amendments",
                "date": self.date_reply,
                "about": "Two amendments.",
                "topics": ["lease"],
                "replaces": "",
            }

    s = Store(tmp_path / "c.db")
    d1 = s.add_doc("h1", tmp_path / "lease-amendments.pdf", "lease-amendments")
    s.add_page(
        d1, 1, "ocr",
        "# Amendments No. 1 and No. 2 to Residential Lease\n\nCounsel LLP · 2025-08-04\n\n## AMENDMENT NO. 1\nDate: 10 March 2025\n",
        "read closely", (612, 792), 1.0, False,
    )
    s.finish_doc(d1, 1)
    enrich.card(s, DummyEmb(), FakeChat("2025-03-10"), d1)
    assert s.db.execute("SELECT dated FROM docs WHERE id = ?", (d1,)).fetchone()[0] == "2025-08-04"

    # A date-range cover header keeps its range untouched.
    d2 = s.add_doc("h2", tmp_path / "letters.pdf", "letters")
    s.add_page(d2, 1, "ocr", "# Letters, 1919-1925\nAuthor · 1919-09-02 to 1925-06-07\n", "read closely", (612, 792), 1.0, False)
    s.finish_doc(d2, 1)
    enrich.card(s, DummyEmb(), FakeChat("1919-09-02 to 1925-06-07"), d2)
    assert s.db.execute("SELECT dated FROM docs WHERE id = ?", (d2,)).fetchone()[0] == "1919-09-02 to 1925-06-07"


def test_align_single_col_sandwich_tightens_margin(monkeypatch):
    """Inside one single-column wrapped paragraph, an isolated weak-signature line strictly sandwiched
    between two m<=1 neighbours tightens to max(prev, next); edge lines, pairs of weak lines,
    and multi-column pages do not tighten."""
    import numpy as np
    from pdfrag import layout

    def sig(score):
        a = np.zeros((3, 8), dtype=np.float32)
        a[0, 0] = score
        return a

    monkeypatch.setattr(layout, "_sig_corr", lambda _t, img_sig: float(img_sig[0, 0]) if img_sig is not None else 0.0)

    boxes = [
        (60.0, 28.0, 190.0, 40.0),   # skipped running header -> forces m=1 baseline on body lines
        (60.0, 60.0, 520.0, 74.0),   # para 1 line 1
        (60.0, 76.0, 240.0, 90.0),   # para 1 line 2
        (60.0, 108.0, 520.0, 122.0), # para 2 line 1 (runs[2])
        (60.0, 124.0, 515.0, 138.0), # para 2 line 2 (runs[3]) <- sandwiched
        (60.0, 140.0, 280.0, 154.0), # para 2 line 3 (runs[4]) <- edge
        (60.0, 172.0, 520.0, 186.0), # para 3 line 1 (runs[5])
        (60.0, 188.0, 510.0, 202.0), # para 3 line 2 (runs[6])
        (60.0, 204.0, 510.0, 218.0), # para 3 line 3 (runs[7])
        (60.0, 220.0, 220.0, 234.0), # para 3 line 4 (runs[8])
    ]
    text = (
        "First paragraph opens with a complete full-width line of ordinary prose and finishes on a short second line.\n\n"
        "Second paragraph starts clearly below the vertical paragraph break, continues right across a second full line of printed words, and closes halfway across the page.\n\n"
        "Third paragraph gives the page a realistic body length with two full middle lines of ordinary workshop instructions covering torque limits, bracket bolts, and pre-applied threadlocker before ending cleanly near the left margin."
    )

    # 1. Sandwiched weak line (para 2 middle, boxes[4]) tightens from 3 to max(prev, next) (<= 1);
    #    two adjacent weak lines (para 3 lines 2 & 3, boxes[7:9]) are NOT strictly sandwiched and stay 3.
    sigs_mid = [sig(0.5)] * len(boxes)
    sigs_mid[4] = sig(-0.2)
    sigs_mid[7] = sig(-0.2)
    sigs_mid[8] = sig(-0.2)
    runs = layout.align_text_to_boxes(text, boxes, with_confidence=True, line_sigs=sigs_mid)
    assert len(runs) == 9
    assert runs[2][2] <= 1 and runs[4][2] <= 1
    assert runs[3][2] == max(runs[2][2], runs[4][2])
    assert runs[5][2] <= 1 and runs[8][2] <= 1
    assert (runs[6][2], runs[7][2]) == (3, 3)

    # 2. Edge weak line (para 2 last line, boxes[5]) is not sandwiched -> stays 3.
    sigs_edge = [sig(0.5)] * len(boxes)
    sigs_edge[5] = sig(-0.2)
    runs_edge = layout.align_text_to_boxes(text, boxes, with_confidence=True, line_sigs=sigs_edge)
    assert len(runs_edge) == 9
    assert runs_edge[2][2] <= 1 and runs_edge[3][2] <= 1 and runs_edge[4][2] == 3

    # 3. Multi-column page (n_cols >= 2) does NOT apply the sandwich rule (span_cc < 0.15 so line_cc decides).
    col1 = [(40.0, 60.0 + 16.0 * i, 260.0, 72.0 + 16.0 * i) for i in range(6)]
    col2 = [(320.0, 60.0 + 16.0 * i, 540.0, 72.0 + 16.0 * i) for i in range(6)]
    boxes_2c = col1 + col2
    sigs_2c = [sig(0.10)] * len(boxes_2c)
    sigs_2c[1] = sig(-0.20)  # sandwiched inside col1 paragraph, but on a 2-col page
    text_2c = (
        "Left column paragraph runs across three narrow lines of printed prose cleanly from top to bottom here.\n\n"
        "Second left paragraph continues smoothly down the rest of the first column on this broadsheet page.\n\n"
        "Right column paragraph fills three narrow lines down the top half of the second column on this page.\n\n"
        "Final right paragraph closes the lower half of the second column with another ordinary sentence."
    )
    runs_2c = layout.align_text_to_boxes(text_2c, boxes_2c, with_confidence=True, line_sigs=sigs_2c)
    assert len(runs_2c) == 12
    assert runs_2c[0][2] == 1 and runs_2c[2][2] == 1 and runs_2c[1][2] == 3


def test_light_level_scan_strips_and_table_join(tmp_path, monkeypatch):
    """Under low image-token budgets (< 800, e.g. 10 GB light=560), _chat_image_tokens detects the budget,
    _join_strips keeps split Markdown tables contiguous without orphan separators or duplicate short rows,
    table fallback requests parts=2, and _verify_noisy_dates requests 5 strips instead of 3."""
    import json
    import types
    import numpy as np
    from pdfrag import enrich
    from pdfrag.store import Store

    # 1. _chat_image_tokens reads proc.args and explicit attribute, defaulting to 840.
    c_proc = types.SimpleNamespace(proc=types.SimpleNamespace(args=["llama-server", "--image-max-tokens", "560", "-ub", "576"]))
    assert enrich._chat_image_tokens(c_proc) == 560
    assert enrich._chat_image_tokens(types.SimpleNamespace(image_tokens=560)) == 560
    assert enrich._chat_image_tokens(types.SimpleNamespace()) == 840

    # 2. _join_strips joins a Markdown table spanning two overlapping halves without blank lines,
    #    deduplicates short table rows, and drops an orphan |---|---| separator emitted by the bottom half.
    top = "| Item | Qty |\n| --- | --- |\n| Bolt | 10 |\n| Nut | 20 |"
    bot = "| Nut | 20 |\n| --- | --- |\n| Washer | 30 |"
    joined = enrich._join_strips([top, bot])
    assert joined == "| Item | Qty |\n| --- | --- |\n| Bolt | 10 |\n| Nut | 20 |\n| Washer | 30 |"

    # 3. _verify_noisy_dates asks reader.scan for 5 strips at 560 tokens vs 3 at 840 tokens.
    seen_parts = []

    class FakeReader:
        def __init__(self, _path=""): pass
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def scan(self, _idx, parts=1, _gaps=(), _tilt=0.0):
            seen_parts.append(parts)
            return [b"x"] * parts

    class FakeChat:
        sees = True
        def __init__(self, tok):
            self.image_tokens = tok
        def ask(self, *_a, **_kw):
            return "NONE"

    enrich._verify_noisy_dates(FakeChat(560), FakeReader(), 0, "Council Resolution No. 14, 1925")
    enrich._verify_noisy_dates(FakeChat(840), FakeReader(), 0, "Council Resolution No. 14, 1925")
    assert seen_parts == [5, 3]

    # 4. rescan table fallback requests parts=2 at 560 tokens vs parts=1 at 840 tokens.
    for tok, want_parts in ((560, 2), (840, 1)):
        got_parts = []
        s = Store(tmp_path / f"t_{tok}.db")
        pdf = tmp_path / f"inv_{tok}.pdf"
        pdf.write_bytes(b"%PDF-1.4\n")
        doc = s.add_doc(hashlib.sha256(pdf.read_bytes()).hexdigest(), pdf, "Invoices")
        s.add_page(doc, 1, "ocr", "Net Subtotal 100.00", "", (612.0, 792.0), 0.9, True)
        s.finish(doc, "ocr", 1, json.dumps({
            "text": "Net Subtotal 100.00",
            "has_table": True,
            "table_count": 1,
            "noisy": False,
            "gaps": [],
            "tilt": 0.0,
            "line_boxes": [],
        }))
        s.finish_doc(doc, 1)

        class TblReader(FakeReader):
            def scan(self, _idx, parts=1, _gaps=(), _tilt=0.0):
                got_parts.append(parts)
                return [b"jpg"] * parts

        class TblChat(FakeChat):
            def ask(self, *_a, **_kw):
                return "| Item | Net |\n| --- | --- |\n| Subtotal | 100.00 |"

        class DummyEmb:
            def texts(self, items):
                return [np.ones(4, dtype="float32") for _ in items]

        monkeypatch.setattr(enrich, "Reader", TblReader)
        enrich.rescan(s, DummyEmb(), TblChat(tok), doc)
        s.close()
        assert got_parts == [want_parts]


def test_strip_absence_boilerplate():
    """Prompt-checklist absence sentences are stripped before indexing and clock detection,
    while genuine chart/scene descriptions that mention missing axis labels are kept."""
    from pdfrag import enrich

    raw = (
        "A dark night illustration shows a white lighthouse on a rocky headland.\n\n"
        "There are no legible labels, prices, dates, times, axes, stamps, signs, overprints, carvings, handwriting, or clock faces. "
        "There are no arrows or rotation directions."
    )
    cleaned = enrich._strip_absence_boilerplate(raw)
    assert cleaned == "A dark night illustration shows a white lighthouse on a rocky headland."
    assert not enrich._CLOCK_CUE.search(cleaned)

    assert enrich._strip_absence_boilerplate("There are no marks on the cheeks.") == ""
    assert enrich._strip_absence_boilerplate("No text, numbers, or other labels are present.") == ""
    assert enrich._strip_absence_boilerplate("There is no text or legible labeling in the image.") == ""

    # Genuine chart / positive-clause descriptions stay intact.
    keep_chart = "The y-axis has no labels but shows horizontal grid lines."
    assert enrich._strip_absence_boilerplate(keep_chart) == keep_chart
    keep_only = "There are no people or buildings visible, only the handwritten caption and textured paper."
    assert enrich._strip_absence_boilerplate(keep_only) == keep_only


def test_reconcile_pic_ocr_labels_fixes_cross_label_assimilation():
    """When OCR/vector labels contain two look-alike identifiers (differing by 1 non-confusable char),
    VLM prose that assimilates tok_a into tok_b's exclusive 2-token context is restored to tok_b,
    while single-label OCR i/l slips (NeurIPS vs NeurlPS) are left untouched."""
    from pdfrag import enrich

    clean_old = "BAY A | HalVORine 12 mg tabs — Antiemetic | BAY B | HalVERine 25 g sachets — K+ Binder"
    prose = (
        'Shelf A1 holds a blue container labeled "HalVORine 12 mg tabs — Antiemetic". '
        'Shelf B3 holds a white container labeled "HalVORine 25 g sachets — K+ Binder".'
    )
    fixed = enrich._reconcile_pic_ocr_labels(prose, clean_old)
    assert 'labeled "HalVORine 12 mg tabs' in fixed
    assert 'labeled "HalVERine 25 g sachets' in fixed

    # Single-label OCR i/l slip must NOT overwrite correct VLM prose.
    ocr_slip = "Conference | NeurlPS 2025 workshop | Track A"
    vlm_ok = "The slide title reads NeurIPS 2025 workshop."
    assert enrich._reconcile_pic_ocr_labels(vlm_ok, ocr_slip) == vlm_ok


def test_picture_crop_box_clips_bleed_and_preserves_scan_margins(tmp_path):
    import numpy as np
    from pdfrag import enrich
    from pdfrag.store import Store

    s = Store(tmp_path / "crop.db")
    vec = np.zeros(4, dtype="float32")
    doc = s.add_doc("c1", tmp_path / "sample.pdf", "Sample")

    s.add_page(doc, 1, "text", "", "", (720.0, 405.4), 1.0, False)
    s.add_passages(doc, [
        (1, "text", "", "Harrowmere Bay tide gauge, 15 days", [34.0, 287.1, 365.1, 342.0], vec),
        (1, "picture", "", "", [157.9, 34.0, 562.1, 286.7], vec),
    ])
    box1 = enrich._picture_crop_box(s.db, doc, 1, [157.9, 34.0, 562.1, 286.7], "text")
    assert box1[3] == 286.7

    s.add_page(doc, 2, "ocr", "", "", (595.3, 841.9), 1.0, False)
    s.add_passages(doc, [
        (2, "picture", "", "", [54.0, 72.0, 540.0, 666.0], vec),
        (2, "text", "WANTED", "Name RED HASKETT, called Red Jack by some, Haskett the Hook by others", [56.0, 702.6, 535.3, 759.9], vec),
    ])
    box2 = enrich._picture_crop_box(s.db, doc, 2, [54.0, 72.0, 540.0, 666.0], "ocr")
    assert 666.0 <= box2[3] <= 700.6

    s.add_page(doc, 3, "ocr", "", "", (595.3, 841.9), 1.0, False)
    s.add_passages(doc, [
        (3, "picture", "", "", [54.0, 171.0, 540.0, 585.0], vec),
        (3, "text", "", "REAR ROW", [58.7, 108.7, 497.3, 136.0], vec),
        (3, "text", "", "FRONT ROW", [55.3, 590.6, 321.3, 601.9], vec),
    ])
    box3 = enrich._picture_crop_box(s.db, doc, 3, [54.0, 171.0, 540.0, 585.0], "ocr")
    assert box3[1] < 171.0
    assert box3[3] > 601.9

    s.add_page(doc, 4, "ocr", "", "", (595.3, 841.9), 1.0, False)
    s.add_passages(doc, [
        (4, "picture", "", "", [59.5, 270.0, 540.0, 346.1], vec),
        (4, "text", "", "These are tendencies. Incoming wave steepness matters too across the whole beach.", [56.3, 374.6, 538.7, 589.2], vec),
    ])
    box4 = enrich._picture_crop_box(s.db, doc, 4, [59.5, 270.0, 540.0, 346.1], "ocr")
    assert box4[1] < 235.0
    assert box4[3] <= 372.6

    s.add_page(doc, 5, "ocr", "", "", (612.0, 792.0), 1.0, False)
    s.add_passages(doc, [
        (5, "picture", "", "", [58.3, 266.4, 546.0, 486.0], vec),
        (5, "text", "", "Long overlapping body passage spanning above and below the scanned trend chart.", [53.8, 156.1, 557.8, 618.0], vec),
    ])
    box5 = enrich._picture_crop_box(s.db, doc, 5, [58.3, 266.4, 546.0, 486.0], "ocr")
    assert box5[3] > 570.0


def test_what_stands_on_top_of_every_page_is_kept_once(store, tmp_path):
    f, c = tmp_path / "statement.pdf", canvas.Canvas(str(tmp_path / "statement.pdf"))
    for page in range(1, 4):
        c.setFont("Helvetica", 9)
        c.drawString(72, 760, "Account number 40718822  Sort code 20-11-43")
        c.drawString(72, 40, "Northwind Bank")
        c.drawString(500, 40, f"Page {page} of 3")
        c.setFont("Helvetica", 11)
        for k in range(12):
            c.drawString(72, 680 - 20 * k, f"Card payment number {page * 100 + k} to a shop, kept by Northwind Bank for you.")
        c.showPage()
    c.save()
    ingest(store, Vectors(), f)
    pages = [t for (t,) in store.db.execute("SELECT text FROM pages ORDER BY page")]
    assert "40718822" in pages[0] and "20-11-43" in pages[0] and pages[0].index("40718822") < pages[0].index("Card payment")
    assert not any("40718822" in t for t in pages[1:])
    assert store.db.execute("SELECT count(*) FROM passages WHERE text LIKE '%40718822%'").fetchone() == (1,)
    assert not any("of 3" in t or t.rstrip().endswith("\nNorthwind Bank") for t in pages)


def test_remarks_of_every_kind_are_read_and_links_are_not(store, tmp_path):
    import pikepdf
    pdf(tmp_path / "plain.pdf", "The valve must be closed before the cover is removed from the pump.\n" * 2)
    kinds = ["Text", "FreeText", "Highlight", "Stamp", "Underline", "StrikeOut", "Squiggly", "Caret", "Square", "Circle", "Line", "Ink"]
    with pikepdf.open(tmp_path / "plain.pdf") as doc:
        doc.pages[0].Annots = doc.make_indirect(pikepdf.Array([doc.make_indirect(pikepdf.Dictionary(
            Type=pikepdf.Name.Annot, Subtype=pikepdf.Name("/" + kind), Rect=[90, 715 - 30 * n, 300, 731 - 30 * n], Contents=f"Remark by {kind}")) for n, kind in enumerate([*kinds, "Link", "Popup"])]))
        doc.save(tmp_path / "draft.pdf")
    ingest(store, Vectors(), tmp_path / "draft.pdf")
    text = store.db.execute("SELECT text FROM pages").fetchone()[0]
    assert [k for k in kinds if f"Remark by {k}" not in text] == []
    assert "by Link" not in text and "by Popup" not in text
    assert text.count("The valve must be closed before the cover is removed from the pump.") == 2


def test_dots_and_lines_to_write_on_do_not_make_a_page_unreadable(store, tmp_path):
    from pdfrag.reader import language_like
    prices = "\n".join(f"{dish} {'.' * 90} {price}" for dish, price in (("Tea", "2.40"), ("Coffee", "3.10"), ("Fish pie", "11.80"), ("Apple crumble", "4.80")))
    assert ingest(store, Vectors(), pdf(tmp_path / "menu.pdf", prices)) == {"text": 1}
    assert all(p in store.db.execute("SELECT text FROM pages").fetchone()[0] for p in ("Tea", "2.40", "11.80"))
    assert language_like("Name: " + "_" * 60 + " Address: " + "_ " * 60 + " Phone and employer: " + "— " * 3 + "-" * 80)
    assert not language_like("." * 400) and not language_like("(cid:3) ### %%% &&& ... ((( ))) *** ^^^ ~~~ ||| \\\\\\ ///")


def scan_with_layer(path, shows, says, mode=3):
    from PIL import Image, ImageDraw
    from reportlab.lib.utils import ImageReader
    im = Image.new("RGB", (1275, 1650), "white")
    for k, line in enumerate(shows):
        ImageDraw.Draw(im).text((150, 150 + 60 * k), line, fill="black", font_size=30)
    c = canvas.Canvas(str(path), pagesize=(612, 792))
    c.drawImage(ImageReader(im), 0, 0, 612, 792)
    text = c.beginText(72, 710)
    text.setFont("Helvetica", 14)
    text.setTextRenderMode(mode)
    for line in says:
        text.textLine(line)
    c.drawText(text)
    c.showPage()
    c.save()
    return path


def test_the_hidden_text_of_a_scan_is_used_until_the_scan_is_read(store, tmp_path):
    from pdfrag import enrich
    shows = [f"The tenant of house {n} pays 1,{410 + n} pounds on the first day of each month." for n in range(12)]
    says = [line.replace("1,4", "7,4").replace("pounds", "poiinds") for line in shows]
    assert ingest(store, Vectors(), scan_with_layer(tmp_path / "lease.pdf", shows, says)) == {"ocr": 1}
    text, close = store.db.execute("SELECT text, close FROM pages").fetchone()
    assert "7,412 poiinds" in text and close == 1

    class Eyes:
        sees = True

    class Ocr:
        def read(self, _, **how):
            return "\n".join(shows)
    enrich.rescan(store, Vectors(), Eyes(), 1, ocr=Ocr())
    text, close, note = store.db.execute("SELECT text, close, note FROM pages").fetchone()
    assert "1,412 pounds" in text and "poiinds" not in text and (close, note) == (0, "read closely")
    assert not store.db.execute("SELECT 1 FROM passages WHERE text LIKE '%poiinds%'").fetchone()
    assert ingest(store, Vectors(), scan_with_layer(tmp_path / "poster.pdf", [], shows, mode=0)) == {"text": 1}
    assert ingest(store, Vectors(), scan_with_layer(tmp_path / "clean.pdf", shows, shows)) == {"text": 1}


def test_a_layer_with_many_misread_pages_is_read_again_as_a_whole():
    from types import SimpleNamespace
    from pdfrag.ingest import trust_layers
    from pdfrag.reader import LAYER
    pages = lambda texts: [SimpleNamespace(by_dir={0: [SimpleNamespace(text=t)]}) for t in texts]
    good, bad = "Bake for 20 minutes at 5 kW, 40 dB.", "2 Cupfuls of Flour J^ Teaspoonful of Salt"
    for texts, left in (([good] * 9 + [bad], 1), ([good, bad, good], 3), ([good] * 3, 0)):
        states = [("ocr", LAYER)] * len(texts)
        trust_layers(pages(texts), states)
        assert sum(s == ("ocr", LAYER) for s in states) == left and all(s in (("ocr", LAYER), ("text", "")) for s in states)
    states = [("ocr", ""), ("text", "")]
    trust_layers(pages([bad, bad]), states)
    assert states == [("ocr", ""), ("text", "")]


def test_a_scan_pasted_under_a_typed_title_is_read_and_the_title_stays(store, tmp_path):
    from PIL import Image, ImageDraw
    from reportlab.lib.utils import ImageReader
    from pdfrag import enrich
    clauses = [f"Clause {n}. The tenant pays {1000 + 7 * n} pounds on day {n} of each month to a landlord." for n in range(40)]
    letter = Image.new("RGB", (1300, 1700), "white")
    for k, line in enumerate(clauses):
        ImageDraw.Draw(letter).text((60, 40 + 40 * k), line, fill="black", font_size=25)
    photo = Image.radial_gradient("L").resize((1300, 1700)).convert("RGB")
    for name, picture in (("exhibit", letter), ("cover", photo)):
        c = canvas.Canvas(str(tmp_path / f"{name}.pdf"), pagesize=(612, 792))
        c.setFont("Helvetica", 14)
        c.drawString(72, 740, "Exhibit A: the signed lease of 14 Quay Street")
        c.drawImage(ImageReader(picture), 72, 100, 468, 612)
        c.showPage()
        c.save()
    assert ingest(store, Vectors(), tmp_path / "cover.pdf") == {"text": 1}
    assert ingest(store, Vectors(), tmp_path / "exhibit.pdf") == {"ocr": 1}
    text, close = store.db.execute("SELECT text, close FROM pages WHERE doc = 2").fetchone()
    assert "14 Quay Street" in text and close == 1

    class Eyes:
        sees = False

    class Ocr:
        says = "Exhibit A: the signed lease of 74 Quay Street\n" + "\n".join(clauses)

        def read(self, _, **how):
            return self.says
    enrich.rescan(store, Vectors(), Eyes(), 2, ocr=Ocr())
    text = store.db.execute("SELECT text FROM pages WHERE doc = 2").fetchone()[0]
    assert "Clause 37. The tenant pays 1259 pounds" in text and "the signed lease of 14 Quay Street" in text
    assert enrich.typed("Exhibit A: the lease\n\n[picture]", enrich.document.from_markdown("Exhibit A: the lease\n\nClause 1.")) == []


def test_no_row_of_a_table_is_lost_where_the_two_halves_of_a_page_are_joined():
    from pdfrag.enrich import _join_strips
    foes = "goblins wolves bandits cultists rats skeletons stirges kobolds".split()
    tables = {"foes": [f"| {k} | {1 + k % 3}d{4 + 2 * (k % 3)} {foes[k * 3 % 8]} |" for k in range(1, 41)],
              "coins": [f"| {k} | {k * 10} gp and a gem worth {k * 5} gp |" for k in range(1, 41)],
              "words": [f"| {a} {b} | in the {b} |" for a in ("red", "tall", "old", "wet") for b in ("cellar", "attic", "chapel", "stable", "orchard")]}
    head = ["| d20 | Result |", "| --- | --- |"]
    for name, rows in tables.items():
        for shared in range(4):
            upper, lower = rows[:15 + shared], rows[15:]
            for top, low in ((upper, lower), (upper, head + lower if shared else lower), (upper[:-1] + [upper[-1][:-9]] if shared > 1 else upper, lower)):
                got = _join_strips(["\n".join(head + top), "\n".join(low)]).splitlines()
                assert [r for r in got if r in rows] == rows, (name, shared)
    for upper, lower in (("| 5 | mg | Adult |", "| 5 | mcg | Adult |"), ("| 5 | +10% | Adult |", "| 5 | -10% | Adult |"),
                         ("| 1.234 | L | Adult |", "| 1,234 | L | Adult |"), ("| 5 | mg/mL | Adult |", "| 5 | mg·mL | Adult |")):
        assert _join_strips([f"| Dose | Unit | Who |\n| --- | --- | --- |\n{upper}", lower]).endswith(f"{upper}\n{lower}")
    bill = "Terms: payment within 30 days.\nThank you for your order, which left our yard today.\nGoods stay ours until they are paid."
    assert _join_strips([bill, "hank you for vour order, which left our yard today.\nGoods stay ours until they are paid.\nNo returns."]) == bill + "\n\nNo returns."


class ReadsTo:
    """A text recognition that gives these texts, page by page."""
    def __init__(self, texts):
        self.texts = iter(texts)

    def read(self, _, prompt="", **how):
        return "" if prompt.startswith("Table") else next(self.texts)


def scanned(path, pages):
    from PIL import Image, ImageDraw
    drawn = []
    for page in pages:
        drawn.append(Image.new("RGB", (1275, 1650), "white"))
        for k, line in enumerate(page.split("\n")):
            ImageDraw.Draw(drawn[-1]).text((150, 150 + 40 * k), line, fill="black", font_size=30)
    drawn[0].save(path, save_all=True, append_images=drawn[1:], resolution=150)
    return path


def as_read(store, path, pages):
    """The text of the pages of a scan when the text recognition reads these texts on them."""
    from types import SimpleNamespace
    from pdfrag import enrich
    assert ingest(store, Vectors(), scanned(path, pages)) == {"ocr": len(pages)}
    doc = store.db.execute("SELECT max(id) FROM docs").fetchone()[0]
    enrich.rescan(store, Vectors(), SimpleNamespace(sees=False), doc, ocr=ReadsTo(pages))
    return [t for t, in store.db.execute("SELECT text FROM pages WHERE doc = ? ORDER BY page", (doc,))]


def test_what_tells_one_scanned_page_from_the_next_stays_at_its_top_and_foot(store, tmp_path):
    says = ["A ruined tower stands on the ridge and two herons nest in its stair.", "Salt pans, long abandoned, where a hermit trades eels.",
            "The ford is guarded by a toll keeper who died a year ago.", "Birch wood with one lit window that nobody has ever reached."]
    made = lambda top, foot: [f"{t}\n\n{s}\n\n{f}" for t, s, f in zip(top, says, foot)]
    foot = [f"Total due: {x}" for x in ("412.50", "98.00", "1,077.25", "36.10")]
    read = as_read(store, tmp_path / "hexes.pdf", made([f"# Hex {n}" for n in ("0704", "0705", "0811", "0902")], foot))
    assert all(f"Hex {n}" in t and f in t for n, t, f in zip(("0704", "0705", "0811", "0902"), read, foot))
    read = as_read(store, tmp_path / "minutes.pdf", made(["Parish minutes of 1923"] * 4, [f"Page {n} of 9" for n in (3, 4, 5, 6)]))
    assert [t.count("Parish minutes of 1923") for t in read] == [1, 0, 0, 0] and not any("of 9" in t for t in read)


def test_a_table_at_the_top_of_a_scanned_page_keeps_its_own_header(store, tmp_path):
    rumours = "# Rumours\n\nAsk the ferryman.\n\n| d6 | Rumour |\n| --- | --- |\n| 1 | The Baron is dead |\n| 2 | The mill is haunted |\n| 3 | Eels can talk |"
    for n, (table, first) in enumerate({"| d8 | Monster |\n| --- | --- |\n| 1 | Goblins |\n| 2 | Wolves |": "| d8 | Monster |",
                                        "| Item | Price |\n| --- | --- |\n| Rope | 1 gp |\n| Lamp | 5 gp |": "| Item | Price |",
                                        "| 4 | The ferry is late |\n| 5 | Rain is coming |": "| d6 | Rumour |",
                                        "| 4 | The ferry is late |\n| --- | --- |\n| 5 | Rain is coming |": "| d6 | Rumour |"}.items()):
        text = as_read(store, tmp_path / f"{n}.pdf", [rumours + "\n" * n, table + "\n\nRoll once each night."])[1]
        assert text.startswith(first) and text.count("Rumour") == ("Rumour" in first), text
