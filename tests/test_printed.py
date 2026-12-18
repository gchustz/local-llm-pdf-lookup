from pdfrag import answer, plain


def test_a_date_printed_at_the_head_of_a_page_wins():
    assert answer.printed("THE CORRIWEN FALLS WEEKLY SENTINEL  FRIDAY, OCTOBER 5, 1923  PRICE 2 CENTS") == "1923-10-05"
    assert answer.printed("Issued 14 March 2024 by the board") == "2024-03-14"
    assert answer.printed("Section 4. Visitors") is None


def test_an_also_line_that_repeats_the_answers_own_page_goes():
    text = "The fee is $0 [1].\n\nAlso in your documents:\n- The lease: no fee for the term [1].\n- The notice: $50 after 2026 [2]."
    assert plain.repeated(text) == "The fee is $0 [1].\n\nAlso in your documents:\n- The notice: $50 after 2026 [2]."
    assert plain.repeated("Only this [1].") == "Only this [1]."
