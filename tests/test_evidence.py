"""What the answer is written from: whole clauses and rows with what they need to be understood."""
import pytest

from pdfrag import answer, evidence, plain
from pdfrag.store import Store
from test_ingest import Vectors

LEASE = ["""# 9. Repairs

9.1 Reporting. The Tenant shall report any defect without delay.

9.2 Repair by the Tenant. The Tenant shall repair the items listed in Schedule B, and any other damage that Section 18.1 makes a default, within the time given there.

The Tenant may withhold rent only if:

(a) the Landlord has been told in writing; and

(b) thirty days have passed.""", """# 18. Default

18.1 Cure periods. A default exists if rent is unpaid for fifteen (15) days after written notice, or if any other duty is not met for thirty (30) days after written notice.

“Business Day” means a day on which the banks in Alderbrook are open.""", """Schedule B: Items that the Tenant repairs

| Item | Limit per repair | Note |
| --- | --- | --- |
| Outside | | |
| Gutters | $200 | twice a year |
| Roof drain | $350 | from the hatch |
| Inside | | |
| Taps | $80 | |
| Door locks | $120 | |
| Counter | $400 | |

Note: limits are for parts and labour together.

Limit for one year

$1,500"""]


class Pages:
    """Numbered pages of one document, as the answer uses them."""

    def __init__(self, store, doc, stale=()):
        self.store, self.pages, self.old = store, [], {d: (doc + 1, True) for d in stale}

    def number(self, doc, page):
        if (doc, page) not in self.pages:
            self.pages.append((doc, page))
        return self.pages.index((doc, page)) + 1

    def part(self, n, text, starts):
        pass

    def name(self, n):
        return f"Lease, page {self.pages[n - 1][1]}"


@pytest.fixture
def lease(tmp_path):
    s = Store(tmp_path / "library.db")
    doc = s.add_doc("x", tmp_path / "lease.pdf", "Lease")
    vec = Vectors().texts([0])[0]
    for n, text in enumerate(LEASE, 1):
        s.add_page(doc, n, "text", text, "", (600, 800), 1.0, False)
        blocks = evidence.split(text)
        head = blocks[0].lstrip("# ") if blocks[0].startswith("#") else ""
        for b in blocks[1 if head else 0:]:
            s.add_passages(doc, [(n, "table" if b.startswith("|") else "text", f"Lease > {head}" if head else "Lease", b, [0, 0, 1, 1], vec)])
    sources = Pages(s, doc)
    for n in (1, 2, 3):
        sources.number(doc, n)
    return sources


def test_clause_comes_whole_with_what_it_refers_to(lease):
    text = evidence.pack(lease, [(1, "shall repair the items listed in Schedule B", "")], "who repairs the taps")
    assert "within the time given there" in text  # the end of the clause, which the quote left out
    assert "Section 18.1, which [1] refers to" in text and "thirty (30) days after written notice" in text
    assert "Schedule B, which [1] refers to" in text and "| Taps | $80 |" in text  # the table, not only its caption
    assert "withhold rent" not in text  # another clause of the same page


def test_row_keeps_its_headings_group_and_note(lease):
    text = evidence.pack(lease, [(3, "Roof drain $350 from the hatch", "")], "what is the limit for the roof drain")
    assert "| Item | Limit per repair | Note |" in text and "| Roof drain | $350 | from the hatch |" in text and "| Outside |" in text
    assert "Counter" not in text and "Inside" not in text
    assert "parts and labour together" in text and "Items that the Tenant repairs" in text


def test_condition_in_a_list_keeps_its_lead(lease):
    assert "may withhold rent only if:" in evidence.pack(lease, [(1, "thirty days have passed", "")], "when can i stop paying")


def test_label_in_a_form_keeps_its_value(lease):
    assert "$1,500" in evidence.pack(lease, [(3, "Limit for one year", "")], "limit for a year")


def test_term_in_the_question_is_defined(lease):
    text = evidence.pack(lease, [(2, "rent is unpaid for fifteen (15) days after written notice", "")], "is saturday a business day for the notice")
    assert "banks in Alderbrook" in text


def test_nothing_is_said_twice(lease):
    text = evidence.pack(lease, [(3, "Roof drain $350", ""), (3, "Schedule B: Items that the Tenant repairs", "")], "roof drain")
    assert text.count("Items that the Tenant repairs") == 1


def test_replaced_edition_is_named_as_such(lease):
    lease.store.add_doc("y", lease.store.db.execute("SELECT path FROM docs").fetchone()[0] + "2", "Lease 2026")
    assert answer.former([], {1}, lease) == ""
    lease.old = {lease.pages[0][0]: (lease.pages[0][0] + 1, True)}
    only = answer.former([1], {1}, lease)
    assert "Lease 2026" in only and "nothing on this was found in the current edition" in only
    assert "Answer from the others" in answer.former([1], {1, 2}, lease)


def test_scanned_page_knows_whom_it_is_about(tmp_path):
    """Scans have no marked headings; the name of the patient or the amendment stands on an earlier page."""
    s = Store(tmp_path / "t.db")
    doc = s.add_doc("x", tmp_path / "r.pdf", "Pathology Reports - Batch 7")
    pages = ["Dr S. Vale, Pathologist · 2026-02-17\n\nPathology Reports - Batch 7\n\nTP-044 Maren Quill: levels\n\nPatient ID: TP-044 Name: QUILL, Maren\n\nThe sample was drawn before the dose.",
             "Time profile\n\nTimed samples were taken every two hours.\n\nFigure 1. TP-044 concentration against time\n\nPathology Reports - Batch 7 2",
             "AMENDMENT NO. 2 TO THE LEASE\n\nThe rent is changed.\n\nDate: 4 August 2025"]
    for n, text in enumerate(pages, 1):
        s.add_page(doc, n, "ocr", text, "", (600, 800), 1.0, False)
    top = lambda n, k: evidence.titles(s.db, doc, n, evidence.split(pages[n - 1]), k)
    assert top(2, 1) == "page 1: Patient ID: TP-044 Name: QUILL, Maren > Time profile"
    assert top(3, 2) == "AMENDMENT NO. 2 TO THE LEASE"
    assert top(1, 1) == ""  # the author and date are no title


def test_a_passage_of_the_index_arrives_whole(tmp_path):
    """The short way hands on whole passages. They once lost every paragraph that held less than a quarter of their words."""
    s = Store(tmp_path / "t.db")
    doc = s.add_doc("x", tmp_path / "r.pdf", "Pen leaflet")
    lines = ["Keep the pen in its box.", "Store it at 2 to 8 °C until the day of the first use, away from the freezing compartment, and never use a pen that has been frozen.",
             "Once opened: 21 days at most.", "Keep it out of the sight and reach of children, and take what is left over back to the ward when the course has ended."]
    rows = ["| Week | Dose |", "| --- | --- |"] + [f"| {k} | {k * 5} mg |" for k in range(1, 9)]
    page = "\n\n".join(["## Storing the pen", *lines, "## Doses", "Table 2. Dose by week", "\n".join(rows), "## Help", "Keep the pen in its box.", "Ask the ward."])
    s.add_page(doc, 1, "text", page, "", (600, 800))
    sources = answer.Sources(s)
    n = sources.number(doc, 1)
    text = evidence.pack(sources, [(n, "\n".join(lines), "passage")], "")
    assert all(text.count(x) == 1 for x in lines) and "Ask the ward" not in text and "Table 2" not in text
    part = evidence.pack(sources, [(n, "\n".join(["Table 2. Dose by week", rows[0], rows[1], rows[4], rows[5]]), "passage")], "")
    assert "Table 2. Dose by week" in part and "| 3 | 15 mg |" in part and "| 4 | 20 mg |" in part and "| 5 | 25 mg |" not in part
    both = evidence.pack(sources, [(n, "\n".join([rows[0], rows[1], rows[4]]), "passage"), (n, "\n".join([rows[0], rows[1], rows[9]]), "passage")], "")
    assert both.count("| Week | Dose |") == 1 and "| 3 | 15 mg |" in both and "| 8 | 40 mg |" in both
    wide = evidence.pack(sources, [(n, lines[2], "passage")], "", wide=200)
    assert lines[3] in wide and "Storing the pen" not in wide.split("\n", 2)[2] and "Dose by week" not in wide  # not past the heading
    later = evidence.pack(sources, [(n, "\n".join(["Table 1. Doses from the page before", rows[0], rows[1], rows[4]]), "passage")], "")
    assert "Table 1. Doses from the page before, continued" in later


def test_a_picture_is_not_replaced_by_the_text_around_it(tmp_path):
    """Words printed in a picture also stand in the page's text. Its description once lost against them, and with it what only the picture shows."""
    s = Store(tmp_path / "t.db")
    doc = s.add_doc("x", tmp_path / "r.pdf", "Lease")
    s.add_page(doc, 8, "text", "## Schedule B\n\nMain water shutoff valve, Unit 4B, floor plan, not to scale\n\nCommon landing, hall cupboard, kitchen and bathroom of Unit 4B", "", (600, 800))
    shown = "Main water shutoff valve. Unit 4B floor plan, not to scale\nCommon landing | Hall cupboard | Kitchen | Bathroom\nA floor plan. A blue triangle in the hall cupboard marks the valve."
    box = [10.0, 20.0, 300.0, 400.0]
    s.add_passages(doc, [(8, "picture", "Schedule B", "", box, Vectors().texts([0])[0]), (8, "figure", "Schedule B", shown, box, Vectors().texts([1])[0])])
    sources = answer.Sources(s)
    n = sources.number(doc, 8)
    text = evidence.pack(sources, [(n, shown, "picture"), (n, shown, "picture")], "")
    assert text.count("A blue triangle in the hall cupboard") == 1


def test_the_short_way_gives_the_description_of_a_picture_that_was_found_by_its_looks(tmp_path):
    s = Store(tmp_path / "t.db")
    doc = s.add_doc("x", tmp_path / "r.pdf", "Leaflets")
    s.add_page(doc, 1, "text", "Two medicines with similar names.", "", (600, 800))
    vec = Vectors().texts([0])[0]
    for k, words in enumerate(("An orange sachet with a white stripe.", "A round, pale blue tablet with HV4 on it.")):
        box = [10.0, 100.0 * k, 90.0, 100.0 * k + 90]
        s.add_passages(doc, [(1, "picture", "", "", box, vec), (1, "figure", "", words, box, vec)])
    chat = type("Chat", (), {"ctx": 16384, "stream": lambda self, talk: iter(["It is pale blue [1]."])})()
    events = list(plain.answer(s, Vectors(), chat, "what does the tablet look like", trace=True))
    given = next(e["prompt"] for e in events if "prompt" in e)[-1]["content"]
    assert "orange sachet" in given and given.count("pale blue tablet with HV4") == 1


def test_of_documents_for_two_years_the_latest_leads(tmp_path):
    s = Store(tmp_path / "t.db")
    sources = answer.Sources(s)
    quotes = []
    for k, title in enumerate(("Notes for Sole Traders, Form IR-3, Tax Year 2025", "Instructions 2026: Form IR-3 for Sole Traders", "Returns and Papers 2025–2026", "Corvane Annual Report 2024")):
        doc = s.add_doc(str(k), tmp_path / f"{k}.pdf", title)
        s.add_page(doc, 1, "text", title, "", (600, 800))
        quotes.append((sources.number(doc, 1), title, "passage"))
    assert plain.by_year(quotes, sources, "address for the paper return") == quotes[:1]
    for question in ("what changed since last year", "address for the 2025 return"):
        assert plain.by_year(quotes, sources, question) == []
    assert plain.by_year(quotes[1:], sources, "address for the paper return") == []


def test_a_model_that_repeats_itself_while_reading_a_scan_is_stopped():
    from pdfrag.enrich import stuck, transcribe
    row = "| 14 | 0.31 | J. L. Pettibone | Main Street | and a longer remark about the corner of the lot, as it was found upon the ground in May |\n"
    rows = "".join(row.replace("14", str(n)) for n in range(40))
    assert stuck(rows) is None  # a long table is no repetition
    assert len(stuck(rows + "the same again. " * 60)) < len(rows) + 40
    assert stuck("short") is None and stuck("") is None

    class Chat(answer.Chat):
        def __init__(self, *replies): self.replies, self.mute = list(replies), {}
        def _pieces(self, body): yield from ({"content": x} for x in self.replies.pop(0))
    assert transcribe(Chat(["NO ", "TEXT"]), [b""], 1800) == ("", True)
    assert transcribe(Chat(["First ", "half"], ["second half"]), [b"", b""], 1800) == ("First half\n\nsecond half", True)
    text, fine = transcribe(Chat(["the same again. "] * 1700), [b""], 1800)
    assert not fine and len(text) < 300


def test_the_closer_reading_goes_on_where_it_was_stopped_and_lets_questions_go_first(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    from pdfrag import app, enrich
    s = Store(tmp_path / "t.db")
    doc = s.add_doc("x", tmp_path / "r.pdf", "Minutes")
    vec = Vectors().texts([0])[0]
    SAID = {1: "the council met on monday", 2: "a bridge was voted for", 3: "nobody spoke against it"}
    for page in (1, 2, 3):
        s.add_page(doc, page, "ocr", SAID[page], "", (600, 800), 0.9, True)
        s.add_passages(doc, [(page, "picture", "", "", [0.0, 0.0, 9.0, 9.0], vec)])
    s.finish_doc(doc, 3)

    class Reader:
        def __init__(self, path): pass
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def scan(self, i, *_): return [f"scan {i + 1}".encode()]
        def crop(self, i, *_): return f"picture {i + 1}".encode(), ""
    monkeypatch.setattr(enrich, "Reader", Reader)
    monkeypatch.setattr(enrich, "with_legend", lambda db, doc, page, box: box)
    me, asked = SimpleNamespace(waiting=0, stopping=SimpleNamespace(is_set=lambda: me.stop), asking=__import__("threading").Lock(), stop=False), []

    class Chat(answer.Chat):
        sees, mute = True, {}
        def __init__(self): pass
        def _pieces(self, body):
            content = body["messages"][0]["content"]
            what = "card" if isinstance(content, str) else __import__("base64").b64decode(content[0]["image_url"]["url"].split(",")[1]).decode()
            asked.append(what)
            if what in stops:
                stops.remove(what)
                me.stop = True
            said = json.dumps({"title": "Minutes", "kind": "minutes", "date": "", "about": "", "topics": [], "replaces": ""}) if what == "card" else f"{SAID[int(what[-1])]}, {what[:-2]}"
            yield from ({"content": w + " "} for w in said.split(" "))
    me.chat, stops = Chat(), ["scan 2", "picture 3"]
    for _ in range(2):  # the app is closed during the second page, and again during the last picture
        with pytest.raises(answer.Interrupted):
            enrich.enrich(s, Vectors(), app._Polite(me), doc)
        me.stop = False
    enrich.enrich(s, Vectors(), app._Polite(me), doc)
    assert asked == ["scan 1", "scan 2", "scan 2", "scan 3", "card", "picture 1", "picture 2", "picture 3", "picture 3"]
    assert [t for (t,) in s.db.execute("SELECT text FROM pages ORDER BY page")] == [f"{SAID[k]}, scan" for k in (1, 2, 3)]
    assert [t for (t,) in s.db.execute("SELECT text FROM passages WHERE kind = 'figure' ORDER BY page")] == [f"{SAID[k]}, picture" for k in (1, 2, 3)]
    assert s.db.execute("SELECT enriched, (SELECT count(*) FROM work) FROM docs").fetchone() == (1, 0)


def test_a_document_named_like_its_file_gets_the_title_of_its_card(tmp_path):
    from pdfrag import enrich

    class Cards:
        def ask(self, *_, **__):
            return {"title": "Tides in Narrow Bays", "kind": "report", "date": "2024", "about": "Tides.", "topics": [], "replaces": ""}
    s = Store(tmp_path / "library.db")
    for k, (name, title, status, want) in enumerate([("20020034962", "20020034962", "text", "Tides in Narrow Bays"), ("a", "Waves", "text", "Waves"), ("b", "Tldes iu Narow", "ocr", "Tides in Narrow Bays")]):
        doc = s.add_doc(str(k), tmp_path / f"{name}.pdf", title)
        s.add_page(doc, 1, status, "Tides.", "", (600, 800), 1.0, False)
        s.finish_doc(doc, 1)
        enrich.card(s, Vectors(), Cards(), doc)
        assert s.db.execute("SELECT title FROM docs WHERE id = ?", (doc,)).fetchone()[0] == want


def test_a_sentence_that_a_page_break_cuts_is_completed(tmp_path):
    """g26 education-01: the prompt ended "chart datum, which is taken as Lowest", and so did the answer."""
    from pdfrag import answer
    from pdfrag.store import Store
    s = Store(tmp_path / "library.db")
    doc = s.add_doc("t", tmp_path / "tides.pdf", "Tides")
    pages = ["# Preface\n\nWelcome. Every height is measured from chart datum, which is taken as Lowest",
             "Astronomical Tide (LAT), the lowest level. Other things follow.\n\nThe sea is wide.", "Nothing is cut here.\n\nName of the ward and the bed", "Escalation: call the registrar."]
    for n, text in enumerate(pages, 1):
        s.add_page(doc, n, "text", text, "", (600, 800), 1.0, False)
    s.finish_doc(doc, 4, "done", "")
    sources = answer.Sources(s)
    a, b, c = (sources.number(doc, n) for n in (1, 2, 3))
    out = evidence.pack(sources, [(a, "measured from chart datum", "quote"), (b, "the lowest level", "quote"), (c, "Name of the ward and the bed", "quote")], "chart datum")
    assert "taken as Lowest Astronomical Tide (LAT), the lowest level. (the end of this sentence is on page 2)" in out
    assert "(from the foot of page 1: Every height is measured from chart datum, which is taken as Lowest) Astronomical Tide" in out
    assert "Escalation" not in out
    assert "page 2" not in evidence.pack(sources, [(b, "The sea is wide.", "quote")], "sea").split("\n", 1)[1]
