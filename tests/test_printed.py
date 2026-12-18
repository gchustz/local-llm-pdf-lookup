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
