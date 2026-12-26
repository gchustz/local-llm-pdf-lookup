"""Questions about whole documents: which are meant, what differs between two editions, and what reaches the prompt."""
from pdfrag import whole


class Says:
    def __init__(self, *replies):
        self.replies, self.asked = list(replies), []

    def ask(self, talk, schema=None, max_tokens=0, **_):
        self.asked.append(talk[-1]["content"])
        return self.replies.pop(0)


def test_only_questions_about_a_whole_document_cost_a_call():
    chat = Says()
    assert whole.meant(chat, "#1 Handbook", "where do the bins go", [], {1}) == [] and not chat.asked


def test_plain_wordings_of_a_rundown_reach_the_whole_document_step():
    """The start screen's "What is TITLE about"."""
    for q in ("What is Living at Linnet Street about?", "what's the hollowmere adventure about", "What's in the errata sheet",
              "What is Living at Linnet Street: Residents' Association Handbook, 2025 Edition about?"):
        assert whole.HINT.search(q), q
    for q in ("what is the rule about parking", "where do the bins go", "what is the fee for a lost card"):
        assert not whole.HINT.search(q), q


def test_the_documents_named_by_the_model_are_checked():
    ask = lambda reply: whole.meant(Says(reply), "#1 Handbook", "quick rundown of the handbook", [], {1, 2, 3, 4})
    assert ask("#2 #9 #2") == [2]  # 9 isn't in the library
    assert ask("none") == [] and ask("#1 #2 #3 #4") == [1, 2, 3]


def library(tmp_path, *docs):
    import numpy as np
    from pdfrag.store import DIM, Store
    store = Store(tmp_path / "library.db")
    for k, (title, dated, passages) in enumerate(docs):
        doc = store.add_doc(str(k), tmp_path / f"{k}.pdf", title)
        with store.db as db:
            db.execute("UPDATE docs SET dated = ? WHERE id = ?", (dated, doc))
        for page, (topic, text) in enumerate(passages, 1):
            vec = np.zeros(DIM, np.float32)
            vec[topic] = 1
            store.add_page(doc, page, "text", text, "", (600, 800), 1.0, False)
            store.add_passages(doc, [(page, "text", "", text, [0, 0, 1, 1], vec)])
        store.finish_doc(doc, len(passages), "done", "")
    return store


def test_two_editions_are_compared_part_by_part(tmp_path):
    from pdfrag.answer import Sources
    store = library(tmp_path, ("Rules", "2021-03-08", [(1, "Quiet begins at 22:00 each evening."), (2, "Bins go behind Gate C.")]),
                    ("Rules", "2025-09-22", [(2, "Put the bins behind Gate D."), (1, "The house is quiet from 23:00 on.")]))
    sources = Sources(store)
    assert whole.pair(sources, [2, 1], "what changed in the rules") == (1, 2) and whole.pair(sources, [1], "rundown of the rules") is None
    chat = Says({"changes": [{"about": "Quiet hours", "now": "quiet from 23:00", "before": "from 22:00"}, {"about": "Fines", "now": "a fine of 500", "before": ""},
                             {"about": "Guests", "now": "at most 3", "before": "at most 23:00"}, {"about": "Bins", "now": "behind Gate D", "before": "behind Gate C"}]})
    chat.ctx, chat.sees = 16384, False
    got = whole.compared(chat, sources, 1, 2, "what changed in the rules")
    said = [(now, before) for _, now, _, before in got]
    assert said == [("Quiet hours: quiet from 23:00", "from 22:00"), ("Bins: behind Gate D", "behind Gate C")]  # a fine and a number of guests that no page has are left out
    assert [(sources.pages[n - 1], sources.pages[m - 1]) for n, _, m, _ in got] == [((2, 2), (1, 1)), ((2, 1), (1, 2))]
    assert "22:00" in chat.asked[0] and "23:00" in chat.asked[0]


def test_of_many_changes_only_those_that_matter_are_written_out(tmp_path, monkeypatch):
    from pdfrag.answer import Sources
    store = library(tmp_path, ("Rules", "2021-03-08", [(1, "Old rules.")]), ("Rules", "2025-09-22", [(1, "New rules.")]))
    monkeypatch.setattr(whole, "compared", lambda *_: [(1, f"Rule {k}: now", None, "") for k in range(1, 31)])
    chat = Says("7, 3, 99, 7, 12", "I can't choose.")
    for lines in (["7", "3", "12"], [str(k) for k in range(1, 31)]):  # without a usable choice all of them stay
        text, _ = whole.read(chat, Sources(store), [1, 2], "what changed in the rules", 9000)
        assert [x.split(":")[0].split()[-1] for x in text.split("\n")[1:]] == lines


def test_what_the_new_edition_names_as_changed_is_shown_for_the_choice(tmp_path, monkeypatch):
    from pdfrag.answer import Sources
    store = library(tmp_path, ("Rules", "2021-03-08", [(1, "Old rules.")]), ("Rules", "2025-09-22", [(1, "New rules.")]))
    for k, (section, text) in enumerate((("Rules > 1. What's new for 2025 > Your car", "There is a new rate."), ("Rules > 4. Statement of changes in equity", "Reserves rose."), ("Rules > Changes in this edition", "Form B has gone."))):
        store.add_passages(2, [(1, "text", section, text, [0, 0, 1, 1], None)])
    assert whole.named(store, 2) == "Your car: There is a new rate.\nChanges in this edition: Form B has gone." and whole.named(store, 1) == ""
    monkeypatch.setattr(whole, "compared", lambda *_: [(1, f"Rule {k}: now", None, "") for k in range(1, 31)])
    chat = Says("1, 2, 3")
    whole.read(chat, Sources(store), [1, 2], "what changed in the rules", 9000)
    assert "Form B has gone." in chat.asked[-1]


def test_a_value_that_moved_keeps_its_place_among_the_changes():
    changes = [(1, f"Layout {k}: a new heading", None, "") for k in range(12)]
    changes += [(2, "Trough target: 3–6 mg/L", 9, "4–8 mg/L"), (2, "Trough target again: 3–6 mg/L", 9, "4–8 mg/L"), (3, "Address: PO Box 77", 9, "PO Box 410"),
                (3, "Deadline: 31 January 2027", 9, "31 January 2026"), (4, "The bulletin revises the torque from 115 N·m to 128 N·m", None, None)]
    got = whole.chosen(changes, list(range(10)))
    assert got[:3] == [16, 12, 14] and 13 not in got and 15 not in got and len(got) == whole.MOST
    assert whole.chosen(changes[:12], [3, 1, 2]) == [3, 1, 2]
    assert not whole.value_moved("at least 150 mL", "150 mL of water") and whole.value_moved("Cr 0.42", "Cr 0.39")


def test_a_change_that_a_sentence_or_a_table_row_states_is_found_by_code():
    class Pages:
        def number(self, doc, page):
            return doc * 10 + page
    old = [(1, "| Distance | Rate |\n| First 8,000 km | Cr 0.39 |\n| Each further km | Cr 0.20 |", b"")]
    new = [(2, "| Distance | Rate |\n| First 8,000 km | Cr 0.42 |\n| Each further km | Cr 0.20 |", b""),
           (3, "Revenue increased by 11.6% from £4,760k on a restated basis in 2023 to £5,310k in 2024. The walk from 9 to 5 is long.", b"")]
    got = whole.stated(Pages(), 1, 2, new, old, [])
    assert got[0] == (22, "First 8,000 km: Cr 0.42", 11, "Cr 0.39") and got[1][0] == 23 and got[1][1].startswith("Revenue increased") and len(got) == 2
    assert whole.stated(Pages(), 1, 2, new, old, [(1, "Rate: Cr 0.42, up from Cr 0.39; revenue £4,760k, £5,310k", 1, "")]) == []
