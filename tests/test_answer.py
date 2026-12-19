import json
import re

import pytest

from pdfrag import answer, cites, plain, whole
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
        if schema is plain.SAME_DOC_SCHEMA:
            self.asked.append("same_doc")
            return {"keep": True}
        return super().ask(messages, schema, max_tokens)


def test_a_denied_answer_is_tried_again_with_the_closest_passages(store):
    chat = _Asked("Answer: Your documents don't say where the bins go.", {"answered": True, "answer": "The bin store is behind Gate C [1]."})
    text = run(store, chat)[-1]["done"]["text"]
    assert chat.asked[0] == "restate" and text.startswith("The bin store is behind Gate C [")


def test_a_denial_stays_when_the_closest_passages_dont_answer_either(store):
    chat = _Asked("Answer: Your documents don't say where the bins go.")
    assert run(store, chat)[-1]["done"]["text"].startswith("Your documents don't say") and chat.asked[0] == "restate"


def test_a_denial_tried_again_takes_a_grouped_marker(store):
    chat = _Asked("Answer: Your documents don't say where the bins go.", {"answered": True, "answer": "The bin store is behind Gate C [1, 2]."})
    text = run(store, chat)[-1]["done"]["text"]
    assert text.startswith("The bin store is behind Gate C [") and "1, 2" not in text, text


def test_a_denial_stays_when_the_new_answer_leaves_out_the_year_asked_about(store):
    chat = _Asked("Answer: Your documents don't say where the bins go in 2027.", {"answered": True, "answer": "The bin store is behind Gate C [1]."})
    assert run(store, chat, "Where do the bins go in 2027?")[-1]["done"]["text"].startswith("Your documents don't say") and chat.asked[0] == "restate"
    chat = _Asked("Answer: Your documents don't say where the bins go in 2027.", {"answered": True, "answer": "From 2027 the bin store is behind Gate C [1]."})
    assert run(store, chat, "Where do the bins go in 2027?")[-1]["done"]["text"].startswith("From 2027 the bin store is behind Gate C [")
    assert plain.unsaid("Was INV-0042 paid in 2024?", "inv 0042 was paid [1]") == ["2024"] and plain.unsaid("q F-2291", "F2291 [1]") == []


def test_the_steps_after_the_writer_are_noted_only_when_they_change_the_text(store):
    chat = _Asked("Answer: Your documents don't say where the bins go.", {"answered": True, "answer": "The bin store is behind Gate C [1]."})
    out = run(store, chat)
    steps, raw = out[-1]["done"]["steps"], next(e["raw"] for e in out if "raw" in e)
    assert steps[0] == ("restated", "The bin store is behind Gate C [1].")
    assert all(a != b for a, b in zip([raw, *(t for _, t in steps)], (t for _, t in steps)))
    plain_run = list(plain.answer(store, Vectors(), _Asked("Answer: Your documents don't say where the bins go.", chat.restated), "Where do the bins go?"))
    assert "steps" not in plain_run[-1]["done"] and plain_run[-1]["done"]["text"] == out[-1]["done"]["text"]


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
            Judge.asked.append((schema, talk[0]["content"]))
            if schema is plain.SAME_DOC_SCHEMA:
                return {"keep": "padding" not in talk[0]["content"]}
            return {"same": "Truck" not in talk[0]["content"]}
    text = ("Remove the four transit bolts before first use [1].\n\nAlso in your documents:\n- Washer manual: keep the bolts for a move [4].\n"
            "- Washer manual: same-page repeat [1].\n- Washer manual: unrelated padding [4].\n"
            "- Truck brake bulletin: torque the caliper bolts to 120 Nm [2].\n- Washer quick guide: the bolts are on the back panel [3].")
    out = plain.same_thing(Judge(), "new washer bolts on the back", text, Sources(), [])
    assert "Truck" not in out and "padding" not in out and "keep the bolts for a move [4]" in out and "[3]" in out and out.startswith("Remove the four")
    assert "same-page repeat [1]" in out
    assert sum(1 for s, _ in Judge.asked if s is plain.SAME_DOC_SCHEMA) == 2
    assert sum(1 for s, _ in Judge.asked if s is plain.SAME_SCHEMA) == 2
    assert plain.same_thing(Judge(), "q", "Only an answer [1].", Sources(), []) == "Only an answer [1]."
    alone = plain.same_thing(Judge(), "q", "Remove the bolts [1].\n\nAlso in your documents:\n- Truck brake bulletin: 120 Nm [2].", Sources(), [])
    assert alone.strip() == "Remove the bolts [1]."
    alone_same = plain.same_thing(Judge(), "q", "Remove the bolts [1].\n\nAlso in your documents:\n- Washer manual: unrelated padding [4].", Sources(), [])
    assert alone_same.strip() == "Remove the bolts [1]."
    # On a denial, other-document also-lines are still checked as before
    denial = "Your documents don't say this.\n\nAlso in your documents:\n- Truck brake bulletin: 120 Nm [2].\n- Washer quick guide: bolts on back [3]."
    out_denial = plain.same_thing(Judge(), "washer bolts", denial, Sources(), [])
    assert "Truck" not in out_denial and "[3]" in out_denial
    # A denial of a question that names a code keeps every also-line unasked: they are the only finding (ux-10 bookkeeper)
    Judge.asked.clear()
    coded = "Your documents don't say when F-2291 was paid.\n\nAlso in your documents:\n- Truck brake bulletin: a payment of 2,580.00 [2]."
    assert plain.same_thing(Judge(), "When was invoice F-2291 paid?", coded, Sources(), []) == coded and not Judge.asked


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
    word = plain.told_apart("The Landlord may enter on notice [1]. For commercial repairs, the Landlord may enter after thirty days [2].", src)
    assert '("Commercial Lease – Unit 3, Corvel Street") [2].' in word  # ux-7: "commercial repairs" passed for the lease's name
    said = "The residential lease asks for notice [1]. The commercial lease gives thirty days [2]."
    assert plain.told_apart(said, src) == said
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
    rpt = types.SimpleNamespace(pages=[(1, 11)], name=lambda n: '"Oakridge Timber Supplies plc — Annual Report 2025" (15 Sep 2025), page 11')
    ans = "Oakridge Timber Supplies plc depreciates buildings over 40 years [1]."
    assert plain.located(ans, rpt, "which report has oakridge's depreciation policy") == 'In "Oakridge Timber Supplies plc — Annual Report 2025" (15 Sep 2025), page 11: ' + ans
    multi = types.SimpleNamespace(pages=[(1, 3), (2, 1)], name=lambda n: ['"Letters of Anna Lindqvist to her sister Astrid", page 3', '"Weekly Gazette", page 1'][n - 1])
    comp = "The letters of Anna Lindqvist [1] and the newspaper [2] spell it differently."
    assert plain.located(comp, multi, "which doc spells it which way") == comp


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
    assert "3 Jan 2025" not in sources.name(n)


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
                   ' What other documents say, not that one: "Field study across four sites" found a significant effect [1].')
    denied = plain.stand_in("Your documents don't say this.", ask, left, papers)
    assert denied.startswith("You left") and "What other" not in denied
    named = plain.stand_in('The replication in "Field study across four sites" (5 Nov 2018) found a significant effect [1].', ask, left, papers)
    assert named.endswith(' What other documents say, not that one: "Field study across four sites" (5 Nov 2018) found a significant effect [1].')  # ux-9: twice
    for text, q, gone in (("It was significant [1].", ask, []), ("It was significant [1].", "was the effect significant", left),
                          ("The replication was left out of answers [1].", ask, left)):
        assert plain.stand_in(text, q, gone, papers) == text


def test_a_payment_matched_by_firm_and_amount_is_called_probable(papers):
    pages = {papers.pages[3], papers.pages[4]}
    out = plain.matched("F-2291 was paid on 14 March 2024 [4].", papers, pages, "when did we pay invoice f-2291")
    assert out.endswith("This is the probable payment: the bank line has the same firm and amount but doesn't name F-2291 [4][5].")  # the conclusion opens the bank line too (ux-7), and the invoice among the sources (ux-9)
    out = plain.matched("The documents do not state the exact date invoice F-2291 was paid, but they show a payment of 2,580.00 to Fenwright on 14 Mar [4].\n\nAlso in your documents:\n- Due on 31 March [1].",
                        papers, pages, "when did we pay invoice F-2291")  # ux-6: the bookkeeper stopped at the denial
    assert out.startswith("The documents show a payment of 2,580.00 to Fenwright on 14 Mar [4]. This is the probable payment:") and out.endswith("\n\nAlso in your documents:\n- Due on 31 March [1].")
    # When the answer also cites the invoice page containing F-2291 ([5]), the probable-payment sentence cites both bank line and invoice ([4][5])
    both = plain.matched("The documents show a payment of 2,580.00 to Fenwright on 14 Mar [4].\n\nAlso in your documents:\n- Invoice F-2291 total 2,580.00 [5].",
                         papers, pages, "when did we pay invoice F-2291")
    assert "doesn't name F-2291 [4][5]." in both
    # ux-9: "but a payment ... was made" (no "they show") and the invoice among the sources but not cited: the payment leads, the invoice is cited
    ux9 = plain.matched("The documents do not state the exact date invoice F-2291 was paid, but a payment of 2,580.00 was made to Fenwright on 14 Mar [4].",
                        papers, pages, "when did we pay invoice F-2291")
    assert ux9 == ("The documents show that a payment of 2,580.00 was made to Fenwright on 14 Mar [4]. This is the probable payment: the bank line has the same"
                   " firm and amount but doesn't name F-2291 [4][5].")
    for text in ("The documents do not state when F-2291 was paid, but the documents do not show a payment [4].",
                 "The documents do not state when F-2291 was paid, but note that payments are due in 30 days [4]."):
        assert plain.matched(text, papers, pages, "when did we pay invoice F-2291") == text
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


def test_reasoning_effort_profile_keeps_reasoning_out_of_answer_and_sets_effort(monkeypatch, tmp_path):
    started, calls = [], []

    def fake_engine_init(self, server, model, *args, mmproj=None, **kw):
        started.append((model, mmproj, args))
        self.port, self.key = 1234, "k"

    monkeypatch.setattr(answer.Engine, "__init__", fake_engine_init)
    model_path = tmp_path / "gpt-oss-20b-mxfp4" / "gpt-oss-20b-MXFP4.gguf"
    model_path.parent.mkdir()
    chat = answer.Chat("llama-server", model_path, mmproj=None, ctx=16384)
    assert chat.effort == "low" and not chat.sees and chat.mute == {}
    assert "--reasoning-effort" in started[0][2] and "low" in started[0][2]

    def fake_call(self, path, body, timeout=300):
        calls.append(body)
        return {"choices": [{"message": {"reasoning_content": "internal thought", "content": "<|channel|>final<|message|>{\"same\": true}<|return|>"}}]}

    monkeypatch.setattr(chat, "call", fake_call.__get__(chat, answer.Chat))
    out = chat.ask([{"role": "user", "content": "hi"}], schema={"type": "object"}, max_tokens=20)
    assert out == {"same": True}
    assert calls[0]["chat_template_kwargs"] == {"reasoning_effort": "low"}
    assert calls[0]["max_tokens"] > 20

    stream_bodies = []

    def fake_pieces(self, body):
        stream_bodies.append(body)
        yield {"reasoning_content": "step 1"}
        yield {"content": "Final answer [1].<|return|>"}

    monkeypatch.setattr(chat, "_pieces", fake_pieces.__get__(chat, answer.Chat))
    got = list(chat.stream([{"role": "user", "content": "hi"}], max_tokens=400, warm=0))
    assert got == [None, "Final answer [1]."]
    assert stream_bodies[0]["chat_template_kwargs"] == {"reasoning_effort": "low"}
    assert stream_bodies[0]["max_tokens"] > 400


def test_after_notes_handles_markdown_answer_headings_and_reasoning_writer_skips_visible_notes(store):
    for sample in (
        "Notes:\n- Doc A: says 10 [1]\n\n**Answer**\nThe limit is 10 [1].",
        "Notes:\n- Doc A: says 10 [1]\n\n## Answer\nThe limit is 10 [1].",
        "### Notes\n- Doc A: says 10 [1]\n\n### Final Answer\n\nThe limit is 10 [1].",
        "Notes:\n- Doc A: says 10 [1]\n\n**Direct Answer:** The limit is 10 [1].",
    ):
        got = "".join(p for p in plain.after_notes([sample[:12], sample[12:]]) if p)
        assert got == "The limit is 10 [1].", (sample, got)
    prose = "The answer is 10 [1]."
    assert "".join(p for p in plain.after_notes([prose]) if p) == prose

    # A reasoning-effort chat (effort="low") does not ask for visible Notes, keeps the two-part layout, and strips accidental Answer headers
    seen_prompts = []

    class ReasoningChat(_Asked):
        effort = "low"

        def stream(self, messages, max_tokens=1400, warm=0):
            seen_prompts.append(messages[-1]["content"])
            yield None
            yield "The bin store is behind Gate C [1].\n\nAlso in your documents:\n- Handbook: bins out Thursday [1]."

    done = run(store, ReasoningChat(""))[-1]["done"]
    assert "First write short notes" not in seen_prompts[0]
    assert "Also in your documents:" in seen_prompts[0] and "[1]" in seen_prompts[0]
    assert done["text"].startswith("The bin store is behind Gate C [1].")

    class LeakyReasoningChat(_Asked):
        effort = "low"

        def stream(self, messages, max_tokens=1400, warm=0):
            yield None
            yield "**Notes**\n- Handbook: Gate C [1]\n\n**Answer**\nThe bin store is behind Gate C [1].\n\nAlso in your documents: none"

    done2 = run(store, LeakyReasoningChat(""))[-1]["done"]
    assert done2["text"] == "The bin store is behind Gate C [1]."


def test_side_by_side_output_is_normalised_for_unicode_hyphens_and_spaces(tmp_path):
    s = Store(tmp_path / "library.db")
    vec = Vectors().texts([0])[0]
    for sha, name, title, dated, text in (("a", "leaflet.pdf", "Patient leaflet", "2025-03-01", "Withhold the dose if the pulse is 50-55 bpm."),
                                          ("b", "formulary.pdf", "Ward formulary", "2024-11-12", "Withhold the dose if the pulse is 45-50 bpm.")):
        doc = s.add_doc(sha, tmp_path / name, title, dated=dated)
        s.add_page(doc, 1, "text", text, "", (600, 800), 1.0, False)
        s.add_passages(doc, [(1, "text", "Dose", text, [0, 0, 10, 10], vec)])
        s.finish_doc(doc, 1, "done", "")
    chat = _Asked("Answer: Withhold at 50-55 bpm [1].\n\nAlso in your documents:\n- Ward formulary: 45-50 bpm [2].",
                  sides={"differ": True, "sides": [{"source": 1, "says": "50\u201155\u202fbpm"}, {"source": 2, "says": "45\u201150\u202fbpm"}]})
    text = list(plain.answer(s, Vectors(), chat, "withhold pulse 50-55 or 45-50?", trace=True))[-1]["done"]["text"]
    assert "\u2011" not in text and "\u202f" not in text
    assert "50-55 bpm" in text and "45-50 bpm" in text


def test_a_denial_with_a_cited_finding_is_not_called_denied():
    """ux-6: the sources of such answers stood under "Closest pages (they don't answer this)"."""
    assert plain.denied("Your documents don't say this.")
    assert plain.denied("The documents do not state what the mill is labelled on the map [1].")
    assert plain.denied("The documents do not mention a pet deposit.\n\nAlso in your documents:\n- Lease, page 3: pets are allowed [2].")
    assert not plain.denied("The documents do not state the exact date invoice F-2291 was paid. A payment of 2,580.00 to Fenwright Fixings is listed on 14 Mar [1].")
    assert not plain.denied("The documents do not give the rent for 2027, but the parking charge is $0.00 for the rest of the term [1].")
    assert not plain.denied("The torque is 42 N·m [1].")


def test_a_page_named_in_a_sentence_is_the_one_its_marker_opens(tmp_path):
    """ux-7 collector: "on page 12" stood before a marker that opened page 19."""
    import types
    s = Store(tmp_path / "library.db")
    doc = s.add_doc("a", tmp_path / "tale.pdf", "The Lamplighter's Errand")
    s.add_page(doc, 19, "text", "The keeper looked at the clock.")
    s.add_page(doc, 20, "text", "As told on page 12, the lamp was out.")
    src = types.SimpleNamespace(pages=[(doc, 19), (doc, 20)], store=s)
    assert plain.own_page("The clock shows 4:10 on page 12 [1].", src) == "The clock shows 4:10 on page 19 [1]."
    for same in ("The clock shows 4:10 on page 19 [1].", "The lamp was out, as told on page 12 [2].", "It is on page 12 [1][2].", "Nothing is cited on page 12."):
        assert plain.own_page(same, src) == same


def test_a_denial_says_how_many_documents_were_left_out(store, tmp_path):
    """ux-7 student: "your documents don't say this" while one document was left out of answers."""
    class Sure(Chat):
        def ask(self, messages, schema=None, max_tokens=0):
            return {"answered": False, "answer": ""} if schema is plain.RESTATED else super().ask(messages, schema, max_tokens)

    def asked(said, **kw):
        return list(plain.answer(store, Vectors(), Sure(said), "What is a limiting reagent?", **kw))[-1]["done"]
    none = "Answer: Your documents don't say this."
    assert "left_out_docs" not in asked(none)  # everything was searched
    other = store.add_doc("y", tmp_path / "list.pdf", "Reading list")
    store.finish_doc(other, 1, "done", "")
    with store.writing() as db:
        db.execute("UPDATE docs SET read = 0 WHERE id = ?", (other,))
    out = asked(none)  # ux-8 student: the bare sentence says it itself, and the window adds no second line
    assert out["denied"] and "left_out_docs" not in out
    assert out["text"] == "The one document in use doesn't say this. 1 more is left out of answers and was not searched."
    out = asked("Answer: Your documents don't say what a limiting reagent is.")
    assert (out["searched_docs"], out["left_out_docs"]) == (1, 1)
    assert "left_out_docs" not in asked(none, read_only=False) and "left_out_docs" not in asked("Answer: The bins are behind Gate C [1].")


def test_a_question_for_an_amount_is_told_when_the_page_gives_none(tmp_path):
    """ux-7 tenant: "on the notice required by law" did not say that the lease names no number of hours or days."""
    import types
    s = Store(tmp_path / "library.db")
    doc = s.add_doc("a", tmp_path / "lease.pdf", "Lease")
    s.add_page(doc, 5, "text", "The Tenant must give access on the notice required by law.")
    src = types.SimpleNamespace(pages=[(doc, 5)], store=s, name=lambda n: '"Lease", page 5')
    chat = types.SimpleNamespace(found="", asked=0)

    def ask(*a, **kw):
        chat.asked += 1
        return {"amount": chat.found}
    chat.ask = ask
    q, text = "how much notice does the landlord have to give", "Access is given on the notice required by law [1]. In an emergency at once [1]."
    assert plain.no_amount(chat, q, text, src) == '"Lease", page 5, gives no number for this [1]. ' + text
    chat.found = "on the notice required by law"  # words, no amount
    assert plain.no_amount(chat, q, text, src).startswith('"Lease", page 5, gives no number')
    amended = types.SimpleNamespace(pages=src.pages, store=s, name=lambda n: '"Lease", page 5 - still in force, except for the clauses that "Amendments" says it changes')
    assert plain.no_amount(chat, q, text, amended).startswith('"Lease", page 5, gives no number for this [1]. ')  # g40: the long aside opened the answer
    chat.asked, chat.found = 1, "two days"
    assert plain.no_amount(chat, q, text, src) == text and chat.asked == 2
    for question, same in (("who gives notice", text), (q, "It takes 24 hours [1]."), (q, "Two days [1]."), (q, "Your documents don't say this.")):
        assert plain.no_amount(chat, question, same, src) == same
    assert chat.asked == 2  # the model is asked only when the first sentence gives no number


def test_prose_is_not_called_a_map_when_a_label_is_not_found():
    """ux-7 historian: "... but one map shows a Mill Street [1] and another identifies a building as Mill No. 2 [2]", where [2] is prose."""
    text = 'The documents do not provide a label for the mill on the plat map, but one map shows a "Mill Street" [1] and another "Mill No. 2" [2].\n\nAlso in your documents:\n- x [3]'
    got = plain.unread_label(text, {1})
    assert got == ("The documents do not provide a label for the mill on the plat map. It may stand there too small or too faint for the app to read: open the page to check."
                   "\n\nAlso in your documents:\n- x [3]")
    assert plain.unread_label(text, {1, 2}) == text  # both are pictures
    assert plain.unread_label("The plat labels it Bldg. B [1].", set()) == "The plat labels it Bldg. B [1]."


def test_a_label_is_not_taken_from_prose_when_a_denial_is_tried_again():
    draft = "The documents do not state what the mill is labelled as on the plat map, but they note a bench mark on the sill of the mill formerly called Mill No. 2 [4]."
    kept = plain.from_picture('The mill is labeled as "Mill No. 2" on the plat map [4].', draft, {1, 2})
    assert kept == draft and plain.unread_label(kept, {1, 2}).startswith("The documents do not state what the mill is labelled as on the plat map. It may stand there too small")
    assert plain.from_picture("The plat labels it Bldg. B [1].", draft, {1, 2}) == "The plat labels it Bldg. B [1]."


def test_a_clock_in_a_picture_is_named_instead_of_denied():
    from types import SimpleNamespace
    sources = SimpleNamespace(pages=[("a", 8), ("b", 16), ("c", 1)], name=lambda n: f"Book {n}, page {[8, 16, 1][n - 1]}")
    quotes = [(1, "Have you been putting the clock right?", "passage"),
              (2, "A room with a stove.\nClose-up clock reading: 1. The hour hand points to IV. 3. 4:10 (four ten).", "picture"),
              (3, "A shop.\nClose-up clock reading: not certain", "picture")]
    got = plain.clock_time("time on the clock in the lighthouse", "Your documents don't say this.", quotes, sources)
    assert "Book 2, page 16: the clock seems to show 4:10 (read from the picture) [2]" in got
    assert "Book 3, page 1: the app can't read the time on the clock for certain [3]" in got and not plain.denied(got)
    said = "The clock shows 4:10 (read from the picture) [2]."
    assert plain.clock_time("time on the clock in the lighthouse", said, quotes, sources) == said
    assert plain.clock_time("what time does the shop open", "Your documents don't say this.", quotes, sources) == "Your documents don't say this."
    assert plain.clock_time("time on the clock in the lighthouse", "Your documents don't say this.", quotes[:1], sources) == "Your documents don't say this."


def test_a_street_is_not_the_label_of_a_building():
    q = "what's the mill labelled as on the plat map"
    text = 'The plat map shows a label for "Mill Street" printed above three blocks (read from the picture) [1].\n\nAlso in your documents:\n- x [2]'
    got = plain.street_label(q, text)
    assert got.startswith("The app found no label for the mill itself [1]. It may stand there too small") and "Mill Street" not in got and got.endswith("- x [2]")
    assert plain.street_label("what's the main street labelled as", text) == text
    assert plain.street_label(q, 'The map labels it "Bldg. B" on "Mill Street" [1].') == 'The map labels it "Bldg. B" on "Mill Street" [1].'
    assert plain.street_label("which street is the mill on", text) == text


def test_picture_only_measurement_is_marked_without_inventing_disagreements():
    quotes = [(1, "Table 4.2 lists the powder as a 15 g foil sachet.", "passage"),
              (2, "Cupboard bay photograph showing a label reading 25 g sachet.", "picture")]
    got = plain.pictured("The sachet is listed as 15 g [1] and 25 g [2].", quotes)
    assert "(read from a picture)" in got and "disagree" not in got
    already = "The table lists 15 g [1], whereas the cupboard photograph shows 25 g [2]."
    assert plain.pictured(already, quotes) == already
    # Two different things sharing a unit in one sentence must never be labelled a disagreement
    for sentence, qs in (
        ("The beam is 40 cm long [1] and the post is 90 cm tall [2].", [(1, "The beam is 40 cm long.", "passage"), (2, "Drawing of a 90 cm post.", "picture")]),
        ("Children get 15 g [1] and adults get 25 g [2].", [(1, "Children get 15 g.", "passage"), (2, "Chart showing adults get 25 g.", "picture")]),
        ("The tube is 12 cm long [1] and fits the box of 30 cm [2].", [(1, "The tube is 12 cm long.", "passage"), (2, "Photo of a 30 cm box.", "picture")]),
    ):
        res = plain.pictured(sentence, qs)
        assert "(read from a picture)" in res and "disagree" not in res


def test_comparison_retrieves_earliest_study_only_when_comparison_names_it(tmp_path):
    assert plain.compare_query("did the replication find priming in the subsoil, and how does that compare with the first study") == "priming subsoil"
    assert plain.compare_query("how many copies of the first edition were printed") is None  # not a comparison
    assert plain.compare_query("compare the old and new edition") is None  # does not ask for earliest/first study
    assert plain.compare_query("what is the fee for a lost card") is None
    s, vec = Store(tmp_path / "library.db"), Vectors().texts([0])[0]
    for key, title, dated, text in (
        ("orig", "Subsoil priming baseline jars", "2014-03-11", "Repeated exudate pulses increased subsoil carbon loss by +38% (P = 0.004)."),
        ("rep", "Preregistered replication of subsoil priming", "2019-06-17", "The replication found no evidence of subsoil priming (−3%)."),
    ):
        doc = s.add_doc(key, tmp_path / f"{key}.pdf", title, dated=dated)
        s.add_page(doc, 1, "text", text, "", (600, 800), 1.0, False)
        s.add_passages(doc, [(1, "text", "Results", text, [0, 0, 10, 10], vec)])
        s.finish_doc(doc, 1, "done", "")
    sources = answer.Sources(s)
    rep_id = s.db.execute("SELECT id FROM docs WHERE title LIKE 'Preregistered%'").fetchone()[0]
    n_rep = sources.number(rep_id, 1)
    quotes = [(n_rep, "The replication found no evidence of subsoil priming (−3%).", "passage")]
    seen = {(False, quotes[0][1])}
    out = plain.earliest_source(s, Vectors(), "priming subsoil", True, sources, quotes, seen, need=1)
    assert any("+38%" in t for _, t, _ in out)


def test_the_first_study_gets_a_passage_with_its_figure_when_only_its_introduction_was_given(tmp_path):
    """ux-10 researcher: two passages of the first study were in the prompt (introduction and method) but none of its results."""
    s, vec = Store(tmp_path / "library.db"), Vectors().texts([0])[0]
    for key, title, dated, texts in (
        ("orig", "Subsoil priming baseline jars", "2014-03-11", ["Subsoil priming is the loss of old carbon after fresh inputs.", "Jars of loess subsoil were pulsed weekly.",
                                                              "Exudate pulses raised subsoil carbon loss by 38% over the control."]),
        ("rep", "Preregistered replication of subsoil priming", "2019-06-17", ["The replication found no evidence of subsoil priming (-3%)."]),
    ):
        doc = s.add_doc(key, tmp_path / f"{key}.pdf", title, dated=dated)
        for n, text in enumerate(texts, 1):
            s.add_page(doc, n, "text", text, "", (600, 800), 1.0, False)
            s.add_passages(doc, [(n, "text", "Results", text, [0, 0, 10, 10], vec)])
        s.finish_doc(doc, len(texts), "done", "")
    sources = answer.Sources(s)
    orig = s.db.execute("SELECT id FROM docs WHERE title LIKE 'Subsoil%'").fetchone()[0]
    quotes = [(sources.number(orig, 1), "Subsoil priming is the loss of old carbon after fresh inputs.", "passage"),
              (sources.number(orig, 2), "Jars of loess subsoil were pulsed weekly.", "passage")]
    seen = {(False, q[1]) for q in quotes}
    out = plain.earliest_source(s, Vectors(), "priming subsoil", True, sources, quotes, seen)
    assert [t for _, t, _ in out[2:]] == ["Exudate pulses raised subsoil carbon loss by 38% over the control."]
    assert not plain.FIGURE.search("In 2014 the first study, on page 3, found priming.") and plain.FIGURE.search("a mean of 2.5 across sites")


def test_differ_in_a_comparison_of_two_named_things_does_not_ask_for_both_sides():
    assert not plain.sides_asked("what about pooled across all sites, and did 2016 vs 2017 differ")
    assert not plain.sides_asked("difference between the two wren chairs")
    for q in ("do the two manuals differ on the torque", "which one is right, 40 or 45 Nm?", "the leaflet and the label conflict, which is correct?"):
        assert plain.sides_asked(q), q


def test_two_pack_sizes_of_one_product_are_said_to_differ():
    """ux-8 nurse: 15 g and 25 g sachets side by side."""
    also = ("The Halverine sachet is orange [1].\n\nAlso in your documents\n\n- Ward 7 Pocket Formulary (10 Nov 2025): Halverine is presented as a 15 g foil sachet [2].\n"
            "- Ward 7 Pocket Formulary (10 Nov 2025): HalVERine 25 g sachets are shown in a container [3].")
    assert plain.pack_sizes(also).endswith("\n\nThe sizes differ: your documents give the Halverine sachet as 15 g [2] and as 25 g [3].")
    for same in (also.replace("25 g", "15 g"), also.replace("HalVERine 25", "Salvorine 25"), also + " They differ [2].",
                 "Plant garlic 5 cm deep [1]. Keep 15 cm apart [2]."):
        assert plain.pack_sizes(same) == same


def test_a_number_that_was_worked_out_is_taken_out_or_named():
    """g39: government-19 multiplied 5,300 km by 0.42 and got 2,274."""
    import types
    known = "Box 14: 5,300 km. Rate Cr 0.42 per km. 20 000 samples."
    chat = types.SimpleNamespace(says="", asked=0)

    def ask(*a, **kw):
        chat.asked += 1
        return {"answer": chat.says}
    chat.ask = ask
    made = "5,300 km at Cr 0.42 makes Cr 2,274 [1][2].\n\nAlso in your documents\n\n- The draft [3]."
    chat.says = "The form gives 5,300 km [1] and the rate is Cr 0.42 per km [2]; the documents don't give the result itself."
    assert plain.computed(chat, "q", made, known) == chat.says + "\n\nAlso in your documents\n\n- The draft [3]."
    for bad in ("It is Cr 2,226 [1].", "The rate is 0.42.", "The rate is 0.42 [7].", ""):
        chat.says = bad
        assert "[1][2]. The app worked out 2,274 itself; your documents don't give it.\n\nAlso" in plain.computed(chat, "q", made, known)
    chat.asked = 0
    for same in ("5300 km at 0.42 [1].", "It had 20,000 samples [1].", "Your documents don't say 2,274.", "The rate is 0.42 [12]."):
        assert plain.computed(chat, "q", same, known) == same
    assert chat.asked == 0


def test_text_carried_over_a_page_break_draws_no_marker_to_the_next_page():
    """historical-09 in g39: the total stands at the foot of page 1, the marker opened the coupon on page 2."""
    given = ('[1] "Gazette", page 2:\n(from the foot of page 1: The relief fund (all mills) has reached a total of $612.40 this week) and thanks are due. Coupon: name, street.\n\n'
             '[2] "Gazette", page 1:\nThe relief fund has reached a total of $612.40 this week\n')
    assert "612.40" not in cites.shown_in(given)[1] and "thanks are due" in cites.shown_in(given)[1]
    assert cites.mend("The relief fund total is $612.40 this week [1].", cites.shown_in(given)).rstrip(".").endswith("[2]")

def test_a_question_about_a_photo_is_tried_again_with_more_picture_descriptions(store, monkeypatch):
    """ux-8 cook: the blue bowl with the spoon was the ninth passage, the second try got eight."""
    seen = []
    monkeypatch.setattr(plain.evidence, "pack", lambda sources, close, *a: seen.append(close) or "")

    class No:
        def ask(self, messages, **kw):
            seen.append(messages[0]["content"])
            return {"answered": False, "answer": ""}
    sources = answer.Sources(store)
    doc = store.db.execute("SELECT id FROM docs").fetchone()[0]
    sources.number(doc, 1)
    quotes = [(1, f"text {k}", "passage") for k in range(8)] + [(1, "A blue bowl with a spoon.", "picture")]
    plain.restated(No(), "blue pot photo what colour was the ladle", "Your documents don't say this.", sources, quotes)
    assert seen[0][0][2] == "picture" and len(seen[0]) == 9
    plain.restated(No(), "what colour was the ladle", "Your documents don't say this.", sources, quotes)
    assert len(seen[2]) == 8


def test_a_label_from_prose_is_not_given_as_the_label_on_the_map():
    """ux-8's library: "Mill No. 2" stands in the text of a survey page that also has a picture."""
    q = "what's the mill labelled as on the plat map"
    quotes = [(1, "A plat map with Depot Road and Elm Street.", "picture"), (1, "Bench mark on the sill of the mill formerly called Mill No. 2", "passage")]
    out = plain.prose_label(q, "The documents identify the mill as Mill No. 2 [1].\n\nAlso in your documents\n\n- The Sentinel: the mill burned [2].", quotes)
    assert out.startswith("The app found no label for the mill itself") and "not the picture: The documents identify the mill as Mill No. 2 [1]." in out and "burned [2]" in out
    for question, same in ((q, "The mill is labelled \"Depot Road\" [1]."), (q, "Your documents don't say this."), ("who owned Mill No. 2", "It was Mill No. 2 [1]."),
                           (q, "It has no name [1].")):
        assert plain.prose_label(question, same, quotes) == same


def test_trimmed_passages_skips_boilerplate_duplicates_and_decays_only_weak_tagalongs(tmp_path):
    from pdfrag.store import Store
    store = Store(tmp_path / "t.db")
    hits = [
        {"doc": 1, "page": 1, "passages": [
            {"id": 1, "kind": "text", "text": "Repeated footer text.", "box": [0, 0, 1, 1], "score": 0.10},
            {"id": 2, "kind": "text", "text": "Lead page main fact.", "box": [0, 0, 1, 1], "score": 0.09},
            {"id": 3, "kind": "text", "text": "Lead page companion fact.", "box": [0, 0, 1, 1], "score": 0.07},
        ]},
        {"doc": 2, "page": 1, "passages": [{"id": 4, "kind": "text", "text": "Second page.", "box": [0, 0, 1, 1], "score": 0.08}]},
        {"doc": 3, "page": 1, "passages": [{"id": 5, "kind": "text", "text": "Third page.", "box": [0, 0, 1, 1], "score": 0.075}]},
        {"doc": 4, "page": 1, "passages": [
            {"id": 6, "kind": "text", "text": "Repeated footer text.", "box": [0, 0, 1, 1], "score": 0.072},
            {"id": 7, "kind": "text", "text": "Fourth page real passage.", "box": [0, 0, 1, 1], "score": 0.068},
            {"id": 8, "kind": "text", "text": "Fourth page weak tagalong.", "box": [0, 0, 1, 1], "score": 0.050},
        ]},
        {"doc": 5, "page": 1, "passages": [{"id": 9, "kind": "text", "text": "Fifth page main passage.", "box": [0, 0, 1, 1], "score": 0.040}]},
    ]
    try:
        passages, _ = plain.trimmed_passages(store, hits, lead=set())
    finally:
        store.close()
    ids = [p["id"] for _, _, p in passages]
    assert 6 not in ids
    assert ids.index(3) < ids.index(9)
    assert ids.index(7) < ids.index(9) < ids.index(8)


def test_trimmed_passages_capped_guard_protects_strong_companions_and_second_doc(tmp_path):
    from pdfrag.store import Store
    store = Store(tmp_path / "g.db")
    hits = [
        {"doc": 1, "page": 1, "score": 0.18, "passages": [{"id": 1, "kind": "text", "text": "Lead doc p1.", "box": [0, 0, 1, 1], "score": 0.18}]},
        {"doc": 1, "page": 2, "score": 0.17, "passages": [{"id": 2, "kind": "text", "text": "Lead doc p2.", "box": [0, 0, 1, 1], "score": 0.17}]},
        {"doc": 1, "page": 3, "score": 0.16, "passages": [{"id": 3, "kind": "text", "text": "Lead doc p3.", "box": [0, 0, 1, 1], "score": 0.16}]},
        {"doc": 1, "page": 4, "score": 0.15, "passages": [
            {"id": 4, "kind": "text", "text": "Lead doc p4 main.", "box": [0, 0, 1, 1], "score": 0.15},
            {"id": 5, "kind": "text", "text": "Lead doc p4 tagalong.", "box": [0, 0, 1, 1], "score": 0.125},
        ]},
        {"doc": 2, "page": 1, "score": 0.13, "passages": [
            {"id": 6, "kind": "text", "text": "Second doc p1 main.", "box": [0, 0, 1, 1], "score": 0.13},
            {"id": 7, "kind": "text", "text": "Second doc p1 strong companion.", "box": [0, 0, 1, 1], "score": 0.11},
            {"id": 8, "kind": "text", "text": "Second doc p1 weak tail.", "box": [0, 0, 1, 1], "score": 0.08},
        ]},
        {"doc": 2, "page": 2, "score": 0.12, "passages": [
            {"id": 9, "kind": "text", "text": "Second doc p2 main.", "box": [0, 0, 1, 1], "score": 0.12},
            {"id": 10, "kind": "text", "text": "Second doc p2 strong companion.", "box": [0, 0, 1, 1], "score": 0.10},
        ]},
        {"doc": 3, "page": 1, "score": 0.125, "passages": [
            {"id": 11, "kind": "text", "text": "Third doc first page main.", "box": [0, 0, 1, 1], "score": 0.125},
            {"id": 12, "kind": "text", "text": "Third doc first page step 2.", "box": [0, 0, 1, 1], "score": 0.108},
            {"id": 13, "kind": "text", "text": "Third doc first page step 3.", "box": [0, 0, 1, 1], "score": 0.102},
            {"id": 14, "kind": "text", "text": "Third doc first page 4th overflow.", "box": [0, 0, 1, 1], "score": 0.101},
            {"id": 15, "kind": "text", "text": "Third doc first page weak noise.", "box": [0, 0, 1, 1], "score": 0.085},
        ]},
        {"doc": 4, "page": 1, "score": 0.06, "passages": [{"id": 16, "kind": "text", "text": "Fourth doc main.", "box": [0, 0, 1, 1], "score": 0.06}]},
    ]
    # Also verify a weak text chunk under an already-high picture hit is never promoted
    pic_hits = [
        {"doc": 1, "page": 1, "score": 0.18, "passages": [{"id": 1, "kind": "text", "text": "Lead p1.", "box": [0, 0, 1, 1], "score": 0.18}]},
        {"doc": 2, "page": 1, "score": 0.17, "passages": [
            {"id": 2, "kind": "figure", "text": "A picture on doc 2.", "box": [0, 0, 1, 1], "score": 0.17},
            {"id": 3, "kind": "text", "text": "Unrelated table on doc 2.", "box": [0, 0, 1, 1], "score": 0.02},
        ]},
        {"doc": 1, "page": 2, "score": 0.16, "passages": [{"id": 4, "kind": "text", "text": "Lead p2.", "box": [0, 0, 1, 1], "score": 0.16}]},
        {"doc": 1, "page": 3, "score": 0.15, "passages": [{"id": 5, "kind": "text", "text": "Lead p3.", "box": [0, 0, 1, 1], "score": 0.15}]},
        {"doc": 1, "page": 4, "score": 0.14, "passages": [{"id": 6, "kind": "text", "text": "Lead p4.", "box": [0, 0, 1, 1], "score": 0.14}]},
    ]
    try:
        passages, _ = plain.trimmed_passages(store, hits, lead=set())
        pic_passages, _ = plain.trimmed_passages(store, pic_hits, lead=set())
    finally:
        store.close()
    ids = [p["id"] for _, _, p in passages]
    # Second doc p1 promoted ahead of lead doc p4 so a long leading doc cannot fill the room first
    assert ids.index(6) < ids.index(4)
    # Second doc top 2 pages keep strong companions (>= 0.80) but still decay weak tails (< 0.80)
    assert ids.index(7) < ids.index(16) and ids.index(10) < ids.index(16)
    assert ids.index(16) < ids.index(8)
    # First page of a newly represented doc keeps up to 3 strong passages (c < 3, >= 0.80) and decays 4th overflow & weak noise
    assert ids.index(12) < ids.index(16) and ids.index(13) < ids.index(16)
    assert ids.index(16) < ids.index(14) and ids.index(16) < ids.index(15)
    # Repeat page of already-represented lead doc (p4) still decays < 0.90 tag-alongs
    assert ids.index(16) < ids.index(5)
    # Weak text chunk under an already-high picture hit stays at the bottom, never promoted
    pic_ids = [p["id"] for _, _, p in pic_passages]
    assert pic_ids[-1] == 3


def test_a_sentence_that_a_page_gives_no_number_is_marked_where_the_page_answers(tmp_path):
    """ux-9 tenant: "... page 5, gives no number for this [1]" marked the paragraph about a repair request number, for its word "number"; clause 9.3, which
    the next sentence cites, is the place."""
    s = Store(tmp_path / "library.db")
    doc = s.add_doc("a", tmp_path / "lease.pdf", "Residential Lease Agreement – Unit 4B, 218 Linnet Street")
    s.add_page(doc, 5, "text", "9.2 Reporting repairs. Report each repair on the portal. Keep the request number until the work is finished. Use that number when"
               " supplying further particulars.\n\n9.3 Access for work. The Tenant shall give the Landlord access to the Premises for inspection, measurement"
               " and repair on the notice required by law. In an emergency the Landlord may enter without prior notice.")
    sources = answer.Sources(s)
    sources.number(doc, 5)
    lead = '"Residential Lease Agreement – Unit 4B, 218 Linnet Street" (12 Aug 2024), page 5, gives no number for this [1].'
    out = answer.done(lead + " The Landlord must give the notice required by law for inspection, measurement and repair, and may enter without prior notice"
                      " in an emergency [1].", sources)
    first, second = out["marks"]
    assert first["parts"] == second["parts"] and any("9.3" in p for p in first["parts"]) and not any("request number" in p for p in first["parts"])
    alone = answer.done(lead, sources)["marks"][0]  # nothing else cites the page: no part is chosen by the missing word
    assert not any("request number" in p for p in alone["parts"])
    from pdfrag import places
    assert places.not_given("The documents do not state the date F-2291 was paid, but a payment of 2,580.00 was made on 14 Mar [1].") is None
    assert places.not_given("Keep the request number until the work is finished [1].") is None


def test_the_room_for_evidence_is_reckoned_from_what_stands_in_the_prompt():
    """10 GB cards (context 12,288): half of the found pages were cut off, since 3 characters counted as a token and 5,600 tokens stayed free."""
    import types
    prose, accounts = "The tenant gives access for inspection and repair on the notice required by law. " * 50, "| 1,204.50 | 3,310.00 | 88.1 % | 12,990.75 |\n" * 80
    assert 3.8 < len(prose) / plain.tokens(prose) < 6 and len(accounts) / plain.tokens(accounts) < 2.6
    card = types.SimpleNamespace(ctx=12288)
    assert plain.room_for(card, ["x" * 4000], [prose]) > 30000 > plain.room_for(card, ["x" * 4000], [accounts])
    assert plain.room_for(types.SimpleNamespace(ctx=12288, effort="low"), ["x" * 4000], [prose]) < plain.room_for(card, ["x" * 4000], [prose])
    for text in (prose, accounts):  # evidence, the rest and the answer fit together
        room = plain.room_for(card, ["x" * 4000], [text])
        assert plain.tokens(text) / len(text) * room + 1400 < card.ctx
    assert plain.room_for(types.SimpleNamespace(ctx=2048), ["x" * 9000], [prose]) == 3000


def test_the_bigger_room_is_only_for_comparisons():
    """g42 and g44: the bigger room lost on common questions (-0.22, -0.26 against g40) and won on hard ones; comparisons keep it (ux-9 researcher)."""
    assert plain.COMPARE.search("how does the replication compare with the first study")
    assert not plain.COMPARE.search("how much notice does the landlord give")



def test_an_also_line_takes_the_date_of_the_part_it_cites():
    cites_ = {1: {"doc": 1, "dated": "2024-03-02"}, 2: {"doc": 2, "dated": "2024-02-15"}, 3: {"doc": 2, "dated": "2024-06-09"}, 4: {"doc": 3, "dated": "2023-05-01"}}
    own = {1: "2024-03-02", 2: "2025-01-10", 3: "2023-05-01"}.get
    text = 'Paid on 2 Mar [1].\n\nAlso in your documents:\n- "Supplier invoices 2024 (bundle)" (10 Jan 2025): invoice of 15 Feb, 120.00, paid 10 Jan 2025 [2]'
    out = plain.also_dated(text, cites_, own)
    assert out.endswith('- "Supplier invoices 2024 (bundle)" (15 Feb 2024): invoice of 15 Feb, 120.00, paid 10 Jan 2025 [2]')  # the title and the text stay
    two = text.replace("[2]", "[2][3]")
    assert plain.also_dated(two, cites_, own).endswith('- "Supplier invoices 2024 (bundle)": invoice of 15 Feb, 120.00, paid 10 Jan 2025 [2][3]')
    agrees = text.replace("10 Jan 2025):", "Feb 2024):")
    assert plain.also_dated(agrees, cites_, own) == agrees
    colon = 'X [1].\n\nAlso in your documents:\n- "Plot 14: Garden Calendar" (20 Jan 2024): sow in March [2]'
    assert plain.also_dated(colon, cites_, own).endswith('- "Plot 14: Garden Calendar" (15 Feb 2024): sow in March [2]')
    title = 'X [1].\n\nAlso in your documents:\n- Statements, January–December 2024 (Joinery Ltd) (10 Jan 2025): opening balance 9.00 [2]'
    assert plain.also_dated(title, cites_, own).endswith('- Statements, January–December 2024 (Joinery Ltd) (15 Feb 2024): opening balance 9.00 [2]')
    whole_doc = 'X [1].\n\nAlso in your documents:\n- "Notes" (1 Jun 2023): Y [4]'  # the document's own date: the writer may know better
    assert plain.also_dated(whole_doc, cites_, own) == whole_doc


def test_the_clock_caution_is_only_for_a_picture_of_a_clock_and_only_once():
    ring = [(1, "A 24-hour coloured ring chart of the trading zones: Zone B opens 06:00 and closes 14:30.", "picture")]
    out = plain.pictured("Zone B trades from 06:00 to 14:30 [1].", ring)
    assert "clock hands" not in out and out == "Zone B trades from 06:00 to 14:30 (read from a picture) [1]."
    chart = [(2, "Check the clock chart below for your zone's window; times in 24-hour clock.", "picture")]
    assert "clock hands" not in plain.pictured("Pack down after 22:00 [2].", chart)
    twice = plain.pictured("Zone B trades from 06:00 to 14:30 [1]. Pack down after 14:30 [2].", ring + chart)
    assert twice.count("(read from a picture)") == 1
    clock = [(1, "A clock on the mantel, its hands at about 4:15.", "picture")]
    out = plain.pictured("The clock shows 4:15 [1]. So the seance began after 4:15 [1].", clock)
    assert out.count("clock hands are often misread") == 1 and out.count("picture") == 1
    assert plain.pictured("They met at 4:15 [2].", clock + [(2, "Minutes of the meeting.", "passage")]) == "They met at 4:15 [2]."  # no picture cited


def test_an_also_line_that_only_introduces_the_same_document_goes():
    doc_of = {1: "zones", 2: "zones", 3: "rules", 4: "zones"}.get
    text = ("Zone B trades from 06:00 to 14:30 [1].\n\nAlso in your documents:\n- \"Trading Zones\" (2024): Each trading zone follows its own daily timetable [2]\n"
            "- \"Market Rules\" (2023): Zone B closes at 14:00 on public holidays [3]")
    out = plain.intro_line(text, doc_of)
    assert "daily timetable" not in out and "public holidays [3]" in out
    alone = text.split("\n- \"Market")[0]
    assert plain.intro_line(alone, doc_of) == "Zone B trades from 06:00 to 14:30 [1]."
    keep = text.replace("Each trading zone follows its own daily timetable [2]", "Zone B closes early in winter, except on market days [4]")
    assert plain.intro_line(keep, doc_of) == keep  # a condition or exception from the same document stays
    fact = text.replace("Each trading zone follows its own daily timetable", "Stalls are set up from the north gate")
    assert plain.intro_line(fact, doc_of) == fact  # a fact about the item, not a rule for every one, stays
    vague = text.replace("06:00 to 14:30", "early to mid-afternoon")
    assert plain.intro_line(vague, doc_of) == vague  # the direct answer states no figure from that document


def test_an_answer_about_another_person_of_that_name_becomes_a_denial():
    passages = ["Then Tobiah Grell works the ferry. If Grell is late, ring the bell, says old Grell.", "Dear Mags, I am not mad Mags. Your brother, Tobiah"]
    wrong = ("Tobiah Grell's flat is aboard the ferry to Hollowmere [1].\n\nAlso in your documents:\n"
             "- \"Props Pack\" (14 Sep 2019): Tobiah Grell left his boots in a hut [2]")
    out = plain.someone_else("where does mags grell live", wrong, passages)
    assert plain.DENIAL.search(out) and "Mags Grell" in out and "Tobiah Grell, another person" in out and "ferry" not in out
    right = "Tobiah Grell lives aboard the ferry to Hollowmere [1]."
    assert plain.someone_else("where does tobiah grell live", right, passages) == right  # the person asked about is named
    assert plain.someone_else("where does tobiah live", right, passages) == right  # a single name is left alone
    assert plain.someone_else("where does mags grell live", "Mags Grell lives in Gullwrack [2].", passages) == "Mags Grell lives in Gullwrack [2]."
    assert plain.someone_else("what if grell is late", "If Grell is late, ring the bell [1].", passages) == "If Grell is late, ring the bell [1]."
    lease = ["Under this Lease the tenant may receive clients. See My Home in the app.", "Residential Lease - Unit 4B"]
    said = 'The "Residential Lease" (12 Aug 2024) permits five visits a week [1].'
    assert plain.someone_else("but my lease says i can??", said, lease) == said  # a pronoun is no name (legal-24)
