from pdfrag.document import readable_title, shown_title


def test_titles_that_cannot_be_read_give_way_to_the_file_name():
    assert shown_title(". Vol. 1 ADMINISTRATION REPORT", "x.pdf") == "Vol. 1 ADMINISTRATION REPORT"
    assert shown_title("$6doC ph.", "/lib/harbour_survey_1921.pdf") == "harbour survey 1921"
    assert shown_title("$6doC ph.", "/lib/19640019270.pdf") == "19640019270"
    assert shown_title("U~~~ ~FORL-", "/lib/19720019568.pdf") == "19720019568"
    assert shown_title("NASA CR^F r", "/lib/19760024164.pdf") == "19760024164"
    assert shown_title("Tide tables", "t.pdf") == "Tide tables"
    assert shown_title("2026 Form 1040", "/lib/f1040.pdf") == "2026 Form 1040"
    assert shown_title("NASA TN D-3081", "/lib/19650026351.pdf") == "NASA TN D-3081"
    assert shown_title("NASA CONNECT\x01 Program", "/lib/x.pdf") == "NASA CONNECT Program"
    assert not readable_title("$6doC ph.") and not readable_title("U~~~ ~FORL-") and readable_title("Ward formulary")
    assert shown_title("19740005019", "/lib/19740005019.pdf") == "19740005019"  # nothing better to show
