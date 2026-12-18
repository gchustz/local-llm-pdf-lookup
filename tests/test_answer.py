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


def test_a_clock_time_only_a_picture_gives_is_called_the_apps_reading():
    quotes = [(1, "A clock on the mantel, its hands at about 4:15.", "picture"), (2, "The seance began at 9:30 pm.", "passage")]
    out = plain.pictured("The seance began at 9:30 pm [2]. The clock shows 4:15 [1].", quotes)
    assert "9:30 pm [2]." in out and "4:15 (the app's reading of a picture; clock hands are often misread) [1]." in out
    assert plain.pictured("The picture shows a clock at 4:15 [1].", quotes) == "The picture shows a clock at 4:15 [1]."


def test_a_code_in_the_question_leads_to_the_name_and_amount_of_its_page():
    hits = [{"title": "Invoice F-2291 Fenwright Fixings", "passages": [{"text": "Invoice F-2291. Total due 2,580.00 by 31 Mar. Deposit 120.00."}]}]
    assert plain.hop("Was invoice F-2291 paid?", hits) == "Fenwright Fixings 2,580.00"
    assert plain.hop("Was the invoice paid?", hits) is None


def test_a_question_about_what_a_plan_shows_is_recognised():
    assert plain.LABEL.search("What is the mill labelled on the plat?") and plain.LABEL.search("which building is marked on the map")
    assert not plain.LABEL.search("When was the mill built?")
