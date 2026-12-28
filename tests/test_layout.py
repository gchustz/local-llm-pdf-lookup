"""Reading of tables and signs: cases that went wrong once."""
import io

import pypdfium2 as pdfium
import pytest
from reportlab.pdfgen import canvas

from pdfrag import document, layout

ROWS = [("Studio day, from 1 July 2025", "£380", "Drawing time, meetings and a tidy set of working sketches", "for your team"),
        ("Character development", "By project", "Exploratory drawings, agreed views and expressions, notes", "for anyone else drawing the character"),
        ("Editorial artwork and covers", "By commission", "Roughs, finished artwork and a licence for the agreed uses", ""),
        ("Posters", "By commission", "Artwork to the specification of your printer, with lettering", "and one round of changes")]


def read(draw):
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(595, 842))
    draw(c)
    c.save()
    pdf = pdfium.PdfDocument(buf.getvalue())
    return document.page_text(document.layout([layout.Page(pdf[i]) for i in range(len(pdf))])[0])


def wrapped_table(c, y):
    """A table with one line under its header, whose last column wraps while the others don't."""
    c.setFont("Helvetica-Bold", 9)
    for x, t in ((43, "Work"), (217, "Rate"), (306, "What to allow for")):
        c.drawString(x, y, t)
    c.line(39, y - 4, 557, y - 4)
    c.setFont("Helvetica", 9)
    y += 1
    for name, rate, what, more in ROWS:
        y -= 16
        for x, t in ((43, name), (217, rate), (306, what)):
            c.drawString(x, y, t)
        if more:
            y -= 11
            c.drawString(306, y, more)
    return y


def test_wrapped_cells_stay_in_their_row():
    """Four columns that wrap in different places once looked like two columns of text."""
    rows = [("Deep-water wave", "h > L/2", "h/L > 1/2", "Speed set by wavelength; bottom", "ignored"),
            ("Intermediate-water", "L/20 < h < L/2", "1/20 < h/L < 1/2", "Both wavelength and depth matter", "wave"),
            ("Shallow-water wave", "h < L/20", "h/L < 1/20", "Speed set by depth; wavelength", "ignored")]

    def draw(c):
        c.setFont("Helvetica-Bold", 11)
        for x, t in ((37, "Class"), (184, "Condition on"), (300, "Condition as h/L"), (400, "Behaviour")):
            c.drawString(x, 700, t)
        c.drawString(184, 686, "depth")
        c.line(33, 681, 590, 681)
        c.setFont("Helvetica", 11)
        y = 685
        for a, b, d, e, more in rows:
            y -= 17
            for x, t in ((37, a), (184, b), (300, d), (400, e)):
                c.drawString(x, y, t)
            if more:
                y -= 14
                c.drawString(37 if more == "wave" else 400, y, more)
    text = read(draw)
    assert "| Deep-water wave | h > L/2 | h/L > 1/2 | Speed set by wavelength; bottom ignored |" in text
    assert "| Intermediate-water wave | L/20 < h < L/2 | 1/20 < h/L < 1/2 | Both wavelength and depth matter |" in text


def test_note_under_a_table_does_not_tear_it():
    def draw(c):
        y = wrapped_table(c, 700)
        c.drawString(40, y - 24, "The day rate here replaces the one I quoted earlier.")
        c.drawString(40, y - 50, "Another paragraph follows, and it runs over the whole width of the page as usual.")
    text = read(draw)
    assert "| Studio day, from 1 July 2025 | £380 | Drawing time, meetings and a tidy set of working sketches for your team |" in text
    assert "The day rate here replaces the one I quoted earlier." in text


def test_dash_in_an_empty_cell_stays_there():
    def draw(c):
        c.setFont("Helvetica-Bold", 10)
        for x, t in ((40, "Jar"), (120, "Flux"), (150, "Note")):
            c.drawString(x, 700, t)
        c.line(38, 696, 400, 696)
        c.setFont("Helvetica", 10)
        for k, (jar, flux, note) in enumerate((("A-1", "4.82", "All went well"), ("A-2", "–", "Septum leaked on day 11"), ("A-3", "5.11", "All went well"),
                                               ("A-4", "4.65", "Sealed again on day 7"))):
            for x, t in ((40, jar), (120, flux), (150, note)):
                c.drawString(x, 680 - 16 * k, t)
    text = read(draw)
    assert "| A-2 | – | Septum leaked on day 11 |" in text


def test_cells_that_nearly_touch_are_parted():
    """The header of one column ends right where the next one begins."""
    def draw(c):
        c.setFont("Helvetica-Bold", 10)
        second = 110 + c.stringWidth("Dry soil (g)", "Helvetica-Bold", 10) + 3
        for x, t in ((40, "Jar"), (110, "Dry soil (g)"), (second, "Carbon (mg)"), (260, "Status")):
            c.drawString(x, 700, t)
        c.line(38, 696, 400, 696)
        c.setFont("Helvetica", 10)
        for k in range(6):
            for x, t in ((40, f"A-{k}"), (110, f"5{k}.1"), (second, f"7{k}.4"), (260, "Included")):
                c.drawString(x, 680 - 16 * k, t)
    text = read(draw)
    assert "| Jar | Dry soil (g) | Carbon (mg) | Status |" in text
    assert "| A-3 | 53.1 | 73.4 | Included |" in text


def test_two_text_columns_stay_apart():
    words = "the tide rises and falls twice a day along this coast and the water moves sand from one end of the bay to the other".split()

    def draw(c):
        c.setFont("Helvetica", 10)
        for x, shift in ((40, 0), (310, 7)):
            for k in range(20):
                c.drawString(x, 700 - 13 * k, " ".join(words[(k * 5 + shift + j) % len(words)] for j in range(9)))
    assert "|" not in read(draw)


def test_number_in_the_middle_of_a_sentence_begins_no_item():
    """"for fifteen / (15) days after written notice" once became a list item that had lost its clause."""
    lines = ["18.1 The Tenant is in default if rent stays unpaid for a period of fifteen",
             "(15) days after written notice from the Landlord, and the Landlord may then end",
             "this Lease. The Tenant pays the cost of the notice and of any later one."]

    def draw(c):
        c.setFont("Helvetica", 10)
        for k, t in enumerate(lines):
            c.drawString(60, 700 - 13 * k, t)
    assert "a period of fifteen (15) days after written notice" in read(draw)


def test_numbered_items_stay_items():
    lines = ["The Landlord may do any of the following after the notice has run out, and:", "(1) end the Lease and take back the Premises with all that belongs to them;",
             "(2) let the Premises to someone else for the rest of the term of this Lease;", "(3) ask for the rent of the next three months in one sum at the same time."]

    def draw(c):
        c.setFont("Helvetica", 10)
        for k, t in enumerate(lines):
            c.drawString(60, 700 - 13 * k, t)
    text = read(draw)
    assert all(any(b.startswith(f"({n})") for b in text.split("\n")) for n in (1, 2, 3))


def test_small_labels_go_with_their_larger_values():
    """Boxes of a form: "Code 6" over "Dose held" in larger type once read as if each value were the heading of the next label."""
    def draw(c):
        for k, (label, value) in enumerate((("Code 4", "Patient away from ward"), ("Code 5", "Patient refused"), ("Code 6", "Dose held by prescriber"), ("Code 7", "Drug not in stock"))):
            c.setFont("Helvetica", 8)
            c.drawString(60, 700 - 36 * k, label)
            c.setFont("Helvetica-Bold", 11)
            c.drawString(60, 687 - 36 * k, value)
    text = read(draw)
    assert "Code 6: Dose held by prescriber" in text and "Code 5: Patient refused" in text


class Frame:
    w, h = 612, 792


def graph(dots):
    """A scanned page with a curve between two axes."""
    from PIL import Image, ImageDraw
    im = Image.new("L", (1224, 1584), 245)
    d = ImageDraw.Draw(im)
    if dots:
        d.line([(240, 340), (240, 900), (1060, 900)], fill=20, width=5)
        d.line([(240, 620), (380, 400), (560, 470), (800, 680), (1060, 780)], fill=20, width=8)
        for k in range(8):
            d.line([(225, 340 + 70 * k), (240, 340 + 70 * k)], fill=20, width=5)
    return im


def test_graph_in_thin_lines_on_a_scan_is_a_picture():
    axis = [(100, 170 + 35 * k, 112, 180 + 35 * k) for k in range(8)]  # the numbers beside it, as OCR finds them
    found = layout.ink_figures(graph(True), 2.0, axis, Frame)
    assert len(found) == 1
    x0, y0, x1, y1 = found[0]
    assert x0 <= 100 and x1 > 520 and y0 < 180 and y1 > 440
    assert layout.ink_figures(graph(False), 2.0, axis, Frame) == []


def test_photo_on_a_large_broadsheet_scan_is_a_picture():
    """A 170x150 pt photograph on a broadsheet newspaper page (< 4% of page area) must still be found."""
    from PIL import Image, ImageDraw

    class Broadsheet:
        w, h = 791, 1134

    im = Image.new("L", (Broadsheet.w * 2, Broadsheet.h * 2), 235)
    d = ImageDraw.Draw(im)
    d.rectangle((60, 620, 400, 920), fill=40)
    found = layout.ink_figures(im, 2.0, [], Broadsheet)
    assert len(found) == 1
    x0, y0, x1, y1 = found[0]
    assert x0 <= 40 and x1 >= 190 and y0 <= 320 and y1 >= 450


def two_pages(first, second):
    """A table in four columns, ruled under its header, that fills one page and goes on on the next one under the same header."""
    def draw(c):
        for rows, y in ((first, 60 + 17 * len(first)), (second, 780)):
            c.setFont("Helvetica-Bold", 10)
            for x, t in zip((40, 190, 280, 340), ("Item", "Thread", "Torque", "Notes")):
                c.drawString(x, y, t)
            c.line(38, y - 5, 560, y - 5)
            c.setFont("Helvetica", 10)
            for r in rows:
                y -= 17
                for x, t in zip((40, 190, 280, 340), r):
                    c.drawString(x, y, t)
            c.showPage()
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(595, 842))
    draw(c)
    c.save()
    pdf = pdfium.PdfDocument(buf.getvalue())
    return [document.page_text(p) for p in document.layout([layout.Page(pdf[i]) for i in range(2)])]


BOLTS = [("Guide pins", "M10", "32", "Hold the flats with a thin spanner."), ("Drum screws", "M8", "14", "Heads must finish flush."), ("Hub nut", "M30", "250", "Use a new nut every time.")]


def test_row_that_breaks_at_the_end_of_a_page_is_one_row():
    one, two = two_pages(BOLTS + [("Brake hose to", "M10x1.0", "28", "Fit a new copper")], [("caliper bolt", "", "", "washer on each side."), ("Eye bolts", "M14", "130", "Clean the face first."), *BOLTS])
    whole = "| Brake hose to caliper bolt | M10x1.0 | 28 | Fit a new copper washer on each side. |"
    assert whole in one and whole in two
    assert "| Eye bolts | M14 | 130 | Clean the face first. |" in two


def test_rows_of_a_group_are_not_taken_for_a_broken_row():
    rows = [("Pumps", "P-1", "3", "North hall"), ("", "P-2", "4", "South hall"), ("Fans", "F-1", "2", "Roof")]
    one, two = two_pages(rows, [("", "F-2", "6", "Cellar"), ("Motors", "M-1", "9", "Yard"), *rows])
    assert "| Fans | F-1 | 2 | Roof |" in one and "| F-2 | 6 | Cellar |" in two


def test_complete_rows_stay_apart_at_the_end_of_a_page():
    one, two = two_pages(BOLTS + [("", "Money", "50.00", "Money in")], [("", "Money", "48.00", "Money out"), *BOLTS])
    assert "| 50.00 | Money in |" in one and "| 48.00 | Money out |" in two


def test_rest_of_a_row_may_begin_with_a_capital_or_a_bracket():
    one, _ = two_pages(BOLTS + [("Net book value at 31", "132", "948", "note 7")], [("December 2024", "", "", ""), *BOLTS])
    assert "| Net book value at 31 December 2024 | 132 | 948 | note 7 |" in one
    one, _ = two_pages(BOLTS + [("Petty cash float", "1,094", "1,500", "note 8")], [("(workshop and site)", "", "", ""), *BOLTS])
    assert "| Petty cash float (workshop and site) | 1,094 | 1,500 | note 8 |" in one
    one, two = two_pages(BOLTS + [("Total revenue", "5,310", "4,760", "note 9")], [("Cost of sales", "", "", ""), *BOLTS])
    assert "| Total revenue | 5,310" in one and "| Cost of sales |  |" in two


def test_cells_centred_in_their_rows():
    """Browsers and word processors centre cells in tables from web pages: no two cells of a row start on one line then."""
    rows = [(["Guide pins"], ["M10"], ["32"], ["Hold the flats with a thin spanner to keep the", "rubber bellows straight."]), (["Brake hose to caliper", "hollow bolt"], ["M10x1.0"], ["28"], ["Fit a new copper washer."]),
            (["Bleed screw"], ["M8x1.25"], ["9"], ["Wipe the nipple dry."]), (["Hose support to steering", "knuckle"], ["M8"], ["22"], ["Seat the small tongue in the recess."]),
            (["Disc screws"], ["M8"], ["14"], ["Draw the disc up evenly against the clean", "hub face, and then go round once", "more."])]

    def draw(c):
        c.setFont("Helvetica-Bold", 10)
        y = 700
        for x, t in zip((60, 200, 250, 300), ("Item", "Thread", "Torque", "Notes")):
            c.drawString(x, y, t)
        c.setFont("Helvetica", 10)
        for r in rows:
            high = max(map(len, r)) * 17
            for x, cell in zip((60, 200, 250, 300), r):
                for k, t in enumerate(cell):
                    c.drawString(x, y - 24 - high / 2 + (len(cell) - 1) * 8.5 - 17 * k, t)
            y -= high + 18
    text = read(draw)
    assert "| Brake hose to caliper hollow bolt | M10x1.0 | 28 | Fit a new copper washer. |" in text
    assert "| Guide pins | M10 | 32 | Hold the flats with a thin spanner to keep the rubber bellows straight. |" in text
    assert "| Disc screws | M8 | 14 | Draw the disc up evenly against the clean hub face, and then go round once more. |" in text


def test_balance_sheet_keeps_its_years():
    """The years stand over the numbers only, and the name of a group of rows stands between them and the first row."""
    rows = [("Intangible assets", "38", "44"), ("Tangible assets", "1,664", "1,510"), ("Total fixed assets", "1,702", "1,554"), ("Stocks", "540", "465"), ("Debtors", "912", "785")]

    def draw(c):
        c.setFont("Helvetica", 9)
        c.drawString(60, 760, "The balance sheet presents the position of the company at the end of the year, with the figures of the year before.")
        c.setFont("Helvetica-Bold", 9)
        for x, t in ((300, "2024"), (355, "2023")):
            c.drawString(x, 725, t)
        c.setFont("Helvetica", 9)
        c.drawString(60, 700, "Fixed assets")
        for k, r in enumerate(rows):
            for x, t in zip((60, 300, 355), r):
                c.drawString(x, 675 - 25 * k, t)
    text = read(draw)
    assert "|  | 2024 | 2023 |" in text and "| Fixed assets |  |  |" in text and "| Tangible assets | 1,664 | 1,510 |" in text


def test_caption_at_the_top_of_a_page_is_no_row():
    def draw(c):
        c.setFont("Helvetica-Bold", 9)
        c.drawString(60, 800, "Consolidated statement of cash flows")
        for x, t in ((60, "£000"), (300, "Note"), (355, "2025")):
            c.drawString(x, 775, t)
        c.setFont("Helvetica", 9)
        for k, r in enumerate((("Profit before tax", "", "914"), ("Depreciation", "2", "620"), ("Net finance costs", "3", "202"), ("Increase in inventories", "", "(150)"))):
            for x, t in zip((60, 300, 355), r):
                c.drawString(x, 750 - 25 * k, t)
    text = read(draw)
    assert "| £000 | Note | 2025 |" in text and "| Consolidated" not in text


def test_markdown_table_without_bars_at_the_sides():
    text = "Analyte | Result | Unit | Flag\n--- | --- | --- | ---\neGFR | 28 | mL/min | L\nSodium | 139 | mmol/L | \n\nFlags: H above, L below."
    blocks = document.from_markdown(text)
    assert [b.kind for b in blocks] == ["table", "text"] and blocks[0].header
    assert blocks[0].rows == [["Analyte", "Result", "Unit", "Flag"], ["eGFR", "28", "mL/min", "L"], ["Sodium", "139", "mmol/L", ""]]


def cells(rows, cols, size=8.0, line=11.3, gap=15.0, bold_first=False):
    """Segments of a table whose cells wrap: rows of cells, each a list of lines. Every cell starts at the top of its row."""
    out, y = [], 100.0
    for n, row in enumerate(rows):
        for (x0, x1), cell in zip(cols, row):
            for k, text in enumerate(cell):
                s = layout.Seg(x0, y + k * line - 6, min(x1, x0 + 4.0 * len(text)), y + k * line + 2, y + k * line, size, text)
                s.bold = len(text) if bold_first and n == 0 else 0
                out.append(s)
        y += (max(len(c) for c in row) - 1) * line + gap
    return out


def test_rows_of_long_cells_are_parted_by_the_few_wide_gaps():
    cols = [(50, 100), (110, 180), (190, 260)]
    rows = [[["Name"], ["Role"], ["Place"]],
            [["Dr Imelda", "Faraway"], ["Chair and Lead", "Author; Doctor", "in Infectious", "Pathobiology"], ["Highmere", "Infirmary"]],
            [["Dr Alasdair", "Pembrook"], ["Consultant in", "Acute Internal", "Medicine"], ["Pennworth", "Royal Hospital"]],
            [["Dr Mirabel", "Osei-Tann"], ["Consultant in", "Medical", "Microbiology"], ["Northmere", "Regional", "Reference Unit"]]]
    got = layout.table_rows(layout.lines(cells(rows, cols)), cols, [])
    assert [len(r) for r in got] == [1, 4, 3, 3]


def test_amounts_under_each_other_are_no_wrapped_cell():
    cols = [(50, 120), (130, 190), (200, 260)]
    rows = [[["Pack"], ["Rate"], ["Amount"]]] + [[[f"{n} kg bottle"], [f"£{n}4.25"], [f"£{n}05.50"]] for n in range(2, 9)]
    segs = cells(rows, cols, gap=11.3)
    for s in segs:  # a wide gap after every third line
        s.base += 5 * (round((s.base - 100) / 11.3) // 3); s.y0, s.y1 = s.base - 6, s.base + 2
    assert all(len(r) == 1 for r in layout.table_rows(layout.lines(segs), cols, []))


def test_header_without_bold_may_have_years_and_small_numbers():
    body = [["Sales", "1,240", "1,135"], ["Wages", "540", "485"], ["Profit", "160", "(14)"]]
    assert layout.names_columns([["Year to 31 March", "2024", "2023"]] + body)
    assert layout.names_columns([["Results (£'000)", "2024", "2023"]] + body) and layout.names_columns([["Results", "2024 (£)", "2023 (£)"]] + body)
    assert layout.names_columns([["Code", "Full term", "Ward 7 usage note"], ["BD", "Twice daily", "08:00 and 20:00"], ["QDS", "Four times daily", "at 48 h"]])
    assert not layout.names_columns([["Timber", "115", "95"]] + body)
    assert not layout.names_columns([["Anna", "born 1950", "died 2011"], ["Bert", "born 1944", "died 2001"], ["Cleo", "born 1961", "died 2020"]])


def test_header_row_repeated_on_every_page_is_no_running_header():
    line = lambda y, *cells: [layout.Seg(x, y - 6, x + 5 * len(t), y + 2, y, 8, t) for x, t in cells]
    table = line(36, (58, "Segment line item"), (306, "2024"), (342, "2023")) + [s for k in range(6) for s in line(70 + 20 * k, (58, f"Cost {k}"), (306, "310"), (342, "295"))]
    running = line(36, (58, "Hollin Ridge Joinery Ltd"), (500, "Annual report")) + [s for k in range(6) for s in line(70 + 20 * k, (58, f"Cost {k}"), (306, "310"), (342, "295"))]
    assert document.heads_table(table[:3], table, 600)
    assert not document.heads_table(running[:2], running, 600)


def test_stretched_line_is_put_together_and_cells_are_not():
    def line(y, gaps, texts, x=50.0):
        out = []
        for t, g in zip(texts, [0, *gaps]):
            x += g
            out.append(layout.Seg(x, y - 6, x + 5 * len(t), y + 2, y, 10, t)); x += 5 * len(t)
        return out
    heading = line(100, [21, 21.2, 20.9], ["Accounting", "policies", "and", "basis"]) + line(114, [], ["preparation"])
    assert [s.text for s in layout.stretched(heading)] == ["Accounting policies and basis", "preparation"]
    table = [s for y in (100, 112, 124) for s in line(y, [30, 30], ["310", "295", "120"])]
    assert len(layout.stretched(table)) == 9
    words = [s for y in (100, 112, 124) for s in line(y, [30, 30], ["Open", "Shut", "Both"])]
    assert len(layout.stretched(words)) == 9


def test_long_rows_of_a_dense_table_stay_apart():
    cols = [(50, 130), (140, 240), (250, 380)]
    rows = [["Range", "0-6 bar", "Gauge"], ["Range", "0-10 bar", "Gauge"], ["Range", "0-16 bar", "Gauge"], ["Output", "4-20 mA", "Two wires"],
            ["Thermal error, zero", "0.02 % FS / K, typical", "Typical, compensated range 1"], ["Thermal error, span", "0.02 % FS / K, typical", "Typical, compensated range 2"], ["Weight", "90 g", "Steel"]]
    segs = cells([[[c] for c in r] for r in rows], cols, line=10.8, gap=10.8)
    assert [len(r) for r in layout.table_rows(layout.lines(segs), cols, [])] == [1] * 7


def test_bold_caption_under_a_numbered_heading_is_not_part_of_it():
    def line(y, text, bold=True, x=56):
        return layout.Seg(x, y - 7, x + 5 * len(text), y + 2, y, 10, text, len(text.replace(" ", "")) if bold else 0)
    body = [line(150 + 12 * k, "The Tenant shall pay the rent by bank transfer to the operating account.", False) for k in range(5)]
    out = []
    layout.paragraphs([line(100, "3.1 Rent payable"), line(114, "Rent for the Premises")] + body, out)
    assert [b.text for b in out][:2] == ["3.1 Rent payable", "Rent for the Premises"]
    out = []
    layout.paragraphs([line(100, "15. Commitments, related party transactions and post-balance-sheet"), line(114, "Events in the year")] + body, out)
    assert len(out) == 2  # a heading that wraps stays whole


def test_a_plain_page_is_not_its_own_title():
    from pdfrag.document import Block, best_title
    page = [Block("text", (72, 60, 500, 140), "Reading list, autumn term Week 1: Tides and coasts, chapters 1 and 2 Week 2: Reaction rates, pages 14 to 30 Week 3: no reading", 12)]
    assert best_title("", [page], "reading list") == "reading list"
    long = "The slow release of old carbon from loess subsoil under repeated additions of labelled glucose: a preregistered study"
    assert best_title("", [[Block("heading", (72, 40, 500, 80), long, 18), *page]], "paper7") == long
    assert best_title("", [[Block("text", (72, 60, 500, 70), "Minutes of 3 May", 12)]], "scan0001") == "Minutes of 3 May"
    head = [[Block("text", (10, 200, 20, 500), "arXiv:2502.06086v2 [cs.CL] 22 May 2025", 20), Block("heading", (72, 40, 500, 80), "Tides in Narrow Bays", 18)]]
    assert best_title("", head, "2502.06086") == best_title("The 2003\ufffd2004 Program", head, "x") == best_title("2502.06086", head, "2502.06086") == "Tides in Narrow Bays"
    assert best_title("Microsoft PowerPoint - Tides for schools [Read-Only] [Compatibility Mode]", head, "x") == "Tides for schools"


def test_the_columns_of_a_tilted_newspaper_page_are_found():
    from pdfrag.layout import columns
    lines = [(40 + 180 * c - 0.009 * (y - 500), y, 205 + 180 * c - 0.009 * (y - 500), y + 8, "words") for c in range(4) for y in range(60, 1000, 11)]
    tilt, gaps = columns([(40, 20, 745, 50, "A headline across")] + lines, 790, 1000)
    assert abs(tilt - 0.5) <= 0.3 and len(gaps) == 3 and all(abs(g - x) < 8 for g, x in zip(gaps, (212, 392, 572)))
    assert columns([(40, y, 560, y + 8, "words") for y in range(60, 700, 11)], 600, 800) == (0.0, [])


def test_a_heading_on_a_scan_goes_over_to_the_next_page_only():
    from pdfrag.document import passages
    from pdfrag.layout import Block
    head = lambda text, level=1: Block("heading", (0, 0, 9, 9), text, 12, level=level)
    say = lambda text: Block("text", (0, 0, 9, 9), text, 10)
    pages = [[head("Minutes"), head("10 January", 2), say("a")], [say("b"), head("14 February", 3), say("c")], [say("d")], [say("e")]]
    sections = lambda *a: [[s for _, s, t, _ in p if len(t) == 1] for p in passages(*a)]
    assert sections(pages) == [["Minutes > 10 January"], ["Minutes > 10 January", "Minutes > 10 January > 14 February"], ["Minutes > 10 January > 14 February"], ["Minutes > 10 January > 14 February"]]
    assert sections(pages, {0, 1, 2, 3}) == [["Minutes > 10 January"], ["10 January", "14 February"], ["14 February"], [""]]
    assert sections({4: pages[0], 6: pages[1]}, {4, 6}) == [["Minutes > 10 January"], ["", "14 February"]]


def test_the_fields_of_a_form_are_no_headings():
    from pdfrag.document import from_markdown
    fields = [("Supplier", "Ostler Plant Hire Ltd"), ("Invoice Number", "OPH-1068"), ("Net Amount", "£1,800.00"), ("VAT", "£360.00"), ("Invoice Total", "£2,160.00")]
    got = from_markdown("# Invoice OPH-1068\n\n" + "\n\n".join(f"### {a}\n{b}" for a, b in fields))
    assert [(b.kind, b.text) for b in got] == [("heading", "Invoice OPH-1068")] + [("text", f"{a}: {b}") for a, b in fields]
    few = from_markdown("# Minutes\n\n## 10 January\nAll were present.\n\n## 14 February\nNobody came.")
    assert [b.kind for b in few] == ["heading", "heading", "text", "heading", "text"]


def test_letters_that_windows_gives_in_two_halves():
    from pdfrag.layout import letter
    assert letter(ord("a")) == "a" and letter(0) == "�" and letter(0xAD) == "-"
    halves = "𝑥".encode("utf-16-le")
    assert letter(int.from_bytes(halves[2:], "little"), int.from_bytes(halves[:2], "little")) == "x" == letter(ord("𝑥"))
    assert letter(0xDE00, 0xD83D) == "😀"
    letter(0xDE00).encode()  # a half alone can't be stored


def test_a_page_that_puzzles_the_analysis_is_taken_line_by_line():
    from types import SimpleNamespace
    from pdfrag.document import layout, page_text
    from pdfrag.layout import Seg

    def broken():
        raise IndexError
    page = SimpleNamespace(h=800, w=600, score=1, by_dir={0: [Seg(10, 10, 50, 20, 19, 10, "one", 0), Seg(60, 10, 90, 20, 19, 10, "two", 0), Seg(10, 30, 50, 40, 39, 10, "three", 0)]}, blocks=broken)
    assert page_text(layout([page])[0]) == "one two\n\nthree"


def test_a_picture_that_is_stored_in_bands_is_one_picture():
    from pdfrag.layout import bands_joined
    bands = [(50.8, 495.8 + 56.6 * k, 288.1, 495.8 + 56.6 * (k + 1)) for k in range(4)]
    other = (312.8, 495.7, 536.2, 718.9)
    joined = bands_joined([*bands, other])
    assert len(joined) == 2 and other in joined and [round(v) for v in min(joined)] == [51, 496, 288, 722]
    tiles = [(x, y, x + 100, y + 100) for x in (0, 100) for y in (0, 100)]
    assert bands_joined(tiles) == [(0, 0, 200, 200)]
    apart = [(0, 0, 100, 100), (106, 0, 206, 100), (0, 106, 100, 206)]
    assert sorted(bands_joined(apart)) == sorted(apart)  # the pictures of a comic or a contact sheet stay apart


class _Run:
    size = 9.0

    def __init__(self, text, y, x=72.0):
        self.text, self.x0, self.x1, self.y0, self.y1, self.base = text, x, x + 5 * len(text), y, y + 9, y


def _pages(tops, score=1.0, body="The council spoke about the bridge."):
    from types import SimpleNamespace
    return [SimpleNamespace(w=612, h=792, score=score, by_dir={0: [*([_Run(t, 760)] if t else []), _Run(body, 400)]}) for t in tops]


def _left(pages):
    from pdfrag.document import drop_furniture
    drop_furniture(pages)
    return [p.by_dir[0][0].text if len(p.by_dir[0]) > 1 else "" for p in pages]


def test_a_line_whose_numbers_change_is_no_running_header():
    meetings = ["Regular Meeting, Monday, December 12, 1921", "", "", "", "Regular Meeting, Monday, 8 May 1922", "Regular Meeting, Monday, 9 October 1922", "Regular Meeting, February 12, 1923", "", "Regular Meeting, Monday, June 9, 1924"]
    for score in (1.0, 0.9):
        assert _left(_pages(meetings, score)) == meetings
        assert _left(_pages([f"Invoice No. {n}" for n in (1043, 1051, 1058, 1077)], score)) == [f"Invoice No. {n}" for n in (1043, 1051, 1058, 1077)]
        assert _left(_pages([f"Annual Report 2024 | {n}" for n in range(11, 23)], score)) == [""] * 12
        assert _left(_pages([f"Page {n} of 3" for n in (1, 2, 3)], score)) == [""] * 3


def test_currency_and_bracket_values_in_margins_are_not_page_numbers():
    kept = ["£695", "$240", "50%", "[2].", "1."]
    assert _left(_pages(kept)) == kept
    assert _left(_pages(["12", "- 12 -", "(3)", "iv", "Page 4 of 12"])) == [""] * 5


def test_headers_of_a_long_scanned_book_are_found_in_seconds():
    import random
    import time
    r = random.Random(4)
    noisy = lambda t: "".join(r.choice("aeo0lI") if r.random() < 0.08 else c for c in t)
    words = "council bridge water street vote mayor clerk order report petition school lamp engine tax road harbor".split()
    tops = [noisy("PROCEEDINGS OF THE CITY COUNCIL") if k % 2 else " ".join(r.choice(words) for _ in range(9)) for k in range(1000)]
    t = time.time()
    left = _left(_pages(tops, 0.9))
    assert time.time() - t < 20
    assert sum(not x for x in left[1::2]) > 480 and all(left[0::2])


def test_best_title_skips_numbered_items_boilerplate_and_ocr_size_jitter():
    from pdfrag.document import Block, best_title
    # Uniform-size scanned typewriter page where a numbered list item has slightly larger OCR box height than the heading
    page = [
        Block("heading", (72, 40, 420, 52), "LOAD PROPORTIONAL SAFETY BRAKE", 10.9),
        Block("heading", (72, 60, 260, 72), "Michael J. Cacciola", 11.3),
        Block("text", (72, 90, 500, 120), "This brake is a self-energizing mechanical friction brake.", 10.4),
        Block("heading", (72, 140, 420, 152), "1. Low frictional drag when driving.", 11.8),
        Block("item", (72, 160, 460, 172), "2. Smooth paying-out of an aiding load.", 10.4),
    ]
    assert best_title("", [page], "19790014377") == "LOAD PROPORTIONAL SAFETY BRAKE"
    # Uniform-size page with a running conference header before the actual heading
    conf = [
        Block("text", (72, 30, 500, 40), "Sixth International Conference on Mars (2003) 3033.pdf", 10.0),
        Block("heading", (72, 60, 500, 74), "FROM MONTANA TO MARS", 11.0),
    ]
    assert best_title("", [conf], "20030066780") == "FROM MONTANA TO MARS"
    # Scanner/underscore metadata and boilerplate headings fall through cleanly
    body = [Block("heading", (72, 40, 400, 60), "Pressure Transducer Calibration Test", 16.0)]
    assert best_title("New Image - ONLY - Scan to PDF", [body], "20090026302") == "Pressure Transducer Calibration Test"
    assert best_title("Microsoft Word - M15-4373_Abstract", [body], "20150016271") == "Pressure Transducer Calibration Test"
    legal = [
        Block("heading", (72, 40, 300, 60), "Legal Information", 18.0),
        Block("text", (72, 80, 520, 140), "The System Reference Document is provided free of charge under the terms of the Creative Commons license.", 10.0),
    ]
    assert best_title("", [legal], "SRD_CC_v5.1") == "SRD_CC_v5.1"
    # Lowercase continuation fragments after skipped boilerplate are not titles
    frag = [Block("heading", (72, 40, 200, 50), "Abstract", 9.0), Block("text", (72, 60, 300, 70), "scale. This report contains", 9.0)]
    assert best_title("", [frag], "19660020679") == "19660020679"


def test_drop_shadow_duplicate_text_is_deduplicated():
    def draw(c):
        c.setFont("Helvetica-Bold", 48)
        c.drawString(72, 720, "Informing research")
        c.drawString(74.4, 719.5, "Informing research")
        c.drawString(72, 650, "priorities for")
        c.drawString(74.4, 649.5, "priorities for")
    text = read(draw)
    assert text.count("Informing research") == 1
    assert text.count("priorities for") == 1


def test_a_paragraph_that_begins_in_bold_stays_one_paragraph():
    from pdfrag.document import rank_headings
    from pdfrag.layout import Block
    body = lambda text, box, bold=False, size=10: Block("text", box, text, size, bold)
    long = body("Plain text of the book that sets the size of its body, line after line. " * 5, (72, 300, 500, 380))
    def read(lead, rest, gap=2, size=10):
        page = [body(lead, (72, 100, 500, 112), True, size), body(rest, (72, 112 + gap, 500, 160)), long]
        rank_headings([page])
        return [(b.kind, b.text) for b in page[:-1]]
    assert read("The maximum is 600 mg per 24 hours, reduced from 900 mg. This", "ceiling applies to every patient.") == [
        ("text", "The maximum is 600 mg per 24 hours, reduced from 900 mg. This ceiling applies to every patient.")]
    assert read("Student loan repayment assistance. Stu-", "dent loan repayments are free.")[0][1] == "Student loan repayment assistance. Student loan repayments are free."
    assert read("3.1 Daily ceiling", "the ceiling applies to all.")[0] == ("heading", "3.1 Daily ceiling")
    assert read("The maximum is 600 mg. This", "ceiling applies to all.", gap=30)[0][0] == "heading"
    assert read("The maximum is 600 mg. This", "ceiling applies to all.", size=14)[0][0] == "heading"
    assert read("Limits. Deep water", "Waves in deep water.")[0][0] == "heading"


def test_a_long_paragraph_is_cut_between_sentences_and_not_inside_numbers():
    from pdfrag.document import LIMIT, cut
    says = " ".join(f"Under clause 4.2.{k} the dose is 2.5 mg per hour, which costs 1,410.50 pounds." for k in range(30))
    pieces = cut(says)
    assert len(pieces) > 2 and " ".join(pieces) == says and all(p.endswith("pounds.") for p in pieces)
    endless = " ".join(f"{k}.25 mg," for k in range(400))
    assert " ".join(cut(endless)) == endless and all(len(p) <= LIMIT for p in cut(endless))
    chinese = "剂量为每小时2.5毫克。" * 200
    assert "".join(cut(chinese)).replace(" ", "") == chinese and len(cut(chinese)) > 1


def test_a_repeated_line_is_kept_where_it_stands_first_unless_the_pages_say_it_too():
    from pdfrag.document import drop_furniture
    tops = [f"Annual Report 2024 | {n}" for n in range(11, 23)]
    assert [(i, b.text) for i, b in drop_furniture(_pages(tops))] == [(0, tops[0])]
    assert drop_furniture(_pages(tops, body="This is the annual report 2024 of the bridge council.")) == []
    assert drop_furniture(_pages([f"Page {n} of 3" for n in (1, 2, 3)])) == []
    assert [(i, b.text) for i, b in drop_furniture(_pages(["", "", *["Case 24-118"] * 6]))] == [(2, "Case 24-118")]


def test_a_large_number_that_does_not_count_the_pages_is_a_title():
    def tops(texts, size):
        pages = _pages(texts)
        for p in pages:
            p.by_dir[0][0].size = size
        return _left(pages)
    assert tops(["2031", "42", "7", "1914"], 24.0) == ["2031", "42", "7", "1914"]
    assert tops(["2031", "42", "7", "1914"], 9.0) == [""] * 4
    assert tops(["11", "12", "13", "14"], 24.0) == [""] * 4 and tops(["", "", "2"], 24.0) == [""] * 3


def ruled(c, xs, ys):
    for y in ys:
        c.line(xs[0], y, xs[-1], y)
    for x in xs:
        c.line(x, ys[0], x, ys[-1])


def banded_table(c, bold=True):
    xs, y = (54, 200, 320, 440, 550), 700
    c.setFont("Helvetica-Bold", 9)
    c.drawString(54, 760, "What you pay for care")
    c.setFillGray(0.2)
    c.rect(54, y, 496, 24, stroke=0, fill=1)
    c.setFillGray(1)
    c.setFont("Helvetica-Bold" if bold else "Helvetica", 9)
    for x, words in zip(xs, (["Service"], ["Choice plan,", "in network"], ["Choice plan,", "out of network"], ["Notes"])):
        for k, w in enumerate(words):
            c.drawString(x + 5, y + 14 - 10 * k, w)
    c.setFillGray(0)
    c.setFont("Helvetica", 9)
    for r, row in enumerate((("Checkups", "$0", "40%", "One a year"), ("Telehealth", "$25", "Not covered", "See note 1"), ("X-ray", "$40", "40%", ""), ("Hospice", "$0", "40%", ""))):
        for k, w in enumerate(row):
            c.drawString(xs[k] + 5, y - 18 * (r + 1) + 5, w)
    ruled(c, xs, [y - 18 * r for r in range(5)])


@pytest.mark.parametrize("bold", [True, False])
def test_a_tinted_band_on_a_drawn_table_names_its_columns(bold):
    text = read(lambda c: banded_table(c, bold))
    assert "| Service | Choice plan, in network | Choice plan, out of network | Notes |\n| Checkups | $0 | 40% | One a year |\n| Telehealth | $25 | Not covered |" in text.replace("| --- | --- | --- | --- |\n", "")
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(595, 842))
    banded_table(c, bold)
    c.save()
    table = next(b for b in document.layout([layout.Page(pdfium.PdfDocument(buf.getvalue())[0])])[0] if b.kind == "table")
    assert table.header and table.rows[0][2] == "Choice plan, out of network" and len(table.rows) == 5


def test_a_tinted_title_does_not_replace_the_header_of_a_table():
    def draw(c):
        c.setFillGray(0.8)
        c.rect(54, 700, 300, 20, stroke=0, fill=1)
        c.setFillGray(0)
        c.setFont("Helvetica-Bold", 9)
        c.drawString(60, 706, "Fee schedule")
        c.drawString(240, 706, "Standard plan")
        for r, row in enumerate((("Service", "Price"), ("Checkup", "$20"), ("X-ray", "$40"), ("Cast", "$90"))):
            c.setFont("Helvetica" if r else "Helvetica-Bold", 9)
            for k, w in enumerate(row):
                c.drawString(60 + 180 * k, 687 - 18 * r, w)
        ruled(c, (54, 234, 354), [700 - 18 * r for r in range(5)])
    text = read(draw)
    assert "| Service | Price |" in text and "| Fee schedule |" not in text


def raised(*rows, size=11, share=0.65, rise=0.33):
    def draw(c):
        for n, row in enumerate(rows):
            t = c.beginText(60, 720 - 40 * n)
            for k, x in enumerate(row):
                t.setFont("Helvetica", size * share if k % 2 else size)
                t.setRise(size * rise if k % 2 else 0)
                t.textOut(x)
            c.drawText(t)
    return read(draw)


@pytest.mark.parametrize("share,rise", [(0.65, 0.33), (0.7, 0.36), (0.58, 0.5), (0.83, 0.33)])
def test_a_raised_mark_is_not_a_digit_of_the_number_before_it(share, rise):
    text = raised(["The works made 1,250", "3", " tonnes at 14", "2", " sites."], ["North 410", "1"], ["It held 3.2 × 10", "6", " cells and 5 × 10", "-3", " g."],
                  ["Both 86", "1,2", " and 7", "12", "."], share=share, rise=rise)
    assert "1,250 ³ tonnes at 14 ² sites." in text and "North 410 ¹" in text
    assert "3.2 × 10^6 cells and 5 × 10^-3 g." in text
    assert "Both 86 ¹,² and 7 ¹²." in text


def test_a_raised_mark_before_a_number_stays_apart_and_units_and_ordinals_stay_whole():
    text = raised(["", "1", "2024 figures"], ["An area of 12 m", "2", " on the 21", "st", " of May"], ["The code is 4101 and 12.5"], ["They held 4 × 10", "6", "cells for 6", "1", "/2 years"], ["Pay within 10", "2", " days"], ["Others found the same.", "12", " Next"])
    assert "¹ 2024 figures" in text
    assert "12 m2 on the 21st of May" in text and "4101 and 12.5" in text and "4 × 10^6 cells for 6 ¹/2 years" in text and "within 10² days" in text and "the same.12 Next" in text


def form_page(name, allergy, bus, first):
    head = lambda t: layout.Block("heading", (0, 0, 9, 9), t, 12, level=2)
    text = lambda t: layout.Block("text", (0, 0, 9, 9), t, 10)
    if first:
        return [text("Alder Creek School. One form for each child."), head("1. The child"),
                layout.Block("table", (0, 0, 9, 9), size=10, rows=[["Full name", "Date of birth"], [name, "March 3, 2013"], ["Home address", "Languages"], ["418 Larkspur Bend", "English"]]),
                head("2. How the child goes home"), text(bus)]
    return [head("5. Health"), text("Allergies, and what happens"), text(allergy), text("Medicine at school"), text("Anything else"), head("6. Permissions"),
            layout.Block("table", (0, 0, 9, 9), size=10, rows=[["Photos on the website", "Yes"], ["The nurse may give acetaminophen", "No"]])]


def sections(pages):
    return [[(section, text) for _, section, text, _ in made] for made in document.passages(pages)]


def test_two_copies_of_a_form_say_whose_they_are():
    pages = [form_page("Petra Holloway", "", "Bus route 5", True), form_page("", "Tree nuts: hives.", "", False),
             form_page("Jonas Holloway", "", "After-school care", True), form_page("", "Penicillin: rash. No food allergies.", "", False)]
    pages[0].insert(0, layout.Block("text", (0, 0, 9, 9), "Student Information Form", 10))
    found = sections(pages)
    for number, name, words in ((0, "Petra", "Bus route 5"), (1, "Petra", "Tree nuts"), (2, "Jonas", "After-school"), (3, "Jonas", "Penicillin")):
        section = next(s for s, t in found[number] if words in t)
        assert f"(Full name: {name} Holloway)" in section, section


def test_a_page_of_a_third_copy_does_not_get_the_name_of_the_second():
    signed = lambda n, a: form_page("", a, "", False) + [layout.Block("text", (0, 0, 9, 9), f"Signed for the child {n}", 10)]
    pages = [form_page("Alice Reed", "", "Bus route 5", True), signed("Alice Reed", "Tree nuts"), form_page("Bob Stone", "", "Walks", True), signed("Carol Marsh", "Penicillin")]
    found = sections(pages)
    assert all("Alice Reed" in s for s, _ in found[1]) and not any("Bob" in s for s, _ in found[3])
    for rows in ([["Given name", "Surname"], ["Carol", "Marsh"]], [["Name", "Carol"]], [["Child", "Carol", "Marsh"]]):
        pages[3] = form_page("", "Penicillin", "", False) + [layout.Block("table", (0, 0, 9, 9), size=10, rows=rows)]
        assert not any("Bob" in s for s, _ in sections(pages)[3]), rows
    pages[3] = form_page("", "Penicillin", "", False) + [layout.Block("table", (0, 0, 9, 9), size=10, rows=[["Given name", "Surname"], ["Bob", "Stone"]])]
    assert all("Bob Stone" in s for s, _ in sections(pages)[3])
    pages[3] = signed("Bob Stone", "Penicillin")
    assert all("Bob Stone" in s for s, _ in sections(pages)[3])


def test_a_line_that_names_the_copy_is_used_and_page_numbers_and_other_subjects_are_not():
    line = lambda t: layout.Block("text", (0, 0, 9, 9), t, 10)
    named = [[line(f"Page 2. Health and permissions for: {n}")] + form_page("", a, "", False) for n, a in (("Petra Holloway", "Tree nuts"), ("Jonas Holloway", "Penicillin"))]
    assert any("for: Jonas Holloway)" in s and "Penicillin" in t for s, t in sections(named)[1])
    counted = [[line(f"Page {n} of 20")] + form_page("", a, "", False) for n, a in ((2, "Tree nuts"), (4, "Penicillin"))]
    assert not any("(" in s for made in sections(counted) for s, _ in made)
    goblin, orc = ([layout.Block("heading", (0, 0, 9, 9), n, 14, level=1), line("Small and quick" if n == "Goblin" else "Large and slow")] + form_page("", n, "", False) for n in ("Goblin", "Orc"))
    assert not any("(" in s for made in sections([goblin, orc]) for s, _ in made)
