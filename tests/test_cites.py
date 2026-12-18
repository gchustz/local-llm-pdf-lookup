"""The citation that a sentence carries: it stays when it fits, and moves when it clearly doesn't."""
from pdfrag import cites

GIVEN = """Passages from the library that fit the question best:

[1] "Card Terms, Version 4" (2025-06-01), page 5
(3. Reserves) The standard schedule is as follows.
[picture: Bar chart of the release schedule: 1/3 on day 30, 1/3 on day 60 and 1/3 on day 90 after the reserve is imposed, less offsets for unpaid obligations.]

[2] "Card Terms, Version 4" (2025-06-01), page 2
A reserve can be up to 25% of the processed volume of the last 90 days. Statements are sent within 30 days.

[3] "Fever Guideline - First Edition" (2021-03-08), page 9 - OLD EDITION
Adult inpatients with fever: start within 4 hours.

[4] "Fever Guideline - Second Edition" (2025-09-22), page 5
Consider switching once afebrile, stable and able to take oral medicines reliably.

Today is 15 December 2026. Now answer this question by the rules: when is it paid back"""
SHOWN = cites.shown_in(GIVEN)


def test_shown_in_finds_every_passage_with_its_name():
    assert list(SHOWN) == [1, 2, 3, 4] and "Second Edition" in SHOWN[4] and "Bar chart" in SHOWN[1] and "Bar chart" not in SHOWN[2]


def test_a_fitting_citation_stays():
    for text in ("The schedule releases 1/3 each on day 30, day 60 and day 90, less offsets for unpaid obligations [1].",  # it stands in a picture only
                 "The Fever Guideline for adult inpatients, Second Edition (2025-09-22), says to consider switching once afebrile and stable [4].",
                 "It is paid back in parts [2][1]."):
        assert cites.mend(text, SHOWN) == text


def test_a_citation_that_clearly_does_not_fit_moves():
    assert cites.mend("Each third is released on day 30, day 60 and day 90 after the reserve is imposed [3].", SHOWN).endswith("[1].")
    assert cites.mend("The most is 25% of the processed volume of the last 90 days [9].", SHOWN).endswith("[2].")


def test_a_few_words_move_only_to_the_one_passage_that_has_them_all():
    assert cites.mend("Bar chart [3].", SHOWN) == "Bar chart [1]."
    assert cites.mend("Second Edition [4].", SHOWN) == "Second Edition [4]."
    assert cites.mend("Adult edition [1].", {**SHOWN, 5: SHOWN[3]}) == "Adult edition [1]."  # two have them


def test_a_missing_citation_is_added_only_when_one_passage_says_it():
    assert cites.mend("The most is 25% of the processed volume of the last 90 days.", SHOWN).endswith("[2]")
    assert cites.mend("The documents say nothing about parking in the yard.", SHOWN) == "The documents say nothing about parking in the yard."


def test_a_number_that_was_never_shown_is_dropped():
    assert cites.mend("Ask the office [17].", SHOWN) == "Ask the office."


def test_a_marker_with_a_page_number_is_still_a_marker():
    from pdfrag.cites import plain
    assert plain("Due in 30 days [10, page 3].") == "Due in 30 days [10]."
    assert plain("Both say so [6, p. 1; 7, pages 2-3] and [Passage 4].") == "Both say so [6][7] and [4]."
    assert plain("See [1, 2] and [3][4].") == "See [1][2] and [3][4]."
    assert plain("The form says [blank] and [page 3] and [10 mg, page 2].") == "The form says [blank] and [page 3] and [10 mg, page 2]."
