"""A marker in an answer must lead to the very lines that its sentence restates."""
import json

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from pdfrag import answer, places
from pdfrag.reader import Reader
from pdfrag.store import Store
from test_ingest import Vectors

PAGE = """## Fees

The charge for a lost card is listed below. It is taken with the next payment, or after thirty days at the latest, and it is not refunded if the card is found again.

| Service | How it applies | Rate |
| --- | --- | --- |
| Lost card | each card | 12.50 |
| Late payment | each month | 7.00 |

Ask at the desk if you need help."""


def test_sentence_leads_to_the_row_or_paragraph_that_says_it():
    assert places.told_by("A late payment costs 7.00 each month [2].", PAGE) == ["| Late payment | each month | 7.00 |"]
    assert places.told_by("It isn't refunded when the card is found", PAGE)[0].startswith("The charge for a lost card")
    both = places.told_by("A lost card costs 12.50, taken after thirty days at the latest with no refund.", PAGE)
    assert "| Lost card | each card | 12.50 |" in both and any(p.startswith("The charge") for p in both)
    assert places.told_by("The hall cupboard has the blue triangle.", PAGE, ["Floor plan. A blue triangle in the hall cupboard."]) == ["Floor plan. A blue triangle in the hall cupboard."]


def test_lines_are_found_on_the_printed_page(tmp_path):
    f = tmp_path / "fees.pdf"
    c = canvas.Canvas(str(f), pagesize=letter)
    c.setFont("Helvetica", 10)
    left = ["The charge for a lost card is listed below. It is", "taken with the next payment, or after thirty days", "at the latest, and it is not refunded."]
    for k, line in enumerate(left):
        c.drawString(50, 700 - 13 * k, line)
    for k, row in enumerate((("Service", "How it applies", "Rate"), ("Lost card", "each card", "12.50"), ("Late payment", "each month", "7.00"), ("Extra card", "each card", "7.00"))):
        for x, cell in zip((50, 200, 420), row):
            c.drawString(x, 600 - 18 * k, cell)
    c.save()
    with Reader(f) as reader:
        runs = reader.runs(0)
    lines = places.merged(places.find(" ".join(left), runs))
    assert len(lines) == 1 and lines[0][1] < 792 - 700 and lines[0][3] > 792 - 674
    row = places.merged(places.find("| Late payment | each month | 7.00 |", runs), row=True)
    assert len(row) == 1 and row[0][0] < 55 and row[0][2] > 435  # the whole row ...
    assert 792 - 564 - 12 < row[0][1] and row[0][3] < 792 - 564 + 6  # ... and neither the one above nor the one below
    assert places.find("Nothing of this kind is printed anywhere here.", runs) == []


def test_every_marker_of_an_answer_has_its_own_part(tmp_path):
    s = Store(tmp_path / "t.db")
    doc = s.add_doc("x", tmp_path / "fees.pdf", "Fees")
    s.add_page(doc, 1, "text", PAGE, "", (612, 792))
    s.add_passages(doc, [(1, "figure", "", "Photo of a blue card on a desk", [10, 20, 30, 40], Vectors().texts([0])[0])])
    sources = answer.Sources(s)
    sources.number(doc, 1)
    got = answer.done("A lost card costs 12.50 [1]. A late payment costs 7.00 [1]. The photo shows a blue card on a desk [1]. Nobody said this [4].", sources)
    assert [m["parts"] for m in got["marks"][:2]] == [["| Lost card | each card | 12.50 |"], ["| Late payment | each month | 7.00 |"]]
    assert got["marks"][2]["boxes"] == [[10, 20, 30, 40]] and got["unknown"] == [4] and len(got["marks"]) == 4
    json.dumps(got)


def test_a_sentence_that_lists_rows_marks_each_of_them():
    page = "| eGFR | Dose |\n| --- | --- |\n| ≥60 | 200 mg TDS |\n| 30–59 | 200 mg BD |\n| 15–29 | 100 mg BD |\n| <15 or RRT | 100 mg OD |\n\nThe eGFR of the sample determines the dose."
    rows = places.told_by("The dose is ≥60: 200 mg TDS; 30–59: 200 mg BD; 15–29: 100 mg BD; <15 or RRT: 100 mg OD [1].", page)
    assert sorted(rows) == sorted(r for r in page.split("\n")[2:6])
    assert places.told_by("With an eGFR of 30–59 the dose is 200 mg BD.", page) == ["| 30–59 | 200 mg BD |"]


def test_a_short_row_named_word_for_word_is_marked_with_the_others():
    page = "## Fenking Husk\n\n| Field | Value or effect |\n|---|---|\n| Kind | Large undead |\n| CR | 8 |\n| AC | 16 |\n| HP | 136 |\n| Saves | Str +8, Con +7, Wis +5 |"
    rows = places.told_by("The Fenking Husk is CR 8, with AC 16 and HP 136 [1].", page)
    assert set(rows) == {"| CR | 8 |", "| AC | 16 |", "| HP | 136 |"}
    assert places.told_by("Its AC is 16 [1].", page) == ["| AC | 16 |"]  # a lone digit elsewhere does not bring a row along
    assert "| CR | 8 |" not in places.told_by("It has AC 16 and 8 hit dice [1].", page)
    claim = "The Fenking Husk has a CR of 8, an AC of 16, and 136 HP [1]."
    rows = places.told_by(claim, page)
    assert {"| CR | 8 |", "| AC | 16 |", "| HP | 136 |"} <= set(rows)
    shown = places.quoted(claim, rows, page, most=2)
    assert any("CR" in q and "8" in q for q in shown) and any("136" in q for q in shown) and any("16" in q for q in shown)


def test_a_sentence_full_of_numbers_marks_the_row_of_each():
    page = ("Statement of account\n\n| Opening balance | 97,310.40 |\n| Money in | 61,402.50 |\n| Money out | 58,917.35 |\n| Closing balance | 99,795.55 |\n\n"
            "Charges are explained on the last page.\n\n| Service | Rate |\n| --- | --- |\n| Monthly fee | 18.00 |")
    rows = places.told_by("It opened at 97,310.40, took in 61,402.50, paid out 58,917.35 and closed at 99,795.55 [2].", page)
    assert sorted(rows) == sorted(page.split("\n\n")[1].split("\n"))


def test_the_part_with_the_claimed_value_comes_before_a_heading_that_shares_words():
    page = "Rear caliper bolts\n\nTighten the rear caliper guide bolts first.\n\nRear caliper bracket bolt torque: 128 N·m on the 2024 model.\n\nFront caliper bolt torque: 115 N·m."
    claim = "The rear caliper bracket bolt takes 128 N·m [1]."
    assert places.told_by(claim, page)[0].startswith("Rear caliper bracket bolt torque: 128")
    quotes = places.quoted(claim, places.told_by(claim, page), page)
    assert "128 N·m" in quotes[0] and not any(q == "Rear caliper bolts" for q in quotes)


def test_the_line_holding_the_value_is_pointed_at():
    runs = [((10, 10, 200, 22), "Rear caliper bolts"), ((10, 30, 300, 42), "Tighten the bracket bolt to"), ((10, 44, 300, 56), "128 N·m, then the guide pins.")]
    boxes = [r[0] for r in runs]
    assert places.keys("It takes 128 N·m [1].") == ["128"]
    assert places.holding(runs, boxes, places.keys("It takes 128 N·m [1].")) == [(10, 44, 300, 56)]
    assert places.holding(runs, boxes, []) == []
    broken = [((10, 10, 300, 22), "the door sill of the mill formerly called Mill No."), ((10, 24, 300, 36), "2, on its river face, and its elevation is 412.7 feet")]
    assert places.holding(broken, [r[0] for r in broken], places.keys("The mill was formerly called Mill No. 2 [1].")) == []
    dated = runs + [((10, 60, 300, 72), "Production range 2019-03 through 2022-06")]
    assert places.holding(dated, [r[0] for r in dated], ["128", "2019-03"]) == [(10, 44, 300, 56)]


def test_quotes_drop_list_bullets():
    page = "• Every gauge is checked before the shift.\n\n• The pressure must read 6 bar."
    assert places.quoted("The pressure must read 6 bar [1].", ["• The pressure must read 6 bar."], page) == ["The pressure must read 6 bar."]


def test_a_passage_that_shares_only_the_year_and_month_is_not_quoted_beside_the_value():
    page = ("| Date | Type | Details and reference | Money out £ | Balance £ |\n|---|---|---|---|---|\n"
            "| 12 Mar | DD | WEXMOOR ENERGY | 410.22 | 118,319.17 |\n| 14 Mar | FP | FENWRIGHT FIXINGS FF 240306 | 2,580.00 | 115,739.17 |\n\n"
            "The charge for the period 1 February to 29 February 2024 was debited on 28 March. It is included in money out above.\n")
    claim = "Probably: Invoice F-2291 was paid on 14 March 2024 for the amount of £2,580.00 [1]."
    got = places.quoted(claim, places.told_by(claim, page, []), page)
    assert got and "2,580.00" in got[0] and not any("debited on 28 March" in q for q in got)


def test_a_claim_whose_best_part_is_a_heading_still_gets_a_quote():
    """g23: 18 of 847 sources had nothing under them because the best part was a heading, and headings are not shown."""
    text = "### Wage rates at the reopened mill, October 1, 1923\n\nThe newly rebuilt mill reopened on Monday, October 1, 1923, with fourteen looms running.\n"
    claim = "The mill reopened on October 1, 1923, with fourteen looms [1]."
    assert "fourteen looms" in places.quoted(claim, ["### Wage rates at the reopened mill, October 1, 1923"], text)[0]
    text = "#### The maximum dose is 600 mg per 24 hours, reduced from 900 mg.\n\nCount every dose in the preceding 24 hours.\n"
    claim = "The maximum dose is 600 mg per 24 hours, down from 900 mg [1]."
    assert places.quoted(claim, ["#### The maximum dose is 600 mg per 24 hours, reduced from 900 mg."], text) == ["The maximum dose is 600 mg per 24 hours, reduced from 900 mg."]
    text = ("## Schedule of Hourly Wage Rates at the Reopened Cortwen Mill, 1923\n\n| Trade | Rate |\n|---|---|\n| Weaver | 0.42 |\n\n"
            "Neighbors, craftsmen, and friends of Cortwen Falls: we refused, because we knew the temper of the masons, carpenters, farmers, and mill hands.\n")
    claim = 'It is also referred to as the "Cortwen Mill" in a wage schedule [2].'
    got = places.quoted(claim, ["## Schedule of Hourly Wage Rates at the Reopened Cortwen Mill, 1923"], text)
    assert got and "Cortwen Mill" in got[0] and "masons" not in got[0]


def test_a_tables_column_names_are_no_quote_when_a_row_is_there():
    text = "| Part Number | Description | Qty per Vehicle |\n|---|---|---|\n| KMW-40218-B | Caliper bracket bolt | 4 |\n"
    got = places.quoted("Part number KMW-40218-B, and 4 are required per vehicle [1].", ["| Part Number | Description | Qty per Vehicle |", "| KMW-40218-B | Caliper bracket bolt | 4 |"], text)
    assert got == ["Part Number: KMW-40218-B; Description: Caliper bracket bolt; Qty per Vehicle: 4"]


def test_a_rows_column_names_are_found():
    text = "Fines\n| Item | Fine |\n| --- | --- |\n| 1 (a) | Cr 250 |\n| 2 | Cr 50 |\n\nNotes"
    assert places.head_of("| 2 | Cr 50 |", text) == "| Item | Fine |"
    assert places.head_of("| Item | Fine |", text) == places.head_of("Notes", text) == places.head_of("| 3 | Cr 1 |", text) == ""


def test_locate_prefix_and_single_digit_numbers_do_not_pollute_quotes():
    text = (
        "Growing-season weather stayed near norms, but Lisdune Flats experienced an acute dry spell in summer 2016.\n\n"
        "Table 2. Composition of the working artificial root exudate solution applied across all four upland sites."
    )
    claim = 'In "In situ exudate injection primes subsoil carbon across four upland sites" (5 Nov 2018), page 2: Lisdune Flats experienced an acute dry spell [1].'
    parts = places.told_by(claim, text)
    got = places.quoted(claim, parts, text)
    assert len(got) == 1 and "Lisdune Flats" in got[0] and "Table 2" not in got[0]

    page = "Margaret Oduya retired on 31 December 2024.\n\nNote 2 covers depreciation across assets."
    parts2 = places.told_by("Margaret Oduya retired after 2 decades as director [1].", page)
    assert "Margaret Oduya" in parts2[0]

    exam = (
        "Table 3. Marking scheme for 2024 Question 3.\n\n"
        "| Part | Model Answer |\n|---|---|\n"
        "| 2(c) | Spilling breakers occur on gentle slopes; surging breakers occur on very steep beach faces. |\n"
        "| 3(c) | Deep ocean tsunami wave height is typically under one metre. |"
    )
    also_claim = '.\n\nAlso in your documents:\n- "Past Examination Papers 2023–2024" (30 Apr 2025): Describes spilling on gentle slopes and surging on very steep beach faces [6].'
    parts3 = places.told_by(also_claim, exam)
    assert "Spilling breakers" in parts3[0] and "Table 3" not in parts3[0]


def test_quote_contains_signed_one_digit_percent_and_stripped_scale_numbers():
    long_p = (
        "We set out to repeat the 2014 subsoil priming protocol using loess from the ridge. "
        "Primed carbon loss, defined as the absolute difference in cumulative CO2-C between amended and control jars, "
        "was −3% of control respiration, with a confidence interval spanning zero. "
        "We therefore found no evidence of exudate-induced priming in this soil under these conditions. "
        "We do not read this as evidence that priming is absent from subsoils in general.\n\n"
        "Section 3 describes the gas analyser intervals."
    )
    claim = "The replication found no evidence of priming in loess subsoil, with an estimate of −3% of control respiration [1]."
    qs = places.quoted(claim, places.told_by(claim, long_p), long_p)
    assert any("−3%" in q for q in qs) and not any("Section 3" in q for q in qs)

    table = (
        "The primary financial statements of Oakridge Joinery Ltd for the year ended 31 December 2024 follow below.\n\n"
        "| Line item | 2024 (£000) | 2023 (£000) |\n| --- | --- | --- |\n"
        "| Profit for the financial year | 404 | 347 |\n"
        "| Equity dividends paid | (150) | (120) |\n"
        "| At 31 December 2024 | 1,971 | 1,717 |"
    )
    c_prof = "Oakridge Joinery Ltd reported a profit for the financial year of £404k for the year ended 31 December 2024 [1]."
    q_prof = places.quoted(c_prof, places.told_by(c_prof, table), table)
    assert any("404" in q for q in q_prof)
    c_div = "Equity dividends paid for the year ended 31 December 2024 were £150k [2]."
    q_div = places.quoted(c_div, places.told_by(c_div, table), table)
    assert any("150" in q for q in q_div)


def test_column_head_only_marker_is_dropped_when_sibling_has_the_row(tmp_path):
    store = Store(tmp_path / "lib.db")
    with store.writing() as db:
        doc = db.execute("INSERT INTO docs(sha256, path, title, dated, pages, status) VALUES('h1', 'b.pdf', 'Service Bulletins', '2024-02-20', 2, 'done')").lastrowid
        p1 = (
            "Service Bulletin SB-22-04: Mounting bracket hardware.\n\n"
            "Table 1. Replacement Hardware\n\n"
            "| Part Number | Description | Qty per Vehicle | Remarks |\n"
            "| --- | --- | --- | --- |"
        )
        p2 = (
            "| Part Number | Description | Qty per Vehicle | Remarks |\n"
            "| --- | --- | --- | --- |\n"
            "| KMW-40218-B | Replacement bracket bolt, M14x1.5x42 | 4 | Discard removed hardware |"
        )
        db.execute("INSERT INTO pages(doc, page, status, text) VALUES(?, 1, 'text', ?), (?, 2, 'text', ?)", (doc, p1, doc, p2))
    sources = answer.Sources(store)
    sources.number(doc, 1)
    sources.number(doc, 2)
    out = answer.done("The part number for the replacement bolts is KMW-40218-B, and 4 are required per vehicle [1][2].", sources)
    assert out["text"].endswith("[1].")
    assert list(out["citations"]) == [1]
    assert out["citations"][1]["page"] == 2
    assert any("KMW-40218-B" in q for q in out["citations"][1]["quotes"])
    # A sole marker pointing at a header-only page stays (never leave a sentence uncited)
    sole = answer.done("The replacement hardware table lists Part Number, Description, Qty per Vehicle, and Remarks [1].", sources)
    assert "[1]" in sole["text"] and sole["citations"][1]["page"] == 1


def test_unsupported_extra_marker_is_dropped_but_corroboration_stays(tmp_path):
    store = Store(tmp_path / "lib.db")
    with store.writing() as db:
        doc = db.execute("INSERT INTO docs(sha256, path, title, dated, pages, status) VALUES('h2', 'reg.pdf', 'Street Trading Regulation', '2026-03-01', 10, 'done')").lastrowid
        p10 = (
            "(1) A person who does an act described in Schedule 1 commits an offence and is liable on conviction to the fine entered.\n\n"
            "| Item | Description of offence | Fine |\n| --- | --- | --- |\n"
            "| 1 (a) | Trading in a street without a permit where a permit is required under Part 4 — first offence | Cr 250 |"
        )
        p8 = (
            "(2) The applicant shall give in the application:\n\n"
            "• (b) the applicant's registration number under Part 1, where the applicant is required to be registered,\n\n"
            "• (c) a description of the goods to be sold."
        )
        p5 = "| Component | Weight |\n| --- | --- |\n| Final exam | 60% |"
        p6 = "The final exam takes place on 9 December 2025. It lasts 2 hours and counts for 60% of your course mark."
        db.execute(
            "INSERT INTO pages(doc, page, status, text) VALUES(?, 10, 'text', ?), (?, 8, 'text', ?), (?, 5, 'text', ?), (?, 6, 'text', ?)",
            (doc, p10, doc, p8, doc, p5, doc, p6),
        )
    s1 = answer.Sources(store)
    s1.number(doc, 10)
    s1.number(doc, 8)
    out = answer.done("A person who trades in a street without a permit where a permit is required under Part 4 is liable on conviction to a fine of Cr 250 for a first offence [1][2].", s1)
    assert out["text"].endswith("[1].")
    assert list(out["citations"]) == [1] and out["citations"][1]["page"] == 10

    # Negative: a second page that independently states a claimed value (60%) stays
    s2 = answer.Sources(store)
    s2.number(doc, 6)
    s2.number(doc, 5)
    both = answer.done("The final exam takes place on 9 December 2025 and counts for 60% of your course mark [1][2].", s2)
    assert "[1][2]" in both["text"] and len(both["citations"]) == 2

    # Negative: when a claim states a computed total (£550) not covered by kept markers, do not drop a supporting price-table page
    with store.writing() as db:
        cat = db.execute("INSERT INTO docs(sha256, path, title, dated, pages, status) VALUES('h2b', 'cat.pdf', 'Furniture Catalogue', '2025-01-01', 7, 'done')").lastrowid
        c7 = "Delivery becomes a flat £40, and is free on orders over £600."
        c2 = "Wren Dining Chair — optional painted teal finish adds £20."
        c6 = "| Code | Model | Price (inc. VAT) |\n| --- | --- | --- |\n| HD-102 | Wren Dining Chair | £255 |"
        db.execute("INSERT INTO pages(doc, page, status, text) VALUES(?, 7, 'text', ?), (?, 2, 'text', ?), (?, 6, 'text', ?)", (cat, c7, cat, c2, cat, c6))
    s3 = answer.Sources(store)
    s3.number(cat, 7)
    s3.number(cat, 2)
    s3.number(cat, 6)
    calc = answer.done("The total cost for 2 teal Wren Dining Chairs is £550, plus a £40 delivery charge as the order is under £600 [1][2][3].", s3)
    assert "[1][2][3]" in calc["text"] and len(calc["citations"]) == 3

    # Negative: do not drop a second page whose full text supplies a claim word ('speed') missing from the kept marker's matched passage
    with store.writing() as db:
        sl = db.execute("INSERT INTO docs(sha256, path, title, dated, pages, status) VALUES('h2c', 'sl.pdf', 'Wave Slides', '2025-09-22', 116, 'done')").lastrowid
        p116 = "| Formula | Use it for | Condition |\n| --- | --- | --- |\n| L = gT²/2π | Wavelength from period | Deep water only |"
        p63 = "Deep-water wave speed\n\nSubscript 0 = deep water\n\nc_0 = g T / (2 pi)"
        db.execute("INSERT INTO pages(doc, page, status, text) VALUES(?, 116, 'text', ?), (?, 63, 'text', ?)", (sl, p116, sl, p63))
    s4 = answer.Sources(store)
    s4.number(sl, 116)
    s4.number(sl, 63)
    wave = answer.done("Wavelength is L = gT²/2π and speed is c = gT/2π for deep water [1][2].", s4)
    assert "[1][2]" in wave["text"] and len(wave["citations"]) == 2


def test_heading_date_fallback_and_weak_secondary_quote_filter(tmp_path):
    store = Store(tmp_path / "lib.db")
    with store.writing() as db:
        bank_doc = db.execute("INSERT INTO docs(sha256, path, title, dated, pages, status) VALUES('h3', 'bank.pdf', 'Bank Statements', '2024-03-31', 4, 'done')").lastrowid
        inv_doc = db.execute("INSERT INTO docs(sha256, path, title, dated, pages, status) VALUES('h4', 'inv.pdf', 'Supplier Invoices', '2024-02-15', 7, 'done')").lastrowid
        bank_p4 = (
            "| Date | Type | Details and reference | Money out £ | Balance £ |\n| --- | --- | --- | --- | --- |\n"
            "| 14 Mar | FP | FENWRIGHT FIXINGS FF 240306 | 2,580.00 | 115,739.17 |\n\n"
            "### Reading your statement\n\n"
            "BGC Bank giro credit BP Bulk payment CHG Charge DD Direct Debit DEB Debit card payment FP Faster Payment SO Standing order"
        )
        inv_p7 = (
            "# Invoice F-2291 — 15 February 2024\n\n"
            "Supplier: Fenwright Fixings Ltd, Wakefield. Company Reg. No. 03941827. "
            "Purchase Order: PO-2024-0118 (dated 09 February 2024). Delivery Note: DN-88412 — Delivered 14 February 2024.\n\n"
            "Fenwright Fixings Ltd — Invoice F-2291 Summary & Accounts Verification Box\n\n"
            "## Invoice Date 15 February 2024"
        )
        db.execute("INSERT INTO pages(doc, page, status, text) VALUES(?, 4, 'text', ?), (?, 7, 'text', ?)", (bank_doc, bank_p4, inv_doc, inv_p7))
    sources = answer.Sources(store)
    sources.number(bank_doc, 4)
    sources.number(inv_doc, 7)
    ans = (
        "The documents show a payment of 2,580.00 to FENWRIGHT FIXINGS FF 240306 on 14 Mar [1]. "
        "This is the probable payment: the bank line has the same firm and amount but doesn't name F-2291 [1][2].\n\n"
        "Also in your documents:\n"
        '- "Supplier Invoices" (15 Feb 2024), page 7: Invoice F-2291 was issued on 15 February 2024 for 2,580.00 [2].'
    )
    out = answer.done(ans, sources)
    assert "[1][2]" in out["text"]
    assert not any("BGC Bank giro credit" in q for q in out["citations"][1]["quotes"])
    assert any("15 February 2024" in q for q in out["citations"][2]["quotes"])

    # Concise heading holding missing invoice code + date is appended even when two body quotes already hold values,
    # while a heading whose only missing key already appears in the document title is not echoed.
    p15 = (
        "# Invoice OPH-1068 — 14 June 2024\n\n"
        "Hire Item 1: 6m Compact Telehandler — 3 weeks @ £499.00\n\n"
        "Invoice Total: £2,160.00"
    )
    c15 = "Invoice OPH-1068 (14 June 2024) for a 6m Compact Telehandler is £2,160.00 [1]."
    q15 = places.quoted(c15, places.told_by(c15, p15), p15, most=2, title="Supplier Invoices 2024")
    assert any("OPH-1068" in q and "14 June 2024" in q for q in q15)
    assert any("2,160.00" in q for q in q15)

    p_err = "# OCN 1140 Errata, Autumn 2025\n\nM2 period should read 12 h 25 min."
    c_err = "OCN 1140 errata corrects M2 period to 12 h 25 min [1]."
    q_err = places.quoted(c_err, places.told_by(c_err, p_err), p_err, most=1, title="OCN 1140 Errata")
    assert len(q_err) == 1 and "12 h 25 min" in q_err[0]
    assert places.date_keys("2024-02-15") == {"d:15:feb"} and places.date_keys("15th February 2024") == {"d:15:feb"}

    # Heading fallback must never evict a substantive body paragraph when adding a form heading
    p_form = (
        "### IR-3S Tax Year 2025 – entered values\n\n"
        "Payment of any balance shown in Box 30 is due by the filing deadline. Pay using the reference printed at the top of your notice.\n\n"
        "Filed online 19 Jan 2026"
    )
    c_form = "For IR-3S Tax Year 2025, pay using the reference printed at the top of your notice [1]."
    q_form = places.quoted(c_form, places.told_by(c_form, p_form), p_form, most=2, title="Tax Returns 2025-2026")
    assert any("Pay using the reference" in q for q in q_form)
    assert any("IR-3S Tax Year 2025" in q for q in q_form)

    # Fallback: if initial parts omitted the passage holding the stated number, quoted() pulls the passage that holds it
    page = "General remarks about the annual trial and its setting.\n\nMeasured decline was −3% of baseline output."
    q_fb = places.quoted("The trial measured a decline of −3% [1].", ["General remarks about the annual trial and its setting."], page, most=1)
    assert any("−3%" in q for q in q_fb)


def test_a_part_that_shares_one_plain_word_with_the_sentence_is_not_shown_as_what_it_says():
    """ux-10 researcher: "response" alone put a passage on another site's profile under the first study's result."""
    page = "The Brindle Howe profile was sampled in three layers and logged.\n\nEach layer had its own response."
    assert places.told_by("The first study found a large priming response in a loess subsoil.", page) == []
    assert places.told_by("The Brindle Howe profile was sampled in three layers.", page)[0].startswith("The Brindle Howe profile")


def test_absence_wordings_are_taken_as_saying_the_page_gives_nothing():
    for s in ('"Residential Lease" (12 Aug 2024), page 5, does not provide a deposit amount [1].',
              "The report lacks a sample size [1].",
              "The document has no signature date [1].",
              "The source contains no figure for the cost [1].",
              "The deposit amount is not stated in the lease [1].",
              "The closing date is not given [1].",
              "Page 4 does not include the dosage [1].",
              "The page gives no fee [1].",
              "Does not provide a maximum milligram dose for Halvorine [2].",
              "No maximum dose is given in the leaflets [2].",
              "No dosing intervals are listed [2].",
              "The leaflet does not provide a maximum dose [2].",
              "The instructions do not specify a torque [1]."):
        assert places.not_given(s) is not None, s


def test_a_sentence_that_states_something_is_no_absence():
    for s in ("The policy does not include flood cover [1].",
              "The tenant has no right to sublet the flat [1].",
              "The fee is not given to the tenant until May [1].",
              "The report lacks a sample size but gives 2,580 responses [1].",
              "The document has no fee above 2,580 [1].",
              "The deposit is 2,580.00 [1].",
              "The lease does not include parking [1].",
              "The contract has no break clause for the first year [1].",
              "No dose is given to children under 12 [2].",
              "The documents do not state any loot for it.\n\nAlso in your documents:\n- Salt Port (12 Jun 2021): The rumour is true and involves the keeper's shade [1]",
              "The page does not list a fee. A lost card is charged once at the desk [1]"):
        assert places.not_given(s) is None, s
    assert places.not_given("The rumour is true. The page does not list a fee [1]") is not None


def test_an_amount_with_zero_cents_is_the_same_amount():
    assert "2580" in places.num_keys("2,580") & places.num_keys("2,580.00") & places.num_keys("2580.00")
    assert not {"12", "7"} & places.num_keys("12.50 and 7.00")
    lines = "## Deposit\n\nThe deposit is 2,580.00 and is held by the agent.\n\nThe rent is due on the first day of the month."
    assert places.quoted("The deposit is 2,580 [1].", places.told_by("The deposit is 2,580 [1].", lines), lines)[0].startswith("The deposit is 2,580.00")


def test_a_sentence_that_only_says_what_is_missing_shows_no_quote_of_its_own(tmp_path):
    s = Store(tmp_path / "t.db")
    doc = s.add_doc("x", tmp_path / "fees.pdf", "Fees")
    s.add_page(doc, 1, "text", PAGE, "", (612, 792))
    s.add_page(doc, 2, "text", PAGE.replace("12.50", "13.00"), "", (612, 792))
    sources = answer.Sources(s)
    sources.number(doc, 1)
    sources.number(doc, 2)
    got = answer.done("The page does not provide a fee for a lost card in another currency [1]. A late payment costs 7.00 [2]. The page has no fee for a replacement pin [2].", sources)
    assert got["citations"][1]["quotes"] == [] and got["marks"][0]["parts"] == [] and got["marks"][0]["boxes"] == []
    assert got["marks"][2]["parts"] == got["marks"][1]["parts"] == ["| Late payment | each month | 7.00 |"]
    assert any("7.00" in q for q in got["citations"][2]["quotes"])
    json.dumps(got)
