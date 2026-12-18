import json
import re

import pytest

from pdfrag import answer, plain, whole
from pdfrag.store import Store
from test_ingest import Vectors


class Chat:
    """Gives prepared replies and keeps what it was asked. whole: what it says when it is asked which documents have to be read from beginning to end."""
    ctx = 16384

    def __init__(self, says="Behind Gate C [1].", whole="none", points=()):
        self.says, self.whole, self.points, self.read, self.final = says, whole, list(points), [], ""

    def ask(self, messages, schema=None, max_tokens=0):
        if schema is whole.SUM_UP_SCHEMA:
            self.read.append(words(messages))
            if self.points is None:
                raise ValueError("cut off")
            return {"points": self.points}
        if schema is plain.CHECK_SCHEMA:
            return {"missing": getattr(self, "missing", "")}
        return self.whole

    def stream(self, messages):
        self.final = words(messages)
        yield from re.split(r"(?<= )", self.says)


def test_roles_take_turns():
    talk = [{"role": "system", "content": "s"}, {"role": "user", "content": "a"}, {"role": "user", "content": [{"type": "text", "text": "b"}]}]
    out = answer.merged(talk)
    assert [m["role"] for m in out] == ["system", "user"] and [c["text"] for c in out[1]["content"]] == ["a", "b"]


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "library.db")
    doc = s.add_doc("x", tmp_path / "handbook.pdf", "Handbook")
    vec = Vectors().texts([0])[0]
    pages = ["The bins live in the shared store. Figure 4 below shows where the store is.", "Figure 4: Courtyard map", "Quiet hours start at 22:00 every evening."]
    for n, text in enumerate(pages, 1):
        s.add_page(doc, n, "text", text, "", (600, 800), 1.0, False)
        s.add_passages(doc, [(n, "text", "Rules", text, [0, 0, 10, 10], vec)])
    s.add_passages(doc, [(2, "picture", "Rules", "", [10, 20, 300, 400], vec), (2, "figure", "Rules", "Figure 4: Courtyard map. The bin store is behind Gate C.", [10, 20, 300, 400], vec)])
    s.finish_doc(doc, 3, "done", "")
    return s


def run(store, chat, question="Where do the bins go?", history=()):
    return list(plain.answer(store, Vectors(), chat, question, history, trace=True))


def words(messages):
    return json.dumps(messages, ensure_ascii=False)


def test_sentences_keep_their_citations_and_abbreviations():
    text = "Use 12.5 mm bolts, e.g. No. 4 [2]. Dr. Vale signed it [3][4]. \u201cNever mix them.\u201d [1] Then stop.\n\n- First item [2]\n- Second item. It has two parts [5]."
    parts = answer.sentences(text)
    assert [s for s, _ in parts] == ["Use 12.5 mm bolts, e.g. No. 4 [2].", "Dr. Vale signed it [3][4].", "\u201cNever mix them.\u201d [1]", "Then stop.",
                                     "- First item [2]", "- Second item.", "It has two parts [5]."]
    assert "".join(s + gap for s, gap in parts) == text


def test_the_best_passages_are_answered_from_with_one_call(store):
    chat = Chat()
    events = run(store, chat)
    assert not chat.read and "The bins live in the shared store" in chat.final and "Today is " in chat.final
    done = events[-1]["done"]
    assert done["text"].startswith("Behind Gate C [") and [c["page"] for c in done["citations"].values()] == [2]  # the page that says so


def test_the_answer_appears_while_it_is_written(store):
    chat = Chat("Answer: The store is behind Gate C [1].")
    events = run(store, chat)
    assert "".join(e["text"] for e in events if "text" in e) == "The store is behind Gate C [1]." and sum("text" in e for e in events) > 1


def test_a_sentence_with_a_number_from_nowhere_is_left_out(store):
    text = run(store, Chat("The bins live in the shared store [1]. It is 85 metres away [1]. Quiet hours start at 22:00. Both together cost 1,250.00 in total."))[-1]["done"]["text"]
    assert "85" not in text and "22:00" in text and "1,250.00" in text
    assert answer.grounded("The limit is 85 bar.", "nothing") == "The limit is 85 bar."  # never an empty answer
    assert answer.grounded("It is so. Do it within fifteen days, or 15 days.", "fifteen days") == "It is so. Do it within fifteen days, or 15 days."


def test_documents_have_no_numbers_when_the_answer_is_written(store):
    """Their numbers must not look like something that a user types, such as D3 for day 3, and must not get into the answer."""
    assert "#1 \"" in answer.library_list(store, False, numbers=True)
    chat = Chat()
    run(store, chat)
    assert "#1" not in chat.final and not re.search(r"\bD1\b", chat.final)


def test_a_rundown_reads_the_whole_document(store):
    chat = Chat(whole="#1", points=["Quiet hours start at 22:00.", "Quiet hours start at 23:30."])
    events = run(store, chat, "Give me a rundown of the handbook")
    assert not chat.read and all(t in chat.final for t in ("The bins live in the shared store", "Quiet hours start at 22:00 every evening", "behind Gate C"))
    assert any(e.get("reading") for e in events) and "First write short notes" not in chat.final
    chat.ctx = answer.OTHERS + 40  # no room for the text itself: its points are given instead
    run(store, chat, "Give me a rundown of the handbook")
    assert len(chat.read) == 3 and "] Quiet hours start at 22:00." in chat.final and "23:30" not in chat.final  # no number that the part doesn't have
    assert "The bins live in the shared store" not in chat.final.split("What the documents say")[1]
    chat.points = None  # every reply is cut off
    assert run(store, chat, "Give me a rundown of the handbook")[-1]["done"]["text"]


def test_a_rundown_of_a_long_document_fits_a_small_memory(store):
    for n in range(4, 60):
        store.add_page(1, n, "text", "The pump must be checked every week by the person on duty. " * 20, "", (600, 800), 1.0, False)
    for ctx in (8192, 16384):
        chat = Chat(whole="#1", points=[f"The pump must be checked every week by the person on duty, as rule {'abcdef'[k]} says. " * 3 for k in range(6)])
        chat.ctx = ctx
        run(store, chat, "rundown of the handbook")
        assert 2000 < len(chat.final) < 3.3 * (ctx - 1800) and 0 < len(chat.read) <= whole.PARTS
        assert all(len(t) < 1.2 * whole.PART for t in chat.read)


def test_picture_is_shown_with_its_legend(store):
    assert answer.with_legend(store.db, 1, 2, [10, 20, 300, 400]) == [0, 0, 324.0, 496.0]


def test_units_and_a_plain_no_end_a_sentence():
    first = lambda t: [s for s, _ in answer.sentences(t)]
    assert first("No. The fuse is rated 10 A. It sits at 20 \u00b0C. J. Smith says so.") == ["No.", "The fuse is rated 10 A.", "It sits at 20 \u00b0C.", "J. Smith says so."]
    assert first("See Fig. 4 and No. 2. Then stop.") == ["See Fig. 4 and No. 2.", "Then stop."]


def test_the_notes_are_not_shown():
    out = lambda *pieces: "".join(p for p in plain.after_notes(iter(pieces)) if p)
    assert out("- Lease (2024): 30 days", " [3]\n", "Ans", "wer:", " It is ", "30 days [3].") == "It is 30 days [3]."
    assert out("**Notes:**\n* blue [3]\n\n**Answer:** It is blue [3].") == "It is blue [3]."
    assert out("Answer:\n\n* **Blue** [3]\n* Red [4]") == "* **Blue** [3]\n* Red [4]"
    assert out("- blue [3]\n**Answer:", "**", " **Blue** [3]") == "**Blue** [3]"
    assert out("The documents give 12 mg as the most in a day [3].", " Nothing else.") == "The documents give 12 mg as the most in a day [3]. Nothing else."  # no notes
    assert out("The form has a line for the answer: blue [3].") == "The form has a line for the answer: blue [3]."
    assert list(plain.after_notes(iter(["Notes", None, "\nAnswer: Blue", " [3]."]))) == [None, None, "Blue", " [3]."]


class Pages:
    """Numbered pages of which one belongs to a replaced edition."""

    def __init__(self, texts, old=()):
        self.pages, self._texts, self.old = [(n, 1) for n in texts], texts, {d: (9, True) for d in old}

    def texts(self):
        return self._texts


def test_former_editions_stand_apart_unless_the_past_is_asked_about():
    sources = Pages({1: "", 2: ""}, old=[1])
    quotes = [(1, "old rule", "passage"), (2, "new rule", "passage")]
    assert plain.apart(quotes, sources, "how much may I take") == (quotes[1:], quotes[:1])
    assert plain.apart(quotes, sources, "what was the former maximum") == (quotes, [])
    assert plain.apart(quotes[:1], sources, "how much may I take") == (quotes[:1], [])  # nothing else was found


def test_a_verdict_that_no_source_draws_is_sent_back_once():
    sources = Pages({1: "Repairs are finished within 14 days.", 2: "Repairs start within 10 days. The lease prevails."})
    text = "The flat landlord is faster, with 14 days [1]. The shop landlord starts within 10 days [2]."
    assert plain.verdicts(text, sources) == ["faster"]
    assert not plain.verdicts("The lease prevails [2]. The documents do not say who is faster.", sources)  # a source's own verdict may be restated

    class Says:
        def __init__(self, reply):
            self.reply = reply

        def ask(self, talk, schema=None, max_tokens=0):
            return self.reply
    better = "The flat landlord has 14 days [1]. The shop landlord starts within 10 days [2]. The documents don't decide who is quicker."
    assert plain.side_by_side(Says(better), "who repairs faster", text, sources) == better
    for bad in ("", "It is the first one.", text, "The flat landlord needs 14 days [7]."):  # no source left, no better, or a source that wasn't there
        assert plain.side_by_side(Says(bad), "who repairs faster", text, sources) == text


class _Numbered:
    def __init__(self):
        self.pages, self.boxes = [], {}

    def number(self, doc, page):
        if (doc, page) not in self.pages:
            self.pages.append((doc, page))
        return self.pages.index((doc, page)) + 1


def test_a_second_document_on_the_subject_gets_room_in_the_evidence(monkeypatch):
    sources, seen = _Numbered(), set()
    hit = lambda doc, page, text: ({"doc": doc, "page": page}, {"text": text, "kind": "text", "box": [0, 0, 1, 1], "score": 1.0})
    quotes = [(sources.number(1, p), f"lease clause {p}", "passage") for p in range(1, plain.PASSAGES + 1)]
    seen |= {(False, q[1]) for q in quotes}
    others = [hit(2, 1, "the handbook says 14 days"), hit(2, 2, "visitors park in V1"), hit(3, 1, "minutes of May")]
    monkeypatch.setattr(plain, "OTHER", 2)
    out = plain.second(None, None, ["q"], True, sources, quotes, [(1.0, h, p) for h, p in others], seen)
    assert len(out) == plain.PASSAGES and out[0] == quotes[0]  # the best ones stay in front, the weakest of the leading document make room
    assert [t for _, t, _ in out[-2:]] == ["the handbook says 14 days", "visitors park in V1"]
    assert plain.second(None, None, ["q"], True, sources, out, [], seen) == out  # enough of them now


def test_a_code_that_no_passage_names_is_pointed_out():
    assert plain.unnamed("HSR-30 oil level fy24 10kg 3rd", "the HSR-22 compressor") == ["HSR-30"]
    assert plain.unnamed("bl1840 tailstock", "The BL-1840 lathe") == []


def test_the_answer_comes_in_two_parts():
    assert "Also in your documents:" in answer.SYSTEM and "Also in your documents:" in plain.NOTES


def test_differing_values_lead_the_answer_by_default(store):
    chat = Chat("Answer: Behind Gate C [1].")
    run(store, chat)
    assert plain.DIFFER == 1 and "where notes on exactly this question give different values" in chat.final


def test_notes_keep_who_does_what_and_mark_readings_of_pictures(store):
    chat = Chat("Answer: Behind Gate C [1].")
    run(store, chat)
    assert plain.WHO == 1 and "Keep who must do what, and to whom" in chat.final and "(read from the picture)" in chat.final


def test_markers_count_from_one_in_reading_order(store):
    done = run(store, Chat("Answer: Quiet hours start at 22:00 [3]. The bins live in the shared store [1]."))[-1]["done"]
    assert "[1]" in done["text"] and done["text"].index("[1]") < done["text"].index("[2]") and "[3]" not in done["text"], done["text"]
    assert done["citations"]["1"]["page"] == 3 if "1" in done["citations"] else done["citations"][1]["page"] == 3


def test_the_second_part_keeps_its_heading(store):
    chat = Chat("Answer: Behind Gate C [1].\n\nAlso in your documents:\n- The handbook: the bins live in the shared store [2].")
    text = run(store, chat)[-1]["done"]["text"]
    assert text.startswith("Behind Gate C [") and "\n\nAlso in your documents:\n- The handbook: the bins live in the shared store [" in text, text
    again = run(store, Chat("Answer: Behind Gate C [1].\n\nAlso in your documents:\n- The handbook: the store is behind Gate C [1]."))[-1]["done"]["text"]
    assert "Also" not in again  # a line that only repeats the answer's own page says nothing new


def test_a_second_part_without_lines_is_left_out(store):
    chat = Chat("Answer: Behind Gate C [1].\n\nAlso in your documents:\n- It holds 4,417 bins [1].")  # a number from nowhere
    assert run(store, chat)[-1]["done"]["text"].startswith("Behind Gate C [") and "Also" not in run(store, chat)[-1]["done"]["text"]


class _Asked(Chat):
    """Also answers the two checks after the answer: a denial tried again, and the sides of a disagreement."""

    def __init__(self, says, restated=None, sides=None):
        super().__init__(says)
        self.restated, self.sides, self.asked = restated, sides, []

    def ask(self, messages, schema=None, max_tokens=0):
        if schema is plain.RESTATED:
            self.asked.append("restate")
            return self.restated or {"answered": False, "answer": ""}
        if schema is plain.SIDES_SCHEMA:
            self.asked.append("sides")
            return self.sides or {"differ": False, "sides": []}
        if schema is plain.SAME_SCHEMA:  # the line check (plain.SAME, on by default): every other document is about the same thing here
            self.asked.append("same")
            return {"same": True}
        return super().ask(messages, schema, max_tokens)


def test_a_denied_answer_is_tried_again_with_the_closest_passages(store):
    chat = _Asked("Answer: Your documents don't say where the bins go.", {"answered": True, "answer": "The bin store is behind Gate C [1]."})
    text = run(store, chat)[-1]["done"]["text"]
    assert chat.asked[0] == "restate" and text.startswith("The bin store is behind Gate C [")


def test_a_denial_stays_when_the_closest_passages_dont_answer_either(store):
    chat = _Asked("Answer: Your documents don't say where the bins go.")
    assert run(store, chat)[-1]["done"]["text"].startswith("Your documents don't say") and chat.asked[0] == "restate"


def test_a_denial_offers_the_closest_pages_to_open(store):
    chat = _Asked("Answer: Your documents don't say where the bikes go.")
    done = run(store, chat, "Where do the bikes go?")[-1]["done"]
    assert done["text"] == "Your documents don't say where the bikes go." and not done["citations"], done["text"]  # the text stays a plain denial (g19)
    assert done["closest"] and done["closest"][0]["title"] == "Handbook" and "Pictures were searched by their descriptions" in done["searched"]


def test_a_better_document_left_out_of_answers_is_named_to_the_model(store, tmp_path, monkeypatch):
    doc = store.add_doc("y", tmp_path / "replication.pdf", "The replication")
    store.add_page(doc, 1, "text", "The replication found where the bins go.", "", (600, 800), 1.0, False)
    store.add_passages(doc, [(1, "text", "Results", "The replication found where the bins go.", [0, 0, 10, 10], Vectors().texts([0])[0])])
    store.finish_doc(doc, 1, "done", "")
    store.db.execute("UPDATE docs SET read = 0 WHERE id = ?", (doc,))
    real = plain.search
    monkeypatch.setattr(plain, "search", lambda s, e, q, k=12, read_only=True, **kw: [{**h, "score": h["score"] + (5 if h["doc"] == doc else 0)} for h in real(s, e, q, k=k, read_only=read_only, **kw)])
    prompt = words(next(e["prompt"] for e in run(store, _Asked("Answer: The bins go behind Gate C [1].")) if "prompt" in e))
    assert "left" in prompt and "The replication" in prompt and "out of answers" in prompt
    store.db.execute("UPDATE docs SET read = 1 WHERE id = ?", (doc,))
    prompt = words(next(e["prompt"] for e in run(store, _Asked("Answer: The bins go behind Gate C [1].")) if "prompt" in e))
    assert "out of answers" not in prompt


def test_a_denial_carries_no_marker_and_offers_the_closest_pages(store):
    chat = _Asked("Answer: Your documents do not say where the bikes go. [1]")
    done = run(store, chat, "Where do the bikes go?")[-1]["done"]
    assert done["text"] == "Your documents do not say where the bikes go." and not done["citations"], done["text"]  # ux-3: [1] read as evidence
    assert done["closest"]


def test_only_a_pure_denial_loses_its_markers():
    assert plain.unmarked("Your documents do not say this [2].") == "Your documents do not say this."
    for kept in ("There are no pets allowed in the flat [1].", "The documents do not say when. The deposit is 500 pounds [1].", "Behind Gate C [1]."):
        assert plain.unmarked(kept) == kept


def test_an_answer_is_not_tried_again():
    assert not plain.DENIAL.search("Behind Gate C [1]. The documents do not say more.")
    assert plain.DENIAL.search("Your documents do not mention a birdcage lantern.") and plain.DENIAL.search("None of the documents says this.")


def test_two_documents_that_differ_are_named_both_from_a_template(tmp_path):
    s = Store(tmp_path / "library.db")
    vec = Vectors().texts([0])[0]
    for sha, name, title, dated, text in (("a", "leaflet.pdf", "Patient leaflet", "2025-03-01", "Withhold the dose if the pulse is below 55."),
                                          ("b", "formulary.pdf", "Ward formulary", "2024-11-12", "Withhold the dose if the pulse is below 50.")):
        doc = s.add_doc(sha, tmp_path / name, title, dated=dated)
        s.add_page(doc, 1, "text", text, "", (600, 800), 1.0, False)
        s.add_passages(doc, [(1, "text", "Dose", text, [0, 0, 10, 10], vec)])
        s.finish_doc(doc, 1, "done", "")
    chat = _Asked("Answer: Withhold it below 55 [1].\n\nAlso in your documents:\n- Ward formulary (12 Nov 2024): below 50 [2].",
                  sides={"differ": True, "sides": [{"source": 1, "says": "below 55"}, {"source": 2, "says": "below 50"}]})
    text = list(plain.answer(s, Vectors(), chat, "withhold pulse <55 or <50?", trace=True))[-1]["done"]["text"]
    assert text.startswith('Your documents differ: "Patient leaflet" (1 Mar 2025) says below 55 ['), text
    assert '"Ward formulary" (12 Nov 2024) says below 50 [' in text and text.count("below 50") == 1  # the also-line would only repeat it


def test_a_prompt_too_long_for_the_context_is_made_again_with_less(store):
    class Dense(Chat):
        def __init__(self):
            super().__init__("Answer: Behind Gate C [1].")
            self.tries = 0

        def stream(self, messages):
            self.tries += 1
            if self.tries == 1:
                raise answer.TooLong(16689, 16384)
            yield from super().stream(messages)

    chat = Dense()
    assert run(store, chat)[-1]["done"]["text"].startswith("Behind Gate C [") and chat.tries == 2


def test_only_a_question_that_asks_which_of_two_holds_gets_both_sides():
    assert plain.TWO_WAYS.search("pallacor withhold pulse <55 or <50??") and plain.TWO_WAYS.search("mill fire date - was it the 11th or 14th march 1922?")
    assert not plain.TWO_WAYS.search("how much was the rent") and not plain.TWO_WAYS.search("did mina do the lantern moths poster")


class _Looks(_Asked):
    """Sees pictures: in the retry of a denial it reads in the picture what no description holds."""
    sees = True

    def ask(self, messages, schema=None, max_tokens=0):
        if schema is plain.RESTATED:
            content = messages[0]["content"]
            self.shown = [c for c in content if c.get("type") == "image_url"] if isinstance(content, list) else []
            n = re.search(r"The picture on page \[(\d+)\]", words(messages))
            if n:
                return {"answered": True, "answer": f"Gate C is green [{n[1]}]. Its plate reads 4,417 [{n[1]}]."}
        return super().ask(messages, schema, max_tokens)


def test_a_denial_is_tried_again_with_the_closest_pictures_themselves(store, monkeypatch):
    monkeypatch.setattr(plain, "LOOK", 1)
    cut = []
    chat = _Looks("Answer: Your documents don't say what colour the gate is.")
    out = list(plain.answer(store, Vectors(), chat, "What colour is the gate?", trace=True, crop=lambda *a: cut.append(a) or b"png"))
    text = out[-1]["done"]["text"]
    assert len(chat.shown) == 1 and cut[0][1] == 2 and cut[0][3] == plain.FINE  # the picture on page 2, sharp
    assert text.startswith("Gate C is green [") and "4,417" in text  # the number is read in the picture: it stays


def test_without_a_cropper_or_with_look_off_no_picture_is_shown(store, monkeypatch):
    chat = _Looks("Answer: Your documents don't say what colour the gate is.")
    list(plain.answer(store, Vectors(), chat, "What colour is the gate?", crop=lambda *a: b"png"))  # LOOK is 0
    assert chat.shown == []
    monkeypatch.setattr(plain, "LOOK", 1)
    chat = _Looks("Answer: Your documents don't say what colour the gate is.")
    list(plain.answer(store, Vectors(), chat, "What colour is the gate?"))
    assert chat.shown == []


def test_an_also_line_about_another_thing_is_left_out():
    class Sources:
        pages = [(1, 4), (2, 7), (3, 2), (1, 9)]

        def name(self, n):
            return {1: "Washer manual", 2: "Truck brake bulletin", 3: "Washer quick guide"}[self.pages[n - 1][0]]

    class Judge:
        asked = []

        def ask(self, talk, schema=None, max_tokens=0):
            Judge.asked.append(talk[0]["content"])
            return {"same": "Truck" not in talk[0]["content"]}
    text = ("Remove the four transit bolts before first use [1].\n\nAlso in your documents:\n- Washer manual: keep the bolts for a move [4].\n"
            "- Truck brake bulletin: torque the caliper bolts to 120 Nm [2].\n- Washer quick guide: the bolts are on the back panel [3].")
    out = plain.same_thing(Judge(), "new washer bolts on the back", text, Sources(), [])
    assert "Truck" not in out and "[4]" in out and "[3]" in out and out.startswith("Remove the four")
    assert len(Judge.asked) == 2            # the line from the first part's own document is not asked about
    assert plain.same_thing(Judge(), "q", "Only an answer [1].", Sources(), []) == "Only an answer [1]."
    alone = plain.same_thing(Judge(), "q", "Remove the bolts [1].\n\nAlso in your documents:\n- Truck brake bulletin: 120 Nm [2].", Sources(), [])
    assert alone.strip() == "Remove the bolts [1]."


def test_a_future_year_is_not_a_question_about_the_past_and_an_unnamed_year_is_flagged():
    assert not plain.past("What is the rent in 2099?") and plain.past("What was the rent in 1999?") and plain.past("What did it used to cost?")
    assert plain.unyeared("Is the fee charged in 2027?", "The fee is charged for the rest of the Term (2024 to 2026).") == ["2027"]
    assert plain.unyeared("Is the fee charged in 2025?", "The fee is charged for 2025 and 2026.") == []
    tax = "[3] Income Return Instructions 2026, p. 2\nIf you file online, you must send us your 2026 return by 31 January 2027."
    lease = "[1] Residential Lease, p. 3\nThe parking space is granted at no charge for the remainder of the Term."
    assert plain.unyeared("can my landlord put up the rent for the parking space in 2027", lease + "\n\n" + tax) == ["2027"]
    assert plain.unyeared("is the parking space free in 2027", lease + " Until 31 August 2027.\n\n" + tax) == []


def test_a_clock_time_only_a_picture_gives_is_called_the_apps_reading():
    quotes = [(1, "A clock on the mantel, its hands at about 4:15.", "picture"), (2, "The seance began at 9:30 pm.", "passage")]
    out = plain.pictured("The seance began at 9:30 pm [2]. The clock shows 4:15 [1].", quotes)
    assert "9:30 pm [2]." in out and "4:15 (the app's reading of a picture; clock hands are often misread) [1]." in out
    assert plain.pictured("The picture shows a clock at 4:15 [1].", quotes) == "The picture shows a clock at 4:15 [1]."


def test_a_code_in_the_question_leads_to_the_name_and_amount_of_its_page():
    hits = [{"title": "Invoice F-2291 Fenwright Fixings", "passages": [{"text": "Invoice F-2291. Total due 2,580.00 by 31 Mar. Deposit 120.00."}]}]
    assert plain.hop("Was invoice F-2291 paid?", hits) == "Fenwright Fixings 2,580.00"
    assert plain.hop("Was the invoice paid?", hits) is None
    bundle = [{"title": "Supplier invoices 2024 — Hollin Ridge Joinery Ltd (accounts office bundle)", "passages": [{"text":
               "Supplier Fenwright Fixings Ltd Invoice Number F-2291 Bill to Hollin Ridge Joinery Ltd Woodscrews 120.00 Total 2,580.00"}]}]
    assert plain.hop("when did we pay invoice F-2291", bundle) == "Fenwright Fixings 2,580.00"  # the firm on the page, not the bundle's holder
    head = [{**bundle[0], "doc": 1, "page": 7, "passages": [{"text": "Supplier Fenwright Fixings Ltd Invoice Number F-2291"}]}]
    assert plain.hop("when did we pay invoice F-2291", head) is None
    pages = {7: "Brannock Hardwoods Ltd Net Subtotal 7,920.00 Invoice Total 9,504.00 Supplier Fenwright Fixings Ltd Invoice Number F-2291",
             8: "Net Subtotal: £2,150.00 VAT at 20.0%: £430.00 Invoice Total Due: £2,580.00 Hollin Ridge Joinery Ltd"}
    assert plain.hop("when did we pay invoice F-2291", head, lambda doc, n: pages.get(n, "")) == "Fenwright Fixings 2,580.00"  # read on from the code


def test_a_question_about_what_a_plan_shows_is_recognised():
    assert plain.LABEL.search("What is the mill labelled on the plat?") and plain.LABEL.search("which building is marked on the map")
    assert not plain.LABEL.search("When was the mill built?")


def test_a_denials_closest_pages_go_to_the_detail_asked_about_in_the_settings_document():
    """ux-4 collector: after the lighthouse page, the lamp room and the clock page of the same story, not a lecture page that says clock and
    time nor a second lighthouse page; a page from another document that adds nothing stays in its place (the bookkeeper's bank page)."""
    import types
    pages = [("comic", 15), ("comic", 22), ("notes", 7), ("comic", 19), ("comic", 16)]
    quotes = [(1, "A lighthouse at night.", "picture"), (2, "The lighthouse from the sea.", "picture"),
              (3, "Set the clock and note the time of the tide.", "passage"), (4, "A gold clock shows the time.", "picture"),
              (5, "A round clock on the wall.", "picture")]
    src = types.SimpleNamespace(pages=pages, old={})
    near, _ = plain.closest("Your documents don't say this.", src, quotes, question="time on the clock in the lighthouse")
    assert near == [1, 4, 5]
    pages = [("invoices", 7), ("invoices", 8), ("bank", 4), ("invoices", 10)]
    quotes = [(1, "Invoice F-2291", "passage"), (2, "Order ref", "passage"), (3, "Fenwright invoice 2,580.00", "passage"), (4, "Invoice", "passage")]
    near, _ = plain.closest("Your documents don't say this.", types.SimpleNamespace(pages=pages, old={}), quotes, question="when did we pay invoice F-2291")
    assert near == [1, 2, 3]


def test_a_denial_that_goes_on_to_a_finding_keeps_its_marker():
    """ux-4 bookkeeper: "... do not state the date F-2291 was paid, but a payment of 2,580.00 ... was made on 14 March [1]" lost its marker."""
    text = "The documents do not state the date invoice F-2291 was paid, but a payment of 2,580.00 to Fenwright Fixings was made on 14 March 2024 [1]."
    assert plain.unmarked(text) == text
    assert plain.unmarked("Your documents do not say what a limiting reagent is. [1]") == "Your documents do not say what a limiting reagent is."


def test_two_documents_of_the_same_kind_are_named_in_the_direct_answer(tmp_path):
    """ux-4 tenant: the residential and the commercial lease were joined in one paragraph without saying which said what."""
    import types
    s = Store(tmp_path / "library.db")
    home = s.add_doc("a", tmp_path / "home.pdf", "Residential Lease Agreement – Unit 4B")
    shop = s.add_doc("b", tmp_path / "shop.pdf", "Commercial Lease – Unit 3, Corvel Street")
    src = types.SimpleNamespace(pages=[(home, 5), (shop, 9)], store=s)
    text = "The Landlord may enter on the notice required by law [1]. For repairs the Landlord may enter on written notice [2].\n\nAlso in your documents:\n- x [2]"
    got = plain.told_apart(text, src)
    assert '("Residential Lease Agreement – Unit 4B") [1].' in got and '("Commercial Lease – Unit 3, Corvel Street") [2].' in got and got.endswith("- x [2]")
    hand = s.add_doc("c", tmp_path / "hand.pdf", "Handbook")
    src.pages = [(home, 5), (hand, 1)]
    assert plain.told_apart(text, src) == text  # different kinds tell themselves apart


def test_a_where_question_gets_the_document_and_page_in_front():
    """g23/g24: find-source answers that named the page scored 8.40, the rest 7.32; the writer mostly ignored the rule asking for it."""
    import types
    src = types.SimpleNamespace(pages=[(1, 14), (2, 3)], name=lambda n: ['"Slides" (2 Mar 2024), page 14', '"Book", page 3 - OLD EDITION, replaced by X'][n - 1])
    text = "The mnemonic is SPRING [1].\n\nAlso in your documents:\n- x [2]"
    assert plain.located(text, src, "where's the mnemonic spring") == 'In "Slides" (2 Mar 2024), page 14: ' + text
    assert plain.located(text, src, "ginger snaps or pegs which one") == text  # not a where question
    assert plain.located(text, src, "where do the bins go") == text  # a place in the world, not in the documents
    assert plain.located("It is on page 14 of the slides [1].", src, "which doc has the mnemonic") == "It is on page 14 of the slides [1]."
    assert plain.located("Your documents don't say this.", src, "which doc has it") == "Your documents don't say this."
    assert plain.located("See [2].", src, "which doc has it") == 'In "Book", page 3: See [2].'
    both = types.SimpleNamespace(pages=[(1, 14), (1, 3), (2, 5)], name=lambda n: f'"Slides" (2 Mar 2024), page {[14, 3, 5][n - 1]} (parts dated 2 Mar 2024, 1 Apr 2024)')
    assert plain.located("See [1][2], not [3].", both, "which doc has it") == 'In "Slides" (2 Mar 2024), pages 3 and 14: See [1][2], not [3].'
    assert plain.located("The Slides give SPRING [1].", src, "which doc has it") == "The Slides give SPRING [1]."  # named already


def test_a_short_answer_gets_what_its_passage_adds_word_for_word():
    """g23+g24: 21 of 94 common answers at 7 to 8 left out a condition or second value that the cited passage gives."""
    shown = {1: ' "Lease", page 4\nPets are allowed with written consent, and only one cat or one dog under 10 kg may be kept.'}
    chat = Chat()
    chat.missing = "only one cat or one dog under 10 kg may be kept"
    got = plain.checked(chat, "can i keep a dog", "Pets are allowed with written consent [1].\n\nAlso in your documents:\n- x [2]", shown)
    assert got == "Pets are allowed with written consent [1]. Only one cat or one dog under 10 kg may be kept [1].\n\nAlso in your documents:\n- x [2]"
    chat.missing = "only one cat, if the landlord agrees"  # not in the passage: nothing is added
    assert plain.checked(chat, "can i keep a dog", "Pets are allowed with written consent [1].", shown) == "Pets are allowed with written consent [1]."
    chat.missing = "with written consent"  # already said
    assert plain.checked(chat, "can i keep a dog", "Pets are allowed with written consent [1].", shown) == "Pets are allowed with written consent [1]."
    assert plain.checked(chat, "can i keep a dog", "Your documents don't say this.", shown) == "Your documents don't say this."


def test_an_answer_is_written_at_temperature_0_and_warmer_only_when_asked_again(store):
    class Warm(Chat):
        def stream(self, messages, warm=0):
            warms.append(warm)
            yield from super().stream(messages)

    warms = []
    for again in (False, True):
        list(plain.answer(store, Vectors(), Warm("Answer: Behind Gate C [1]."), "Where is the bin store?", again=again))
    assert warms == [0, plain.AGAIN] and plain.AGAIN > 0


def test_a_denied_value_is_corrected_from_the_list_under_it():
    also = "\n\nAlso in your documents:\n"
    spot = "- Lease amendments (4 Aug 2025): The assigned space is P-17 [1][2].\n"
    out = plain.corrected("Your documents do not say that parking spot P-7 is yours." + also + spot + "- Handbook (2025): No spaces are allocated [3].")
    assert out == "Your documents give P-17, not P-7: The assigned space is P-17 [1][2].\n\nAlso in your documents:\n- Handbook (2025): No spaces are allocated [3]."
    growth = "Your documents do not say that revenue growth from 2023 to 2024 was 23%."
    assert plain.corrected(growth + also + "- Accounts (2025): Total revenue increased by 11.6% from 2023 to 2024 [1].") == (
        "Your documents give 11.6%, not 23%: Total revenue increased by 11.6% from 2023 to 2024 [1].")
    for same in (growth + also + "- Accounts (2025): The tax rate was 19% [1].",  # another share, of something else
                 growth + also + "- Accounts (2025): Revenue rose by 11.6% from 2023 to 2024, costs by 4% [1].",  # which one?
                 "Your documents do not say that anyone used a 15N tracer." + also + "- Paper (2014): The authors did not follow 15N [1].",
                 "Your documents do not say how long it is." + also + spot, "The space is P-17 [1]." + also + spot, growth):
        assert plain.corrected(same) == same


def test_a_passage_of_a_bundle_is_named_with_the_date_of_its_part(tmp_path):
    from pdfrag import evidence
    s, vec = Store(tmp_path / "library.db"), Vectors().texts([0])[0]
    bank = s.add_doc("b", tmp_path / "bank.pdf", "Statements 2024")
    months = [("31 January", "FEE 1.00"), ("29 February", "FEE 2.00"), ("31 March", "FEE 3.00"), ("30 April", "FEE 4.00")]
    texts = [f"Sort code 11-22-33\n\nStatement date: {d} 2024\n\nThe month in short.\n\nCharging period 1 May to 31 May 2023\n\n{fee} was taken." for d, fee in months]
    texts[1] = "A last word on January.\n\n| 30 Jan | x |\n\n" + texts[1]
    for n, text in enumerate(texts, 1):
        s.add_page(bank, n, "text", text, "", (600, 800), 1.0, False)
        s.add_passages(bank, [(n, "text", "", text, [0, 0, 10, 10], vec)])
    s.finish_doc(bank, 4, "done", "2025-01-03")
    report = s.add_doc("r", tmp_path / "report.pdf", "Report")
    s.add_page(report, 1, "text", "Report\n\n31 March 2024\n\nAll is well.", "", (600, 800), 1.0, False)
    s.finish_doc(report, 1, "done", "2024-06-01")
    sources = answer.Sources(s)
    n, m, k = sources.number(bank, 2), sources.number(bank, 3), sources.number(report, 1)
    evidence.pack(sources, [(n, "FEE 2.00 was taken.", "quote"), (m, "Sort code 11-22-33", "quote"), (k, "All is well.", "quote")], "fee")
    assert sources.name(m) == '"Statements 2024" (31 Mar 2024), page 3'  # the head over "Statement date", not the charging period
    assert sources.name(n) == '"Statements 2024" (29 Feb 2024), page 2'
    assert "31 Mar 2024" not in sources.name(k)  # one date of its own is not a bundle
    sources.part(n, texts[1], [0])
    assert "(parts dated 29 Feb 2024, 31 Jan 2024)" in sources.name(n)


def test_a_line_names_the_page_that_it_cites(store):
    sources = answer.Sources(store)
    doc = store.db.execute("SELECT id FROM docs").fetchone()[0]
    sources.number(doc, 2), sources.number(doc, 3)
    line = 'Yes [1].\n\nAlso in your documents:\n- "Handbook" (2 Mar 2024), page 10: Quiet hours start at 22:00 [2].'
    assert plain.paged(line, sources) == line.replace("page 10", "page 3")
    for same in (line.replace("page 10", "page 3"), line.replace("Handbook", "Lease"), "See page 10: it is there [2].", line.replace(" [2]", "")):
        assert plain.paged(same, sources) == same


@pytest.fixture
def papers(tmp_path):
    s, vec = Store(tmp_path / "library.db"), Vectors().texts([0])[0]
    for key, title, dated, pages in (("f", "Field study across four sites", "2018-11-05", ["Priming was significant."]),
                                     ("l", "Commercial Lease", "2024-02-15", ["The Landlord may enter."]),
                                     ("a", "Amendments to Residential Lease", "2025-08-04", ["One cat is allowed."]),
                                     ("b", "Bank statements", "2025-01-03", ["14 Mar FENWRIGHT FF 240306 2,580.00", "Paid for invoice F-2291."])):
        doc = s.add_doc(key, tmp_path / f"{key}.pdf", title)
        for n, text in enumerate(pages, 1):
            s.add_page(doc, n, "text", text, "", (600, 800), 1.0, False)
            s.add_passages(doc, [(n, "text", "", text, [0, 0, 10, 10], vec)])
        s.finish_doc(doc, len(pages), "done", "")
        with s.writing() as db:
            db.execute("UPDATE docs SET dated = ? WHERE id = ?", (dated, doc))
    out = answer.Sources(s)
    ids = dict(s.db.execute("SELECT title, id FROM docs").fetchall())
    for title, page in (("Field study across four sites", 1), ("Commercial Lease", 1), ("Amendments to Residential Lease", 1), ("Bank statements", 1), ("Bank statements", 2)):
        out.number(ids[title], page)
    return out


def test_no_other_paper_takes_the_place_of_one_that_was_left_out(papers):
    left, ask = ["No priming in loess: a replication"], "did the replication find priming in the subsoil"
    out = plain.stand_in("The replication found a significant effect [1].", ask, left, papers)
    assert out == ('You left "No priming in loess: a replication" out of answers, and the question seems to be about it: none of the documents in use is it.'
                   ' They say: "Field study across four sites" found a significant effect [1].')
    denied = plain.stand_in("Your documents don't say this.", ask, left, papers)
    assert denied.startswith("You left") and "They say" not in denied
    for text, q, gone in (("It was significant [1].", ask, []), ("It was significant [1].", "was the effect significant", left),
                          ("The replication was left out of answers [1].", ask, left)):
        assert plain.stand_in(text, q, gone, papers) == text


def test_a_payment_matched_by_firm_and_amount_is_called_probable(papers):
    pages = {papers.pages[3], papers.pages[4]}
    out = plain.matched("F-2291 was paid on 14 March 2024 [4].", papers, pages, "when did we pay invoice f-2291")
    assert out.endswith("This is the probable payment: the bank line has the same firm and amount but doesn't name F-2291.")
    for text in ("It was paid on 14 March [5].", "It was probably paid on 14 March [4].", "It is for $10 [1].", "Your documents don't say this."):
        assert plain.matched(text, papers, pages, "when did we pay invoice F-2291") == text


def test_a_line_names_the_document_that_it_cites(papers):
    also = "Yes [1].\n\nAlso in your documents:\n"
    assert plain.paged(also + "- Commercial Lease (15 Feb 2024), page 9: One cat is allowed [3].", papers) == (
        also + '- "Amendments to Residential Lease" (4 Aug 2025): One cat is allowed [3].')
    for line in ("- Commercial Lease (15 Feb 2024): The Landlord may enter [2].", "- Rent: 300 a month [3].", "- Commercial Lease: both say so [2][3]."):
        assert plain.paged(also + line, papers) == also + line


def test_a_citation_keeps_the_date_of_its_part_when_one_quote_is_not_found(tmp_path, monkeypatch):
    s, vec = Store(tmp_path / "library.db"), Vectors().texts([0])[0]
    doc = s.add_doc("n", tmp_path / "paper.pdf", "Sentinel")
    text = "A fund for the mill hands.\n\n# Friday, October 5, 1923\n\nWeavers are paid 42 cents an hour."
    s.add_page(doc, 1, "text", text, "", (600, 800), 1.0, False)
    s.add_passages(doc, [(1, "text", "", text, [0, 0, 10, 10], vec)])
    s.finish_doc(doc, 1, "done", "1922-03-17")
    sources = answer.Sources(s)
    sources.number(doc, 1)
    monkeypatch.setattr(answer.places, "quoted", lambda *a: ["not on the page at all", "Weavers are paid 42 cents an hour."])
    assert answer.done("Weavers are paid 42 cents an hour [1].", sources)["citations"][1]["dated"] == "1923-10-05"
