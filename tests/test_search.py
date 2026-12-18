from pdfrag import search
from pdfrag.store import Store


def _library(tmp_path):
    store = Store(tmp_path / "library.db")
    doc = store.add_doc("x" * 64, tmp_path / "a.pdf", "Notes")
    store.add_passages(doc, [(1, "text", "", "Root exudates prime old carbon in the subsoil.", [0, 0, 1, 1], None),
                             (2, "text", "", "The tailstock is aligned with a test bar.", [0, 0, 1, 1], None)])
    store.finish_doc(doc, 2)
    return store


def test_only_words_that_the_library_lacks_are_looked_for_by_their_parts(tmp_path):
    store = _library(tmp_path)
    assert search.unknown(store, ["tailstock", "tailstok", "subsoil"]) == ["tailstok"]


def test_a_typo_and_a_shorter_form_still_find_their_page(tmp_path):
    store = _library(tmp_path)
    assert [h["page"] for h in search.search(store, None, "tailstok aligned")][:1] == [2]
    assert [h["page"] for h in search.search(store, None, "exudate")] == [1]  # the plural is found by its beginning



def _lib(tmp_path, rows):
    store = Store(tmp_path / "library.db")
    for i, (title, texts) in enumerate(rows):
        doc = store.add_doc(str(i) * 64, tmp_path / f"{i}.pdf", title)
        store.add_passages(doc, [(n + 1, "text", "", t, [0, 0, 1, 1], None) for n, t in enumerate(texts)])
        store.finish_doc(doc, len(texts))
    return store


def test_a_passage_with_every_word_of_the_question_comes_first(tmp_path):
    """ux-3 tenant: a rare word ("landlord") ranked a passage with nothing else of the question above the entry clause (fails with COVER = 0)."""
    store = _lib(tmp_path, [("Lease", ["Landlord. Landlord landlord.", "Before entry the landlord must give notice in writing, served at the property,"
                                       " at least one day ahead, except in an emergency or with consent."])]
                 + [(f"Other {i}", [f"Notice of entry {i}: the entry notice form, notice notice."]) for i in range(8)])
    assert [(h["title"], h["page"]) for h in search.search(store, None, "landlord notice entry")][:1] == [("Lease", 2)]


def test_a_number_and_its_unit_are_found_written_apart(tmp_path):
    """ux-3 nurse: "24h" in the question, "24 h" in the table."""
    store = _lib(tmp_path, [("Dosing", ["Halvorine: maximum dose 40 mg in 24 h.", "Halvorine maximum dose: do not drive after a dose of halvorine."])])
    assert [h["page"] for h in search.search(store, None, "halvorine max dose per 24h")][:1] == [1]
