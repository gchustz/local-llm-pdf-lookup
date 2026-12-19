from pdfrag import answer, plain


def test_a_date_printed_at_the_head_of_a_page_wins():
    assert answer.printed("THE CORRIWEN FALLS WEEKLY SENTINEL  FRIDAY, OCTOBER 5, 1923  PRICE 2 CENTS") == "1923-10-05"
    assert answer.printed("Issued 14 March 2024 by the board") == "2024-03-14"
    assert answer.printed("Section 4. Visitors") is None


def test_an_also_line_that_repeats_the_answers_own_page_goes():
    text = "The fee is $0 [1].\n\nAlso in your documents:\n- The lease: no fee for the term [1].\n- The notice: $50 after 2026 [2]."
    assert plain.repeated(text) == "The fee is $0 [1].\n\nAlso in your documents:\n- The notice: $50 after 2026 [2]."
    assert plain.repeated("Only this [1].") == "Only this [1]."


def test_only_a_date_that_heads_something_is_the_pages_date():
    """ux-4: an invoice's due date, an exam date in a slide and a date inside an article stood for the source's date."""
    assert answer.printed("Payment Terms: 30 days end of month (Due 31 March 2024)") is None
    assert answer.printed("The final exam takes place on 9 December 2025. It runs for 2 hours.") is None
    assert answer.printed("A tide of jubilation swept every porch as the newly rebuilt mill reopened on Monday, October 1, 1923, and the town ...") is None
    assert answer.printed("## Invoice F-2291 — 15 February 2024") == "2024-02-15"
    assert answer.printed("[picture: M | W | Corriwen Falls, 6 May 1921 | My own dear Margriet,]") == "1921-05-06"
    paper = "# SENTINEL - FRIDAY, MARCH 17, 1922\nmill news\n# SENTINEL - FRIDAY, OCTOBER 5, 1923\nthe mill reopened"
    assert answer.printed(paper, last=True) == "1923-10-05" and answer.printed(paper[:paper.index("the mill")-40], last=True) == "1922-03-17"
    assert answer.printed("Company: Acme Ltd Prepared by: J. Smith Date: 10 January 2025 File Reference: 2024 Bundle") == "2025-01-10"
    assert answer.printed("Company: Acme Ltd Order date: 10 January 2025 Due date: 31 January 2025") is None


def test_source_link_keeps_single_doc_date_and_uses_part_date_for_bundles(tmp_path):
    from pdfrag.store import Store

    s = Store(tmp_path / "library.db")
    # Non-bundle: a tax guide with interior deadline table must keep its own document date
    guide = s.add_doc("g1", tmp_path / "guide.pdf", "Income Return Instructions 2026", dated="2026-10-01")
    s.add_page(guide, 1, "text", "Issued 1 October 2026\n| File online | 31 January 2027 |", "", (600, 800), 1.0, False)
    s.add_page(guide, 2, "text", "Box 22 covers street trading permits.", "", (600, 800), 1.0, False)
    s.finish_doc(guide, 2, "done", "")

    # Bundle: 4 monthly statements where Statement date sits right below the sort-code line
    bank = s.add_doc("b1", tmp_path / "bank.pdf", "Monthly Statements", dated="2025-01-03")
    for idx, d in enumerate(("31 January 2024", "29 February 2024", "31 March 2024", "30 April 2024"), 1):
        s.add_page(bank, idx, "text", f"Sort code: 48-16-32\nStatement date: {d}\nClosing balance £100", "", (600, 800), 1.0, False)
    s.finish_doc(bank, 4, "done", "")

    srcs = answer.Sources(s)
    n_guide = srcs.number(guide, 2)
    assert srcs.link(n_guide, 0)["dated"] == "2026-10-01"
    n_apr = srcs.number(bank, 4)
    assert srcs.link(n_apr, 0)["dated"] == "2024-04-30"
    s.close()


def test_a_page_without_a_date_does_not_take_the_first_issues(tmp_path):
    """ux-6 historian: the wages of October 1923 stood under 17 March 1922, the date of the first of four issues."""
    from pdfrag.store import Store
    s = Store(tmp_path / "library.db")
    paper = s.add_doc("p1", tmp_path / "paper.pdf", "The Weekly Sentinel \u2013 four issues, 1922-1925", dated="1922-03-17")
    for page, text in enumerate(("THE WEEKLY SENTINEL\nFriday, March 17, 1922\nCouncil meets.", "Wage rates at the mill, 1923\nWeavers, 42 cents", "THE WEEKLY SENTINEL\nFriday, September 18, 1925\nGrange Hall."), 1):
        s.add_page(paper, page, "text", text, "", (600, 800), 1.0, False)
    s.finish_doc(paper, 3, "done", "")
    papers = s.add_doc("p2", tmp_path / "exams.pdf", "Examination Papers 2023\u20132024", dated="2025-04-30")
    s.add_page(papers, 1, "text", "Question 1", "", (600, 800), 1.0, False)
    s.finish_doc(papers, 1, "done", "")
    srcs = answer.Sources(s)
    assert [srcs.link(srcs.number(paper, p), 45)["dated"] for p in (1, 2, 3)] == ["1922-03-17", "1922-1925", "1925-09-18"]
    assert srcs.link(srcs.number(papers, 1), 0)["dated"] == "2025-04-30"
    s.close()
