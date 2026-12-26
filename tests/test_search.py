import numpy as np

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


def test_an_asked_code_puts_down_passages_of_another_code_of_its_shape(tmp_path):
    """ux-10 bookkeeper: for invoice F-2291 the vectors put invoice F-2584 second; a page that names neither code keeps its score."""
    store = _lib(tmp_path, [("Statement", ["Invoice F-2584 paid in full. Invoice payment invoice received invoice.", "Invoice F-2291: 2,580.00 paid on 14 March.",
                                           "Payments are made by bank transfer."])])
    score = {pid: 1.0 for (pid,) in store.db.execute("SELECT id FROM passages")}
    pages = {(1, n): 1.0 for n in (1, 2, 3)}
    got, pg = search.coded(store, search.terms("when did we pay invoice F-2291"), score, pages)
    assert sorted(got.values()) == [search.SPARE, 1.0, 1.0] and pg == {(1, 1): search.SPARE, (1, 2): 1.0, (1, 3): 1.0}
    assert [h["page"] for h in search.search(store, None, "when did we pay invoice F-2291")][:1] == [2]
    assert search.coded(store, ["F-9999"], score, pages) == (score, pages)  # a code the library does not hold changes nothing
    assert search.codes(["F-2291", "24h", "5mg", "2019", "B3", "CR-08", "12h25"]) == ["F-2291", "CR-08"]


def test_a_number_and_its_unit_are_found_written_apart(tmp_path):
    """ux-3 nurse: "24h" in the question, "24 h" in the table."""
    store = _lib(tmp_path, [("Dosing", ["Halvorine: maximum dose 40 mg in 24 h.", "Halvorine maximum dose: do not drive after a dose of halvorine."])])
    assert [h["page"] for h in search.search(store, None, "halvorine max dose per 24h")][:1] == [1]


def test_a_mistyped_word_is_taken_for_the_one_that_fits_the_question(tmp_path):
    """ux-6, tenant: "notise" is nearer to noise, but the question is about the landlord's notice."""
    store = _lib(tmp_path, [("Lease", ["The landlord gives written notice before coming in.", "Notice by the landlord is posted.", "Noise after ten is not allowed.", "Commercial premises"])])
    assert search.meant(store, "how much notise does the landlord give befor comming in") == {"notise": "notice", "befor": "before", "comming": "coming"}
    assert search.meant(store, "commerc premises") == {} == search.meant(store, "the landlord's notice")  # the beginning of a word, and nothing wrong
    assert search.meant(store, "xylophone") == {}


def test_a_question_that_points_back_is_searched_with_the_one_before(tmp_path):
    store = Store(tmp_path / "f.db")
    for k in range(20):
        doc = store.add_doc(f"sha{k}", tmp_path / f"{k}.pdf", f"Paper {k}")
        store.add_page(doc, 1, "text", "x", "", (600, 800))
        store.add_passages(doc, [(1, "text", "", "The part number is on the label." + (" Weavers got 42 cents." if k == 3 else ""), [0, 0, 9, 9], np.zeros(8, "f4"))])
        store.finish_doc(doc, 1)
    before = "caliper bolt torque"
    assert search.follows(store, "part number for the new ones and how many", before) == [f"{before} part number for the new ones and how many", "part number for the new ones and how many"]
    assert len(search.follows(store, "part number on the label", before)) == 2  # nothing of its own to look for
    assert search.follows(store, "what did the weavers get per hour", before) == ["what did the weavers get per hour"]  # another subject
    assert search.follows(store, "part number", "") == ["part number"]
    assert search.follows(store, "zxqv blorptang", before) == ["zxqv blorptang"]  # nothing in the library, and nothing that points back
    few = _library(tmp_path)  # one document: every word stands in all of them
    assert search.follows(few, "how is the tailstock aligned", "root exudates") == ["how is the tailstock aligned"]
    # Boundary checks across the 2% / 10% document-count thresholds with capped distinct-doc scans
    big = Store(tmp_path / "big.db")
    try:
        for k in range(55):
            doc = big.add_doc(f"b{k:063d}", tmp_path / f"b{k}.pdf", f"Book {k}")
            text = "commonword rule " + ("midword " if k < 4 else "") + ("rareword " if k == 0 else "")
            big.add_passages(doc, [(1, "text", "", text, [0, 0, 9, 9], None)])
            big.finish_doc(doc, 1)
        assert search.follows(big, "and what about rareword", "earlier") == ["earlier and what about rareword", "and what about rareword"]
        assert search.follows(big, "is that midword rule", "earlier") == ["earlier is that midword rule", "is that midword rule"]  # BACK + 4/55 > 2%
        assert search.follows(big, "is that rareword rule", "earlier") == ["is that rareword rule"]  # BACK but 1/55 <= 2%
        assert search.follows(big, "does the commonword rule", "earlier") == ["earlier does the commonword rule", "does the commonword rule"]  # 55/55 > 10%
        assert search.follows(big, "does the midword rule", "earlier") == ["does the midword rule"]  # 4/55 <= 10%
    finally:
        big.close()
        store.close()
        few.close()


def test_per_document_pool_cap_prevents_one_long_book_from_crowding_out_others():
    pids = list(range(1, 21))
    doc_of = {pid: (1 if pid <= 15 else 2) for pid in pids}
    capped = search._cap_by_doc(pids, doc_of, limit=10, cap=4)
    assert len(capped) == 10
    assert sum(doc_of[p] == 2 for p in capped) == 4  # doc 2 gets up to cap=4 slots instead of 0 without capping
    only_one = search._cap_by_doc(list(range(1, 12)), {p: 1 for p in range(1, 12)}, limit=10, cap=4)
    assert len(only_one) == 10


def test_rare_term_list_lifts_unique_anchor_without_requiring_every_word(tmp_path):
    store = _lib(tmp_path, [
        ("Target", ["Corvane reported operating profit of 1116k."]),
        *[(f"Orchard {i}", ["Fresh apples and apples and our apples margin apples."]) for i in range(15)],
    ])
    try:
        hits = search.search(store, None, "our operating margin vs corvane apples to apples", k=5)
        assert hits[0]["title"] == "Target"
    finally:
        store.close()


def test_page_rrf_fuses_lexical_and_vector_hits_on_different_passages_of_the_same_page(tmp_path):
    store = Store(tmp_path / "p.db")
    d1 = store.add_doc("1" * 64, tmp_path / "1.pdf", "Target")
    store.add_passages(d1, [
        (1, "text", "", "Operating profit margin table row", [0, 0, 1, 1], np.array([0.0] * 768, "f4")),
        (1, "text", "", "Narrative commentary on annual figures", [0, 0, 1, 1], np.array([1.0] + [0.0] * 767, "f4")),
    ])
    store.finish_doc(d1, 1)
    d2 = store.add_doc("2" * 64, tmp_path / "2.pdf", "Other")
    store.add_passages(d2, [
        (1, "text", "", "Unrelated narrative page", [0, 0, 1, 1], np.array([0.99] + [0.0] * 767, "f4")),
    ])
    store.finish_doc(d2, 1)

    class _Emb:
        def query(self, _):
            v = np.zeros(768, "f4")
            v[0] = 1.0
            return v

    try:
        hits = search.search(store, _Emb(), "operating profit margin", k=5)
        assert hits[0]["doc"] == d1
        assert hits[0]["score"] > 2.0 * (1.0 / search.RRF)
    finally:
        store.close()


def test_a_word_that_few_passages_have_weighs_more_than_a_common_one(tmp_path):
    store = _lib(tmp_path, [("Ward", ["Halvorine: max 12 mg.", "Keep the fridge at max 8 degrees.", "Oven at max heat.", "Invoice F-2291"])])
    search.meant(store, "halvorine max")
    got = search.rarity(store, "Halvorine max f-2291 xylophone")
    assert got["halvorine"] > got["max"] and got["f-2291"] == got["halvorine"] and "xylophone" not in got



class _Toward:
    def query(self, _):
        v = np.zeros(768, "f4")
        v[0] = 1.0
        return v


def _vec(x):
    v = np.zeros(768, "f4")
    v[0], v[1] = x, (1 - x * x) ** 0.5
    return v


def test_the_list_puts_the_page_that_answers_in_other_words_above_pages_that_repeat_the_question(tmp_path):
    """ux-12 tenant: pages that repeat landlord, give and notice came before the clause on access for work."""
    store = Store(tmp_path / "l.db")
    doc = store.add_doc("1" * 64, tmp_path / "lease.pdf", "Lease")
    rows = [(n, "text", "", f"The landlord must give notice of rent changes, notice of sale and notice of new rules ({n}).", [0, 0, 1, 1], _vec(0.1))
            for n in range(1, 4)]
    rows.append((4, "text", "", "Access for work: entry needs 24 hours written warning to the tenant.", [0, 0, 1, 1], _vec(0.95)))
    rows += [(n, "text", "", f"Keys, locks and the caretaker's visits to the flat ({n}).", [0, 0, 1, 1], _vec(0.6)) for n in range(5, 8)]
    store.add_passages(doc, rows)
    store.finish_doc(doc, 7)
    q = ["how much notice does the landlord have to give before coming in"]
    assert search.search(store, _Toward(), q, k=12)[0]["page"] != 4
    assert [h["page"] for h in search.listed(store, _Toward(), q, k=12)][:1] == [4]
    assert sorted(h["page"] for h in search.listed(store, _Toward(), q, k=12)) == list(range(1, 8))
    assert [h["page"] for h in search.listed(store, None, q, k=12)] == [h["page"] for h in search.search(store, None, q, k=12)]


def test_the_list_puts_a_page_with_only_another_form_of_a_word_after_the_word_itself(tmp_path):
    q = "what is a limiting reagent"
    store = _lib(tmp_path, [("Reports", ["H = above upper limit; L = below lower limit. Limit, limit, limit."]),
                            ("Tides", ["The limiting value of the wave speed is reached in deep water, as students of the coast soon see.", "A reagent is kept cold."]),
                            ("Coast", ["Sand moves along the beach."])])
    got = [h["title"] for h in search.listed(store, None, [q], k=5)]
    assert got.index("Tides") < got.index("Reports")
    assert search.other_forms(q, {1: "upper limit", 2: "limiting value", 3: "a reagent"}) == {1}
    assert search.other_forms(q, {1: "upper limit", 3: "a reagent"}) == set()
    assert search.other_forms("where is the drain", {1: "drainage", 2: "a drain"}) == set()
    assert search.other_forms("torque for bolts", {1: "one bolt", 2: "two bolts", 3: "torque"}) == set()


def test_a_table_row_that_holds_the_whole_question_is_known(tmp_path):
    table = "Table 4.1: Ward 7 Dosing Table\n| Drug | Route | Max / 24 h |\n| Halvorine | PO | 12 mg |\n| Dornalene | IV | 30 mg |"
    assert search.in_one_row(["halvorine", "max", "dose"], table.replace("Dosing", "Dose"))
    assert search.in_one_row(["halvorine", "max", "mg", "per", "24h"], table)
    assert not search.in_one_row(["halvorine", "dornalene"], table)
    assert not search.in_one_row(["ward", "max"], table)
    assert not search.in_one_row(["halvorine"], table) and not search.in_one_row(["halvorine", "max"], "Halvorine: max 12 mg")


def test_the_list_puts_the_page_with_the_asked_zone_before_another_zone(tmp_path):
    store = _lib(tmp_path, [("Market rules", ["Zone A: late trade in zone A runs until 23:00; trade late on Fridays too. Zone A late trade.",
                                              "Zone B: stalls close at 20:00."])])
    got = search.listed(store, None, ["how late can i trade in zone b"], k=5)
    assert [h["page"] for h in got][:1] == [2]
    assert search.phrases("how late can i trade in zone b") == {"zone b"} and search.phrases("can i give a tip") == set()
    assert search.phrases("what does Plan A say") == {"plan a"}


def test_a_question_about_a_photo_lists_the_page_of_the_picture(tmp_path):
    """ux-12 cook: the page whose picture the question asks about was not in the list."""
    store = Store(tmp_path / "c.db")
    doc = store.add_doc("1" * 64, tmp_path / "cook.pdf", "Cookbook")
    rows = [(n, "text", "", f"Stir the bowl of soup with a spoon, step {n}.", [0, 0, 1, 1], _vec(0.3)) for n in range(1, 40)]
    rows.append((40, "picture", "", "A blue enamel pot on a wooden table.", [0, 0, 1, 1], _vec(0.9)))
    store.add_passages(doc, rows)
    store.finish_doc(doc, 40)
    q = ["what colour is the bowl in the photo"]
    assert 40 not in [h["page"] for h in search.search(store, None, q, k=12)]
    assert 40 in [h["page"] for h in search.listed(store, _Toward(), q, k=12, photo=True)]


def _ranked(store, query):
    return store.db.execute(
        "SELECT d.title, p.page, p.text, round(bm25(words), 9) FROM words JOIN passages p ON p.id = words.rowid JOIN docs d ON d.id = p.doc"
        " WHERE words MATCH ? ORDER BY bm25(words), d.title, p.page", (query,)).fetchall()


def test_scores_after_a_removal_are_those_of_a_library_that_never_held_it(tmp_path):
    kept = [("Lease", ["The landlord gives notice.", "Rent is due on the first."]), ("Lathe", ["The tailstock is aligned with a test bar and a long notice about oil."])]
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    store, never = _lib(tmp_path / "a", [*kept, ("Gone", ["Landlord notice " * 90, "Rent " * 70])]), _lib(tmp_path / "b", kept)
    store.drop_doc(3)
    store.db.execute("INSERT INTO words(rowid, text) VALUES (99, ?)", ("Landlord notice " * 90,))
    store.db.commit()
    queries = ("landlord OR notice", "rent", "tailstock OR notice")
    assert any(_ranked(store, q) != _ranked(never, q) for q in queries)
    assert store.settle_words()
    for q in queries:
        assert _ranked(store, q) == _ranked(never, q)
    assert [h["title"] for h in search.search(store, None, "tailstok aligned")] == ["Lathe"]
    assert not store.settle_words()


def test_settled_words_hold_a_replaced_page_and_passage(tmp_path):
    store = _lib(tmp_path, [("Lease", ["Old wording about parking.", "Rent is due."])])
    store.add_page(1, 1, "ocr", "Old wording about parking.")
    store.replace_page(1, 1, "New wording about gardens.", "", [(1, "text", "Grounds", "New wording about gardens.", [0, 0, 1, 1], None)])
    store.replace_passage(1, 2, "text", "", "Rent is due monthly.", [0, 0, 1, 1], None)
    assert store.settle_words()
    assert _ranked(store, "parking") == []
    assert [r[1] for r in _ranked(store, "grounds")] == [1]
    assert [r[1] for r in _ranked(store, "monthly")] == [2]
    store.add_passages(1, [(3, "text", "", "A later page on parking.", [0, 0, 1, 1], None)])
    assert [r[1] for r in _ranked(store, "parking")] == [3]
