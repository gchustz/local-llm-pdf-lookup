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
    dated = runs + [((10, 60, 300, 72), "Production range 2019-03 through 2022-06")]
    assert places.holding(dated, [r[0] for r in dated], ["128", "2019-03"]) == [(10, 44, 300, 56)]


def test_quotes_drop_list_bullets():
    page = "• Every gauge is checked before the shift.\n\n• The pressure must read 6 bar."
    assert places.quoted("The pressure must read 6 bar [1].", ["• The pressure must read 6 bar."], page) == ["The pressure must read 6 bar."]


def test_a_claim_whose_best_part_is_a_heading_still_gets_a_quote():
    """g23: 18 of 847 sources had nothing under them because the best part was a heading, and headings are not shown."""
    text = "### Wage rates at the reopened mill, October 1, 1923\n\nThe newly rebuilt mill reopened on Monday, October 1, 1923, with fourteen looms running.\n"
    claim = "The mill reopened on October 1, 1923, with fourteen looms [1]."
    assert "fourteen looms" in places.quoted(claim, ["### Wage rates at the reopened mill, October 1, 1923"], text)[0]
    text = "#### The maximum dose is 600 mg per 24 hours, reduced from 900 mg.\n\nCount every dose in the preceding 24 hours.\n"
    claim = "The maximum dose is 600 mg per 24 hours, down from 900 mg [1]."
    assert places.quoted(claim, ["#### The maximum dose is 600 mg per 24 hours, reduced from 900 mg."], text) == ["The maximum dose is 600 mg per 24 hours, reduced from 900 mg."]


def test_a_tables_column_names_are_no_quote_when_a_row_is_there():
    text = "| Part Number | Description | Qty per Vehicle |\n|---|---|---|\n| KMW-40218-B | Caliper bracket bolt | 4 |\n"
    got = places.quoted("Part number KMW-40218-B, and 4 are required per vehicle [1].", ["| Part Number | Description | Qty per Vehicle |", "| KMW-40218-B | Caliper bracket bolt | 4 |"], text)
    assert got == ["Part Number: KMW-40218-B; Description: Caliper bracket bolt; Qty per Vehicle: 4"]
