import json

from pdfrag.editions import outdated
from pdfrag.store import Store


def library(tmp_path, *docs):
    s = Store(tmp_path / "library.db")
    for n, (title, dated, replaces) in enumerate(docs):
        doc = s.add_doc(f"sha{n}", tmp_path / f"{n}.pdf", title)
        s.finish_doc(doc, 1, "done", "")
        s.db.execute("UPDATE docs SET dated = ?, card = ? WHERE id = ?", (dated, json.dumps({"kind": "", "replaces": replaces}), doc))
    return s


def test_older_edition(tmp_path):
    s = library(tmp_path, ("Management of Orvane Fever in Adult Inpatients \u2014 Second Edition", "2025-09-22", "Management of Orvane Fever in Adult Inpatients \u2014 First Edition"),
                ("Management of Orvane Fever in Adult Inpatients \u2014 First Edition", "2021-03-08", ""), ("Pathology Reports", "2026-02-17", ""))
    assert outdated(s) == {2: (1, True)}


def test_amendment_changes_only_parts(tmp_path):
    s = library(tmp_path, ("Amendments No. 1 and No. 2 to Residential Lease - Unit 4B, 218 Linnet Street", "2025-08-04", "Residential Lease Agreement dated 12 August 2024"),
                ("Residential Lease Agreement \u2013 Unit 4B, 218 Linnet Street", "2024-08-12", ""), ("Commercial Lease \u2013 Unit 3, 41 Corvel Street", "2024-02-15", ""))
    assert outdated(s) == {2: (1, False)}


def test_every_older_edition_points_to_the_newest(tmp_path):
    s = library(tmp_path, ("Ward 7 Pocket Formulary, v3.2", "2025-11-10", "Ward 7 Pocket Formulary, v3.1"), ("Ward 7 Pocket Formulary, v2.0", "2021-01-10", ""),
                ("Ward 7 Pocket Formulary, v3.1", "2024-11-10", "Ward 7 Pocket Formulary, v3.0"))
    assert outdated(s) == {2: (1, True), 3: (1, True)}


def test_edition_that_is_not_in_the_library(tmp_path):
    s = library(tmp_path, ("Small Traders (Registration and Simplified Accounting) Regulation 2026", "2026-03-01", "Small Traders Regulation 2019"),
                ("Trading on the Street: Your Harrowgate Permit Guide", "2025-05-20", ""))
    assert outdated(s) == {}


def test_bulletin_changes_a_guide(tmp_path):
    s = library(tmp_path, ("Korvane T350 Light Truck \u2013 Chassis and Brake Repair Guide", "2021-08-02", ""),
                ("Korvane T350 Service Bulletins - Brake System (Compiled Pack)", "2024-02-20", "Korvane T350 Brake System Guide (2021 Edition), Section 04-02"))
    assert outdated(s) == {1: (2, False)}


def test_a_newer_year_is_not_replaced_by_an_older_one(tmp_path):
    s = library(tmp_path, ("Residents Handbook, 2024 Edition", "2024-01-15", "Residents Handbook, 2025 Edition"), ("Residents Handbook, 2025 Edition", "2025-01-15", ""))
    assert outdated(s) == {}


def test_an_answer_from_a_replaced_edition_says_so(tmp_path):
    from pdfrag.answer import Sources, flagged
    s = library(tmp_path, ("Ward Guide, Second Edition", "2025-09-22", "Ward Guide, First Edition"), ("Ward Guide, First Edition", "2021-03-08", ""), ("Leaflets", "2024-06-03", ""))
    sources = Sources(s)
    for doc in (1, 2, 3):
        sources.number(doc, 1)
    assert flagged("Check the fluids [2]. Ring the ward [3].", sources).endswith('Note: "Ward Guide, First Edition" (8 Mar 2021) [2] was replaced by "Ward Guide, Second Edition" (22 Sep 2025).')
    for fine in ("Check the fluids [1].", "The former edition asked to check the fluids [2].", "The First Edition asked for it [2], the second doesn't [1]."):
        assert flagged(fine, sources) == fine


def test_the_list_of_sources_quotes_the_page():
    from pdfrag.places import quoted
    page = ("Welcome to the guide. It is long.\n\n| Service | How it applies | Rate |\n| --- | --- | --- |\n| Lost card | each card | 12.50 |\n\n"
            + "The card comes by post. " * 12 + "A lost card costs 12.50, unless it was stolen and you tell us within two days. " + "Nothing else is charged. " * 12)
    row, text = page.split("\n\n")[1].split("\n")[2], page.split("\n\n")[2]
    out = quoted("A lost card costs 12.50 [1].", [row, text], page)
    assert out[0] == "Service: Lost card; How it applies: each card; Rate: 12.50"
    assert "unless it was stolen and you tell us within two days." in out[1] and out[1].startswith("… ") and len(out[1]) < 350
