from pdfrag.document import readable_title, shown_title


def test_titles_that_cannot_be_read_give_way_to_the_file_name():
    assert shown_title(". Vol. 1 ADMINISTRATION REPORT", "x.pdf") == "Vol. 1 ADMINISTRATION REPORT"
    assert shown_title("$6doC ph.", "/lib/harbour_survey_1921.pdf") == "harbour survey 1921"
    assert shown_title("Tide tables", "t.pdf") == "Tide tables"
    assert not readable_title("$6doC ph.") and readable_title("Ward formulary")
    assert shown_title("19740005019", "/lib/19740005019.pdf") == "19740005019"  # nothing better to show
