import datetime
import io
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


class Writes(Chat):
    """"{Title|page}" in its reply becomes the number that the page has in the prompt. Its short calls leave the answer as it is."""

    def ask(self, messages, schema=None, max_tokens=0):
        return {"answer": "", "same": True, "keep": True, "answered": False, "amount": "", "missing": ""} if schema else self.whole

    def stream(self, messages):
        self.final = messages[-1]["content"]
        at = {(title, page): n for n, title, page in re.findall(r'^\[(\d+)\] "(.*?)"[^\n]*?, page (\d+)', self.final, re.M)}
        yield "Answer: " + re.sub(r"\{([^{}|]+)\|(\d+)\}", lambda m: f"[{at[m[1], m[2]]}]", self.says)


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


def test_conflict_rule_keeps_standard_notes_and_requires_same_scope(store):
    chat = Chat("Answer: Behind Gate C [1].")
    run(store, chat)
    assert "side by side" in chat.final
    assert "same item, period, and measure" in chat.final
    assert "At most eight lines." in chat.final
    assert "Asked:" not in chat.final and "asked item" not in chat.final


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
    assert run(store, chat, "Where do the bins go in 2027?")[-1]["done"]["text"].startswith("Your documents don't say")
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
    assert all(c["says"] and c["kind"] for c in done["closest"])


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


def test_next_year_is_the_year_after_the_one_the_question_is_asked_in():
    today = datetime.date(2026, 12, 19)
    asked = plain.with_next_year("can the landlord charge for parking next year", today)
    lease = "[1] Residential Lease, p. 3\nThe parking space is granted at no charge for the remainder of the Term."
    assert plain.unyeared(asked, lease) == ["2027"]
    assert plain.unyeared(asked, lease + " Until 31 August 2027.") == []
    assert plain.unyeared(plain.with_next_year("what will next year's parking charge be", today), lease) == ["2027"]
    for q in ("what happened the next year", "what did the 2024 plan say about next year", "what is the fee this year"):
        assert plain.with_next_year(q, today) == q


def test_the_second_part_starts_on_its_own_line():
    text = 'The sachet is orange [1]. Also in your documents:\n- "Formulary" (10 Nov 2025): a 15 g sachet [2].'
    assert plain.own_line(text) == 'The sachet is orange [1].\n\nAlso in your documents:\n- "Formulary" (10 Nov 2025): a 15 g sachet [2].'
    assert plain.parts(plain.own_line(text))[0].strip() == "The sachet is orange [1]."
    for same in (plain.own_line(text), "It is also in your documents: see the list [1].", "One line [1]."):
        assert plain.own_line(same) == same


def test_a_year_no_cited_passage_names_is_said_first():
    class Sources:
        pages = [(1, 3), (2, 2)]

        def name(self, n):
            return ["Residential Lease (12 Aug 2024)", "Income Return Instructions 2026"][n - 1]

    q = "can my landlord put up the rent for the parking space in 2027"
    lease = (1, "The parking space is granted at an additional monthly charge of Zero Dollars ($0.00) for the remainder of the Term.", "passage")
    tax = (2, "If you file online, you must send us your 2026 return by 31 January 2027.", "passage")
    text = "The parking space costs $0.00 for the remainder of the Term [1].\n\nAlso in your documents:\n- Income Return Instructions 2026: the return is due [2]."
    assert plain.not_for(q, text, Sources(), [lease, tax]) == "Your documents don't say this for 2027. " + text
    assert plain.not_for(q, "The fee is $0.00.", Sources(), [lease]) == "Your documents don't say this for 2027. The fee is $0.00."
    named = (1, "The parking space is free until 31 August 2027.", "passage")
    assert plain.not_for(q, text, Sources(), [named, tax]) == text
    denied = "The documents do not state whether the landlord can increase the parking rent in 2027.\n\nAlso in your documents:\n- Lease: $0.00 [1]."
    assert plain.not_for(q, denied, Sources(), [lease, tax]) == denied
    assert plain.not_for("can my landlord put up the rent for the parking space", text, Sources(), [lease, tax]) == text
    assert plain.not_for("profit after tax fy24", "The profit was £404k [1].", Sources(), [(1, "Profit 2024: £404k", "passage")]) == "The profit was £404k [1]."
    listed = "Gallows Lane is Elm Street [1].\n\nAlso in your documents:\n- Letters (16 Aug 1924): No. 4 Gallows Lane [2]."
    assert plain.not_for("greta's 1924 address, what street is that now", listed, Sources(), [lease]) == listed
    assert plain.not_for("the mill 1921-1926", "It was leased in 1921 [1].", Sources(), [(1, "Leased 1921.", "passage")]) == "It was leased in 1921 [1]."
    assert plain.not_for("when was invoice F-2291 paid", "It was paid on 3 May [1].", Sources(), [(1, "Invoice F 2291 paid 3 May", "passage")]) == "It was paid on 3 May [1]."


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
    assert out == ("You left the replication out of answers, so this answer can't give its findings."
                   '\n\nYour other documents say:\n"Field study across four sites" found a significant effect [1].')
    assert "priming in loess" not in out
    denied = plain.stand_in("Your documents don't say this.", ask, left, papers)
    assert denied.startswith("You left") and "other documents" not in denied
    named = plain.stand_in('The replication in "Field study across four sites" (5 Nov 2018) found a significant effect [1].', ask, left, papers)
    assert named.endswith('\n\nYour other documents say:\n"Field study across four sites" (5 Nov 2018) found a significant effect [1].')  # ux-9: twice
    for text, q, gone in (("It was significant [1].", ask, []), ("It was significant [1].", "was the effect significant", left),
                          ("The replication was left out of answers [1].", ask, left)):
        assert plain.stand_in(text, q, gone, papers) == text


def test_a_payment_matched_by_firm_and_amount_is_called_probable(papers):
    pages = {papers.pages[3], papers.pages[4]}
    out = plain.matched("F-2291 was paid on 14 March 2024 [4].", papers, pages, "when did we pay invoice f-2291")
    assert out == "Probably: F-2291 was paid on 14 March 2024 [4]. The bank line has the same firm and amount but doesn't name F-2291 [4][5]."  # ux-11: the doubt leads; the conclusion opens the bank line too (ux-7), and the invoice among the sources (ux-9)
    out = plain.matched("The documents do not state the exact date invoice F-2291 was paid, but they show a payment of 2,580.00 to Fenwright on 14 Mar [4].\n\nAlso in your documents:\n- Due on 31 March [1].",
                        papers, pages, "when did we pay invoice F-2291")  # ux-6: the bookkeeper stopped at the denial
    assert out.startswith("Probably: the documents show a payment of 2,580.00 to Fenwright on 14 Mar [4]. The bank line has") and out.endswith("\n\nAlso in your documents:\n- Due on 31 March [1].")
    # When the answer also cites the invoice page containing F-2291 ([5]), the probable-payment sentence cites both bank line and invoice ([4][5])
    both = plain.matched("The documents show a payment of 2,580.00 to Fenwright on 14 Mar [4].\n\nAlso in your documents:\n- Invoice F-2291 total 2,580.00 [5].",
                         papers, pages, "when did we pay invoice F-2291")
    assert "doesn't name F-2291 [4][5]." in both
    # ux-9: "but a payment ... was made" (no "they show") and the invoice among the sources but not cited: the payment leads, the invoice is cited
    ux9 = plain.matched("The documents do not state the exact date invoice F-2291 was paid, but a payment of 2,580.00 was made to Fenwright on 14 Mar [4].",
                        papers, pages, "when did we pay invoice F-2291")
    assert ux9 == ("Probably: the documents show that a payment of 2,580.00 was made to Fenwright on 14 Mar [4]. The bank line has the same"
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
    assert out["text"] == ("I could not find what a limiting reagent is in the one document that was searched. The pages that came closest were read. "
                           "1 more is left out of answers and was not searched.")
    assert plain.sought("how do i reset the washer?") == "an answer to “how do i reset the washer”" and plain.sought("What are the opening hours?") == "what the opening hours are"
    assert plain.sought("what is covered by the lease") == "an answer to “what is covered by the lease”"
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
    told = 'No number is given for this in "Lease", page 5 [1]. Access is given on the notice required by law [1]. In an emergency at once [1].'
    assert plain.no_amount(chat, q, text, src) == told
    chat.found = "on the notice required by law"  # words, no amount
    assert plain.no_amount(chat, q, text, src) == told
    amended = types.SimpleNamespace(pages=src.pages, store=s, name=lambda n: '"Lease", page 5 - still in force, except for the clauses that "Amendments" says it changes')
    assert plain.no_amount(chat, q, text, amended) == told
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
    assert plain.unread_label(text, {1}, "what's the mill labelled as on the plat map").startswith("The app found no label for the mill on the picture itself [1]. It may stand there")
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
    street = (1, "A street scene; a clock on the bank.\nClose-up clock reading: not certain", "picture")
    lamp = (2, "Panel: the lighthouse keeper's room, a stove.\nClose-up clock reading: 4:10", "picture")
    got = plain.clock_time("time on the clock in the lighthouse", "Your documents don't say this.", [street, lamp], sources)
    assert got.startswith("The clock in this picture seems to show 4:10 (read from the picture, not from any text) [2].") and got.index("[2]") < got.index("[1]")
    got = plain.clock_time("time on the clock in the hallway", "Your documents don't say this.", [street, lamp], sources)
    assert got.index("[2]") < got.index("[1]")


def test_a_value_from_a_table_for_one_group_says_which_and_a_look_alike_warning_is_passed_on():
    table = ("Table 4.1: Ward 7 Adult Antiemetic Dosing Table\n| Drug & Class | Max / 24 h |\n| Halvorine (pyro-oxazine) | 12 mg/24 h |")
    warn = ("LASA Alert. Halvorine (antiemetic) and Halverine (oral potassium-binding sachet) are a Category A Look-Alike/Sound-Alike pair on Ward 7. "
            "Never accept unspelled verbal orders.")
    quotes = [(1, warn, "passage"), (1, table, "passage")]
    q = "halvorine max mg per 24h"
    got = plain.scoped(q, "The maximum is 12 mg in 24 hours [1].", quotes)
    assert got == "The maximum is 12 mg in 24 hours (from Table 4.1: Ward 7 Adult Antiemetic Dosing Table) [1]."
    assert plain.scoped("adult max dose of halvorine", "The maximum is 12 mg in 24 hours [1].", quotes) == "The maximum is 12 mg in 24 hours [1]."
    assert plain.scoped(q, "It is given by mouth [1].", quotes) == "It is given by mouth [1]."
    kept = "It is given by mouth [1].\n\n\nAlso in your documents:\n- x [2]\n"
    assert plain.scoped(q, kept, quotes) == kept
    plainer = [(1, "Table 2: Stock levels\n| Halvorine | 12 |", "passage")]
    assert plain.scoped(q, "There are 12 [1].", plainer) == "There are 12 [1]."
    got = plain.look_alike(q, "The maximum is 12 mg in 24 hours [1].\n\nAlso in your documents:\n- x [2]", quotes)
    assert got.startswith("The maximum is 12 mg in 24 hours [1]. The page also warns: Halvorine (antiemetic) and Halverine") and got.endswith("pair on Ward 7. [1]\n\nAlso in your documents:\n- x [2]")
    assert plain.look_alike("ondansetron max dose", "The maximum is 12 mg [1].", quotes) == "The maximum is 12 mg [1]."
    assert plain.look_alike(q, "12 mg [1]. Not the same as Halverine [1].", quotes) == "12 mg [1]. Not the same as Halverine [1]."


def test_an_also_line_from_another_address_is_left_out(tmp_path):
    s = Store(tmp_path / "library.db")
    sources = answer.Sources(s)
    for key, title in (("home", "Residential Lease Agreement – Unit 4B, 218 Linnet Street"), ("shop", "Commercial Lease – 14 Harbour Road"),
                       ("rules", "House Rules for Unit 4B, 218 Linnet Street"), ("guide", "Tenant Rights Guide")):
        doc = s.add_doc(key, tmp_path / f"{key}.pdf", title)
        s.add_page(doc, 1, "text", "x", "", (600, 800), 1.0, False)
        sources.number(doc, 1)
    text = "No number is given for this [1].\n\nAlso in your documents:\n- The shop lease asks 48 hours [2]\n- Quiet hours [3]\n- The law asks 24 hours [4]"
    assert plain.other_address(text, sources) == "No number is given for this [1].\n\nAlso in your documents:\n- Quiet hours [3]\n- The law asks 24 hours [4]"
    alone = "No number is given for this [1].\n\nAlso in your documents:\n- The shop lease asks 48 hours [2]"
    assert plain.other_address(alone, sources) == "No number is given for this [1]."
    assert plain.other_address(text.replace("[1].", "[4]."), sources) == text.replace("[1].", "[4].")
    summary = "No number of hours is given [1]. The commercial lease at another address asks 48 hours [2]. House rules ask for notice [3].\n\nAlso in your documents:\n- The law asks 24 hours [4]"
    assert plain.other_address(summary, sources) == "No number of hours is given [1]. House rules ask for notice [3].\n\nAlso in your documents:\n- The law asks 24 hours [4]"
    both = "No number of hours is given [1], and the shop lease asks 48 hours [1][2]."
    assert plain.other_address(both, sources) == both
    only = "No number of hours is given [1]. The shop lease asks 48 hours [2]."
    assert plain.other_address(only, sources) == "No number of hours is given [1]."


def test_a_label_on_a_map_is_read_only_from_a_picture_of_a_map():
    q = "what's the mill labelled as on the plat map"
    clipping = (1, "A black and white newspaper clipping shows a headline: TERRIFYING Blaze at PELLAM FORD - Vandermullen Mill", "picture")
    plat = (2, "A grainy plat map titled Survey and Plat of the Town. Mill Street runs along the river.", "picture")
    got = plain.prose_label(q, "The mill is labelled as the Vandermullen Mill [1].", [clipping, plat])
    assert got.startswith("The app found no label for the mill itself")
    named = (2, plat[1] + " A building by the river is labelled Vandermullen Mill.", "picture")
    assert plain.prose_label(q, "The mill is labelled as the Vandermullen Mill [2].", [clipping, named]) == "The mill is labelled as the Vandermullen Mill [2]."
    assert plain.of_kind("what does the poster say", "A poster for the fair") and not plain.of_kind("on the map", "A newspaper clipping")
    assert plain.of_kind("what is he holding", "A newspaper clipping")
    assert plain.of_kind("blue pot photo what colour was the ladle", "An illustration shows a blue pot and a ladle with an orange handle")
    assert plain.of_kind("in the photo who stands left", "Two men stand by a cart") and not plain.of_kind("in the photo who stands left", "A map of the mill race")
    assert not plain.of_kind("what is the mill labelled on the map", "An illustration of the mill")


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
        ("news", "Weekly Sentinel", "1925-09-18", "Planting starts as soon as the frost quits the subsoil, 12 days late."),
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


def test_both_sides_names_no_date_a_title_already_carries_and_drops_also_lines_of_a_side(tmp_path):
    """g52 historical-24: a collection's last date read as the date of the fire; the letter was a side and an also-line."""
    import types
    s = Store(tmp_path / "library.db")
    docs = []
    for key, title, dated in (("min", "Minutes of the Council, 1921-1924", "1924-12-08"), ("news", "The Weekly Sentinel", "1925-09-18"), ("let", "Letters, 1919-1925", "1925-06-07")):
        doc = s.add_doc(key, tmp_path / f"{key}.pdf", title, dated=dated)
        s.add_page(doc, 1, "text", "x", "", (600, 800), 1.0, False)
        s.finish_doc(doc, 1, "done", "")
        docs.append(doc)
    sources = answer.Sources(s)
    n1, n2, n3 = (sources.number(d, 1) for d in docs)
    chat = types.SimpleNamespace(ask=lambda *a, **k: {"differ": True, "sides": [{"source": n1, "says": "Saturday, 11 March"}, {"source": n2, "says": "Tuesday, 14 March"},
                                                                                     {"source": n3, "says": "Tuesday night last"}]})
    text = (f"The minutes say 11 March [{n1}], the paper 14 March [{n2}].\n\nAlso in your documents:\n- Letters, 1919-1925: a fire on Tuesday night last [{n3}].\n"
            f"- The Weekly Sentinel: the mill was insured [{n2}].")
    out = plain.both_sides(chat, "mill fire date - was it the 11th or 14th march 1922?", text, sources)
    assert out.startswith('Your documents differ: "Minutes of the Council, 1921-1924" says Saturday, 11 March [')
    assert '"The Weekly Sentinel" (18 Sep 2025)' not in out and "(18 Sep 1925)" in out  # no year in the title: its date stays
    assert "Also in your documents" in out and "a fire on Tuesday night last" not in out.split("Also in your documents")[1] and "insured" not in out
    revised = plain.both_sides(chat, "mill fire date - was it the 11th or 14th march 1922?", text.replace("The minutes say 11 March", "The date was corrected to 11 March"), sources)
    assert revised.startswith("The date was corrected to 11 March") and "Your documents differ: " in revised.split("Also in your documents")[0]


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
    shown = (1, 'A photograph of an orange sachet, labeled with "Halverine" and "HLV 15".', "picture")
    assert plain.pack_sizes(also, [shown]).endswith('as 25 g [3]. The sachet in the picture is marked "HLV 15" [1].')
    assert plain.pack_sizes(also, [(2, shown[1], "picture")]).endswith("as 25 g [3].")
    assert plain.pack_sizes(also, [shown, (1, 'A box marked "25 g".', "picture")]).endswith("as 25 g [3].")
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


def test_a_denial_about_a_map_is_replaced_only_by_what_a_picture_shows(store):
    """ux-11 historian: "what's the mill labelled as on the plat map" was denied rightly; the second try named the mill from a newspaper headline."""
    class Says:
        def __init__(self, answer):
            self.answer = answer

        def ask(self, messages, **kw):
            return {"answered": True, "answer": self.answer}
    sources = answer.Sources(store)
    doc = store.db.execute("SELECT id FROM docs").fetchone()[0]
    for page in (1, 2):
        sources.number(doc, page)
    quotes = [(1, "FIRE AT THE VANDERMULLEN MILL", "passage"), (2, "A plat map with Depot Road; the lettering on the mill can't be read.", "picture")]
    denied = "Your documents don't say this."
    q = "what's the mill labelled as on the plat map"
    assert plain.restated(Says("The mill is labelled as the Vandermullen Mill [1]."), q, denied, sources, quotes) == denied
    assert plain.restated(Says("The mill is labelled Depot Mill [2]."), q, denied, sources, quotes) == "The mill is labelled Depot Mill [2]."
    assert plain.restated(Says("It was the Vandermullen Mill [1]."), "what was the mill called", denied, sources, quotes) == "It was the Vandermullen Mill [1]."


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
    for lead in ('"Residential Lease Agreement – Unit 4B, 218 Linnet Street" (12 Aug 2024), page 5, gives no number for this [1].',
                 'No number is given for this in "Residential Lease Agreement – Unit 4B, 218 Linnet Street" (12 Aug 2024), page 5 [1].'):
        _marked_where_the_page_answers(lead, sources)
    from pdfrag import places
    assert places.not_given("The documents do not state the date F-2291 was paid, but a payment of 2,580.00 was made on 14 Mar [1].") is None
    assert places.not_given("Keep the request number until the work is finished [1].") is None


def _marked_where_the_page_answers(lead, sources):
    out = answer.done(lead + " The Landlord must give the notice required by law for inspection, measurement and repair, and may enter without prior notice"
                      " in an emergency [1].", sources)
    first, second = out["marks"]
    assert first["parts"] == second["parts"] and any("9.3" in p for p in first["parts"]) and not any("request number" in p for p in first["parts"])
    alone = answer.done(lead, sources)["marks"][0]  # nothing else cites the page: no part is chosen by the missing word
    assert not any("request number" in p for p in alone["parts"])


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
    legend = [(3, "PERMITTED TRADING | 00:00 | 22:00 | Zone B: 07:00-22:00\nThe diagram is a circular clock face with three rings. To the right of the"
                  " clock is a box: “Zone B: 07:00–22:00”.", "picture")]
    assert plain.pictured("Zone B trades until 22:00 [3].", legend) == "Zone B trades until 22:00 (read from a picture) [3]."
    hands = [(3, legend[0][1] + "\nA clock above the door, its hands at about 4:10.", "picture")]
    assert "clock hands" in plain.pictured("The clock over the door shows 4:10 [3].", hands)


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


def test_the_window_hears_how_far_the_pages_are_read(monkeypatch):
    said = [{"choices": [{"delta": {"role": "assistant", "content": None}}], "prompt_progress": {"total": 5000, "cache": 1000, "processed": 3000}},
            {"choices": [], "prompt_progress": {"total": 5000, "cache": 1000, "processed": 5000}},
            {"choices": [{"delta": {"content": "Notes:\n- a\n\nAnswer: "}}]}, {"choices": [{"delta": {"content": "Ten [1]."}}]}]
    sent = []

    def opened(request, timeout):
        sent.append(json.loads(request.data))
        return io.BytesIO(b"".join(b"data: " + json.dumps(s).encode() + b"\n\n" for s in said) + b"data: [DONE]\n\n")

    monkeypatch.setattr(answer.urllib.request, "urlopen", opened)
    chat = answer.Chat.__new__(answer.Chat)
    chat.port, chat.key, chat.think, chat.effort, chat.mute = 1, "k", False, "", {}
    pieces = list(chat.stream([]))
    assert sent[0]["return_progress"] is True
    assert [p.share for p in pieces if isinstance(p, answer.Read)] == [0.5, 1.0]
    assert "".join(p for p in pieces if p) == "Notes:\n- a\n\nAnswer: Ten [1]."
    seen = list(plain.after_notes(pieces))
    assert [p.share for p in seen if isinstance(p, answer.Read)] == [0.5, 1.0] and "".join(p for p in seen if p) == "Ten [1]."


def test_a_comparison_read_whole_also_reads_the_first_study_it_refers_to(tmp_path):
    s, vec = Store(tmp_path / "library.db"), Vectors().texts([0])[0]
    ids = {}
    for key, title, dated, text in (
        ("orig", "Exudate pulses prime old carbon in loess subsoil", "2014-03-11", "Repeated exudate pulses increased subsoil carbon loss by +38% over 21 days."),
        ("rep", "Preregistered replication of subsoil priming", "2019-06-17", "The replication found no evidence of subsoil priming (-3%)."),
    ):
        ids[key] = doc = s.add_doc(key, tmp_path / f"{key}.pdf", title, dated=dated)
        s.add_page(doc, 1, "text", text, "", (600, 800), 1.0, False)
        s.add_passages(doc, [(1, "text", "Results", text, [0, 0, 10, 10], vec)])
        s.finish_doc(doc, 1, "done", "")
    chat = Chat(says="No priming [1].", whole=f"#{ids['rep']}", points=["No priming was found (-3%)."])
    events = run(s, chat, "did the replication find priming in the subsoil, and how does that compare with the first study")
    reading = [d for e in events if e.get("reading") for d, _ in e["reading"]]
    assert ids["rep"] in reading and ids["orig"] in reading
    chat = Chat(says="No priming [1].", whole=f"#{ids['rep']}", points=["No priming was found (-3%)."])
    events = run(s, chat, "give me a summary of the replication")
    assert [d for e in events if e.get("reading") for d, _ in e["reading"]] == [ids["rep"]]


def test_a_value_keeps_the_obligation_its_own_sentence_puts_on_it():
    shown = {1: '"Service Bulletin SB-14", page 2\nThis bulletin revises the caliper bracket bolt torque from 115 N·m to 128 N·m; the bolts are now single-use and must be replaced whenever removed. Fit the new bolts dry.'}
    out = plain.heeded("Tighten the caliper bracket bolts to 128 N·m [1].", shown)
    assert out == "Tighten the caliper bracket bolts to 128 N·m [1]. The bolts are now single-use and must be replaced whenever removed [1]."
    said = "Tighten them to 128 N·m [1]. The bolts are single-use and must be replaced whenever removed [1]."
    assert plain.heeded(said, shown) == said
    plain_page = {1: '"Manual", page 4\nThe wheel nuts take 128 N·m. Check them after 50 km.'}
    assert plain.heeded("The wheel nuts take 128 N·m [1].", plain_page) == "The wheel nuts take 128 N·m [1]."
    assert plain.heeded("The documents do not say [1].", shown) == "The documents do not say [1]."
    elsewhere = {1: '"Manual", page 4\nThe wheel nuts take 128 N·m. You must never drive with a loose wheel.'}
    assert plain.heeded("The wheel nuts take 128 N·m [1].", elsewhere) == "The wheel nuts take 128 N·m [1]."


def test_a_significance_threshold_is_not_the_first_studys_result(tmp_path):
    s, vec = Store(tmp_path / "library.db"), Vectors().texts([0])[0]
    for key, title, dated, texts in (
        ("orig", "Exudate pulses prime old carbon in loess subsoil", "2014-03-11", ["Subsoil priming is the loss of old carbon after fresh inputs; differences were tested at a significance level of 0.05.",
                                                                                 "Jars of loess subsoil were pulsed weekly.",
                                                                                 "By day 21 the cumulative soil-derived CO2 was 38% higher than in controls (P = 0.004)."]),
        ("rep", "Preregistered replication of subsoil priming", "2019-06-17", ["The replication found no evidence of subsoil priming (-3%)."]),
    ):
        doc = s.add_doc(key, tmp_path / f"{key}.pdf", title, dated=dated)
        for n, text in enumerate(texts, 1):
            s.add_page(doc, n, "text", text, "", (600, 800), 1.0, False)
            s.add_passages(doc, [(n, "text", "Results", text, [0, 0, 10, 10], vec)])
        s.finish_doc(doc, len(texts), "done", "")
    sources = answer.Sources(s)
    orig = s.db.execute("SELECT id FROM docs WHERE title LIKE 'Exudate%'").fetchone()[0]
    quotes = [(sources.number(orig, 1), "Subsoil priming is the loss of old carbon after fresh inputs; differences were tested at a significance level of 0.05.", "passage"),
              (sources.number(orig, 2), "Jars of loess subsoil were pulsed weekly.", "passage")]
    seen = {(False, q[1]) for q in quotes}
    out = plain.earliest_source(s, Vectors(), "priming subsoil", True, sources, quotes, seen)
    assert any("38% higher" in t for _, t, _ in out[2:])
    assert plain.resulted("38% higher (P = 0.004)") and not plain.resulted("with P < 0.05 taken as significant")


def test_a_label_named_by_the_maps_own_document_leads_after_a_bare_denial():
    from types import SimpleNamespace
    sources = SimpleNamespace(pages=[("survey", 1), ("survey", 5), ("paper", 3)])
    text = ('Your documents do not provide a specific label for the mill on the plat map.\nAlso in your documents:\n'
            '- "Survey and Plat of the Town" (13 Jun 1926): The text refers to it as Mill No. 2 [1].\n- "The Weekly Sentinel" (5 Oct 1923): It is called Cortwen Mill [3].')
    got = plain.also_label("what's the mill labelled as on the plat map", text, sources, {2})
    assert got.startswith('The text names it "Mill No. 2" [1], but the app found no label for the mill on the map itself [2].')
    assert '\n\nThe text ("Survey and Plat of the Town" (13 Jun 1926)): The text refers to it as Mill No. 2 [1].' in got
    assert plain.prose_label("what's the mill labelled as on the plat map", got, [(1, "Bench mark on the door sill.", "passage")]) == got
    other = plain.also_label("what's the bridge labelled as on the plat map", text, sources, {2})
    assert other.startswith("The app found no label for the bridge on the map itself [2].") and "What the text says, not the map" in other
    assert got.endswith("Cortwen Mill [3].") and plain.DENIAL.search(plain.parts(got)[0]) is None
    assert plain.also_label("what's the mill labelled as on the plat map", text, sources, set()) == text
    assert plain.also_label("what's the mill labelled as on the plat map", text.replace("[1]", "[3]"), sources, {2}) == text.replace("[1]", "[3]")
    assert plain.also_label("who owned the mill", text, sources, {2}) == text


def test_a_clock_fits_when_a_page_beside_its_picture_holds_the_asked_words(tmp_path):
    s = Store(tmp_path / "library.db")
    sources = answer.Sources(s)
    book = s.add_doc("book", tmp_path / "book.pdf", "The Errand")
    other = s.add_doc("other", tmp_path / "other.pdf", "Upstairs")
    s.add_page(book, 15, "text", "The lighthouse stood above the harbour.", "", (600, 800), 1.0, False)
    s.add_page(book, 16, "text", "x", "", (600, 800), 1.0, False)
    s.add_page(other, 1, "text", "A kitchen.", "", (600, 800), 1.0, False)
    for doc, page in ((other, 1), (book, 16)):
        sources.number(doc, page)
    quotes = [(1, "A kitchen.\nClose-up clock reading: 3:53", "picture"), (2, "A room with a stove.\nClose-up clock reading: 4:10", "picture")]
    got = plain.clock_time("time on the clock in the lighthouse", "Your documents don't say this.", quotes, sources)
    assert got.startswith("The clock in this picture seems to show 4:10 (read from the picture, not from any text) [2].") and "[1]" in got


def test_a_must_clause_in_the_sentence_after_the_value_is_heeded():
    passage = ("Effective immediately, SB-T350-22-04 revises the front caliper bracket bolt tightening torque from 115 N·m to 128 N·m. In addition, the caliper bracket bolts"
               " are now single-use fasteners supplied with factory pre-applied threadlocker and must be replaced whenever removed during brake, hub, or front suspension service.")
    first = "The front caliper bracket bolt torque for the Korvane T350 is 128 N·m [1]."
    got = plain.heeded(first, {1: passage})
    assert got == first + " The caliper bracket bolts are now single-use fasteners supplied with factory pre-applied threadlocker and must be replaced whenever removed during brake, hub, or front suspension service [1]."
    other = passage.replace("In addition, the caliper bracket bolts", "Shop rags")
    assert plain.heeded(first, {1: other}) == first


def test_a_method_setting_is_not_a_result_and_a_share_in_a_table_is():
    assert not plain.resulted("Soil cores were taken at 30–60 cm and incubated at 15 °C with 50 g of soil per jar.")
    assert not plain.resulted("A priming effect was reported only where the difference was significant at P < 0.05.")
    assert plain.resulted("Treatment: ARE, three pulses; Priming (%): +38")
    assert plain.resulted("Respiration rose to 569 µg per g in the treated jars.")
    assert plain.resulted("The effect was 38 % over 21 days.")


def test_a_picture_answer_in_other_words_says_which_asked_words_it_lacks():
    quotes = [(1, "A blue bowl of soup with a spoon.", "picture"), (2, "Stock: 1.2 litres", "passage")]
    said = "In the illustration of a blue bowl of soup, the spoon has a light orange handle and a dark brown head [1]."
    got = plain.worded("blue pot photo what colour was the ladle", said, quotes)
    assert got == said + ' Check on the page that this is the picture you mean: its description doesn\'t use "pot" or "ladle".'
    assert plain.worded("blue bowl photo what colour was the spoon", said, quotes) == said
    assert plain.worded("blue pot photo what colour was the ladle", said, [(1, "A blue pot with a ladle.", "picture")]) == said
    assert plain.worded("blue pot photo what colour was the ladle", "It is 1.2 litres [2].", quotes) == "It is 1.2 litres [2]."


def test_a_named_claim_quotes_the_row_that_names_it_not_only_the_caption():
    from pdfrag.places import quoted
    page = ("Table 1. Theatre posters by venue and print shop\n\n| Venue | Plates | Print shop |\n|---|---|---|\n| Tidemill Hall | 21, 22 | Ferrule & Sons |\n"
            "| Quay Rooms | 23 | Larch Press |")
    claim = "The posters for Tidemill Hall were printed by Ferrule & Sons for theatre posters [5]."
    got = quoted(claim, ["Table 1. Theatre posters by venue and print shop"], page)
    assert any("Ferrule & Sons" in q for q in got), got


def test_a_year_and_a_month_name_do_not_mark_a_second_part_by_themselves():
    page = ("| Date | Type | Details | Money out | Money in | Balance |\n|---|---|---|---|---|---|\n"
            "| 14 Mar | FP | FENWRIGHT FIXINGS FF 240306 | 2,580.00 | | 115,739.17 |\n| 28 Mar | DD | MARTON & SONS | 4,080.00 | | 111,659.17 |\n\n"
            "The charge for the period 1 February to 29 February 2024 was debited on 28 March. It is included in money out above.")
    from pdfrag.places import told_by
    got = told_by("Probably: Invoice F-2291 was paid on 14 March 2024 for the amount of £2,580.00", page)
    assert len(got) == 1 and "FENWRIGHT" in got[0]


def test_a_citation_written_out_becomes_the_marker_of_its_page(tmp_path):
    s = Store(tmp_path / "library.db")
    sources = answer.Sources(s)
    tale = s.add_doc("a", tmp_path / "tale.pdf", "The Lamplighter's Errand")
    deed = s.add_doc("b", tmp_path / "deed.pdf", "Amendments No. 1 and No. 2 to the Lease")
    s.db.execute("UPDATE docs SET dated = ? WHERE id = ?", ("2021-03-04", tale))
    for doc, page in ((tale, 11), (tale, 19), (deed, 3)):
        s.add_page(doc, page, "text", "x")
        sources.number(doc, page)
    assert plain.raw_cites('The clock shows 4:10 ["The Lamplighter\'s Errand" (4 Mar 2021), 12].', sources) == "The clock shows 4:10 [1]."
    assert plain.raw_cites('It shows 4:10 [2] ["The Lamplighter\'s Errand", page 18].', sources) == "It shows 4:10 [2] [2]."
    assert plain.raw_cites('Parking is free ["Amendments No. 1 and No. 2 ..." (4 Aug 2025), 3].', sources) == "Parking is free [3]."
    assert plain.raw_cites('Parking is free [The Lamplighter\'s Errand, p. 19; "Amendments No. 1 and No. 2 to the Lease", 3].', sources) == "Parking is free [2][3]."
    assert plain.raw_cites('Rent rises ["Tenancy Rules" (1 Jan 2020), 4].', sources) == "Rent rises."
    for same in ("It is [1].", 'He said ["never"] twice.', "Use [see below] and [Note, 4].", "[link](http://x) [1, 2]."):
        assert plain.raw_cites(same, sources) == same


def test_a_claim_whose_words_stand_on_another_shown_page_of_its_document_cites_that_page(tmp_path):
    s = Store(tmp_path / "library.db")
    sources = answer.Sources(s)
    soup = s.add_doc("a", tmp_path / "soup.pdf", "Weeknight Soups")
    cat = s.add_doc("b", tmp_path / "cat.pdf", "Poster Catalogue")
    for doc, page, text in ((soup, 6, "Method: bring 1.2 litres of stock to the boil."), (soup, 5, "Ingredients: 1.2 litres of vegetable or light chicken stock, 2 leeks."),
                            (soup, 7, "Serve with bread."), (cat, 1, "Introduction. This catalogue lists posters from many shops."),
                            (cat, 11, "| Plate 14 | Brass Orchard workshop | theatre poster |")):
        s.add_page(doc, page, "text", text)
        sources.number(doc, page)
    q = "how much stock for the soup"
    assert plain.elsewhere("Use 1.2 litres of vegetable or light chicken stock [1].", sources, q) == "Use 1.2 litres of vegetable or light chicken stock [1][2]."
    assert plain.elsewhere("The plates were printed by the Brass Orchard workshop [4].", sources, "who printed the plates") == (
        "The plates were printed by the Brass Orchard workshop [5].")
    for same in ("Use 1.2 litres of stock [1].", "Use the vegetable stock [1].", "Use 1.2 litres of vegetable or light chicken stock [2].",
                 "Use vegetable or light chicken stock with bread and boil [1][4].", "No marker here at all, vegetable chicken."):
        assert plain.elsewhere(same, sources, q) == same
    assert plain.elsewhere("Use 1.2 litres of vegetable or light chicken stock [1].", sources, "vegetable or light chicken stock?") == (
        "Use 1.2 litres of vegetable or light chicken stock [1].")


def test_a_denial_that_cites_what_the_documents_say_instead_is_not_retried(store):
    class Says:
        def ask(self, messages, **kw):
            return {"answered": True, "answer": "The Property Manager shall arrange access to the meter cupboard on reasonable notice [1]."}
    sources = answer.Sources(store)
    doc = store.db.execute("SELECT id FROM docs").fetchone()[0]
    for page in (1, 2):
        sources.number(doc, page)
    quotes = [(1, "the Property Manager shall arrange access on reasonable notice", "passage"), (2, "access on the notice required by law", "passage")]
    q = "how much notice does the landlord have to give before coming in"
    scoped = "The documents do not specify a number of days, stating instead that access is on the notice required by law [2]."
    assert plain.restated(Says(), q, scoped, sources, quotes) == scoped
    facts = "The documents don't say this for 2027. Parking is $0.00 for the remainder of the Term [2]."
    assert plain.restated(Says(), q, facts, sources, quotes) == facts
    assert plain.restated(Says(), q, "Your documents don't say this.", sources, quotes).startswith("The Property Manager")


def test_an_amount_on_the_next_page_of_the_same_invoice_is_cited_there(tmp_path):
    s = Store(tmp_path / "library.db")
    sources = answer.Sources(s)
    bank = s.add_doc("a", tmp_path / "bank.pdf", "Bank statements")
    bills = s.add_doc("b", tmp_path / "bills.pdf", "Supplier invoices")
    s.add_page(bank, 4, "text", "14 Mar FENWRIGHT FIXINGS 2,580.00")
    for page, text in ((6, "Invoice K-1140 account HR-041 total 2,580.00"), (7, "Invoice F-2291 of 15 February 2024 account HR-041 order PO-0118"),
                       (8, "Order PO-0118 account HR-041 VAT 430.00 Invoice Total Due 2,580.00"), (9, "Invoice F-2584 account HR-041")):
        s.add_page(bills, page, "text", text)
    sources.number(bank, 4)
    sources.number(bills, 7)
    assert plain.runs_on("Invoice F-2291 for £2,580.00 [2] was paid on 14 March 2024 [1].", sources) == (
        "Invoice F-2291 for £2,580.00 [2][3] was paid on 14 March 2024 [1].")
    assert sources.pages[2] == (bills, 8)
    for same in ("Invoice F-2291 is dated 15 February 2024 [2].", "The invoice for £2,580.00 [2] was paid [1].", "Invoice F-2291 for £9,999.00 [2] was paid [1].",
                 "Invoice F-2291 for £2,580.00 [2][3] was paid [1]."):
        assert plain.runs_on(same, sources) == same


def test_a_scoped_denial_gives_way_only_to_the_kind_of_value_asked_for(store):
    class Says:
        def __init__(self, answer):
            self.answer = answer

        def ask(self, messages, **kw):
            return {"answered": True, "answer": self.answer}
    sources = answer.Sources(store)
    doc = store.db.execute("SELECT id FROM docs").fetchone()[0]
    for page in (1, 2):
        sources.number(doc, page)
    quotes = [(1, "14 Mar FENWRIGHT FIXINGS 2,580.00", "passage"), (2, "all Fenwright invoices agreed to the bank statements", "passage")]
    denied = "The documents do not state the date for invoice F-2291, but they confirm that all Fenwright invoices agreed to the bank statements [2]."
    paid = "Invoice F-2291 was paid on 14 March 2024 [1]."
    assert plain.restated(Says(paid), "when did we pay invoice F-2291", denied, sources, quotes) == paid
    assert plain.restated(Says("Invoice F-2291 was paid by bank transfer [1]."), "when did we pay invoice F-2291", denied, sources, quotes) == denied
    assert plain.restated(Says(paid), "who paid invoice F-2291", denied, sources, quotes) == denied


def test_a_denial_about_a_year_stands_when_the_retry_cites_no_page_naming_it(tmp_path):
    class Says:
        def ask(self, messages, **kw):
            return {"answered": True, "answer": "Parking is $0.00 for the rest of the term, so the rent in 2027 depends on when the term ends [1]."}
    s = Store(tmp_path / "library.db")
    sources = answer.Sources(s)
    doc = s.add_doc("a", tmp_path / "lease.pdf", "Lease")
    s.add_page(doc, 1, "text", "Parking is $0.00 for the remainder of the term.")
    s.add_page(doc, 2, "text", "From 1 January 2027 parking is $0.00 for the rest of the term.")
    for page in (1, 2):
        sources.number(doc, page)
    denied, q = "Your documents don't say whether the rent for parking can go up in 2027.", "can the parking rent go up in 2027"
    assert plain.restated(Says(), q, denied, sources, [(1, "Parking is $0.00", "passage")]) == denied
    sources.pages[0] = (doc, 2)
    assert plain.restated(Says(), q, denied, sources, [(1, "Parking is $0.00", "passage")]).startswith("Parking is $0.00")


def test_an_uncited_sentence_with_numbers_gets_the_one_page_that_says_it(tmp_path):
    s = Store(tmp_path / "library.db")
    sources = answer.Sources(s)
    lease = s.add_doc("a", tmp_path / "lease.pdf", "Lease")
    beasts = s.add_doc("b", tmp_path / "beasts.pdf", "Bestiary")
    for doc, page, text in ((lease, 1, "This lease of Unit 4B begins on 12 August 2024 and the rent is 1,450 a month."), (lease, 2, "Parking costs 0.00 for the remainder of the term."),
                            (beasts, 5, "Ashen Chorister: CR 1/2 creature, HP 13, AC 11"), (beasts, 9, "Brine Wight: CR 6 creature, HP 90, AC 15")):
        s.add_page(doc, page, "text", text)
        sources.number(doc, page)
    assert plain.uncited("Parking is free [2]. The lease of the unit begins on 12 August 2024.", sources) == (
        "Parking is free [2]. The lease of the unit begins on 12 August 2024 [1].")
    assert plain.uncited("The Ashen Chorister (2 Nov 2022) is a CR 1/2 creature with 13 HP and 11 AC, while the Brine Wight is a CR 6 creature with 90 HP and 15 AC.", sources) == (
        "The Ashen Chorister (2 Nov 2022) is a CR 1/2 creature with 13 HP and 11 AC [3], while the Brine Wight is a CR 6 creature with 90 HP and 15 AC [4].")
    for same in ("The lease begins on 12 August 2024 and ends in 2031.", "The lease of the unit begins on 12 August 2024 [1].", "The lease is a long one.",
                 "Your documents don't say this for 2024."):
        assert plain.uncited(same, sources) == same
    assert [t for t, _ in answer.sentences("The bench is £360 (inc. VAT) [1]. It is oak [2].")] == ["The bench is £360 (inc. VAT) [1].", "It is oak [2]."]
    assert plain.raw_cites("Carbon was higher at day 21 [2, 11 Mar 2014].", sources) == "Carbon was higher at day 21 [2]."


def test_an_also_line_with_a_new_number_for_the_question_stays():
    text = ('The chairs are sold in pairs [2].\n\nAlso in your documents:\n- "Spring Collection 2024" (1 Feb 2024): Delivery is £35 per order [2].\n'
            '- "Spring Collection 2024" (1 Feb 2024): The chairs come in pairs [2].\n- "Spring Collection 2024" (1 Feb 2024): The chairs were first made in 2019 [2].\n'
            '- "Spring Collection 2024" (1 Feb 2024): Cushions weigh 900 g [2].')
    assert plain.repeated(text, "two chairs delivered total cost") == (
        'The chairs are sold in pairs [2].\n\nAlso in your documents:\n- "Spring Collection 2024" (1 Feb 2024): Delivery is £35 per order [2].')
    told = text.replace('sold in pairs', 'sold at £275')
    assert plain.repeated(told, "two chairs delivered total cost") == (
        'The chairs are sold at £275 [2].\n\nAlso in your documents:\n- "Spring Collection 2024" (1 Feb 2024): Delivery is £35 per order [2].')


def test_a_marker_moves_to_the_page_the_sentence_names_when_that_page_says_it(tmp_path):
    s = Store(tmp_path / "library.db")
    sources = answer.Sources(s)
    doc = s.add_doc("a", tmp_path / "plot.pdf", "Planting Notes")
    s.add_page(doc, 2, "text", "Beans and peas go in after the frost.")
    s.add_page(doc, 3, "text", "Ruth makes a courgette loaf from the glut.")
    sources.number(doc, 2)
    assert plain.own_page("Ruth's courgette loaf is on page 3 [1].", sources) == "Ruth's courgette loaf is on page 3 [2]."
    assert sources.pages[1] == (doc, 3)
    assert plain.own_page("Beans and peas are on page 3 [1].", sources) == "Beans and peas are on page 2 [1]."


def test_a_line_with_another_number_for_the_asked_thing_or_the_asked_item_must_stay():
    first = "The mill ran fourteen looms after it reopened [1]."
    assert plain.must_stay("how many looms did the mill have", first, '- "Letters" (3 Mar 1921): Greta counted eleven looms, two of them idle [4].')
    assert not plain.must_stay("how many looms did the mill have", first, '- "Letters" (3 Mar 1921): The mill ran 14 looms [4].')
    assert not plain.must_stay("how many looms did the mill have", first, '- "Letters" (3 Mar 1921): The dye house had 9 vats [4].')
    assert plain.must_stay("who holds the deposit for unit 4", "Unit 4B's deposit is held by Harrowgate [1].", '- "Commercial Lease": The deposit for Unit 4 is held by Kelderby Estates [2].')
    assert plain.must_stay("height at 8am low water 6am", "It rises 3/12 of the range [1].", '- "Past Papers": At 08:00 the height is 1.7 m [3].')
    assert not plain.must_stay("rent in May 2024", "The rent is 900 [1].", '- "Lease": The term starts in May 2024 [2].')


def test_a_claim_cites_the_shown_page_that_holds_the_most_of_it(tmp_path):
    s = Store(tmp_path / "library.db")
    sources = answer.Sources(s)
    doc = s.add_doc("a", tmp_path / "posters.pdf", "Paper Weather")
    for page, text in ((1, "A printers' index follows the plates."), (4, "Brass Orchard summer concert"), (11, "Tidemill Press, workshop for the Brass Orchard plates")):
        s.add_page(doc, page, "text", text)
        sources.number(doc, page)
    assert plain.elsewhere("Tidemill Press is the workshop for the Brass Orchard plates [1].", sources, "who printed the hall posters") == (
        "Tidemill Press is the workshop for the Brass Orchard plates [3].")


def test_a_condition_of_a_clause_is_not_given_as_what_the_party_owes(monkeypatch):
    class One:
        pages = [(1, 5)]
    page = "### 9.3 Access\n\nThe Tenant shall give the Landlord access to the Premises for repair on the notice required by law. The Tenant shall pay the rent on the first."
    monkeypatch.setattr(plain, "page_text", lambda sources, doc, number: page)
    said = "No number of days is given, only that the Tenant must provide the notice required by law for repair [1]."
    assert plain.duty(said, One()) == "No number of days is given, only that the Tenant shall give the Landlord access to the Premises for repair on the notice required by law [1]."
    right = "The Tenant must pay the rent on the first [1]."
    assert plain.duty(right, One()) == right
    clause = "The Tenant shall give the Landlord access to the Premises for repair on the notice required by law"
    long = "The Tenant must provide the notice required by law for inspection, measurement, and repair of the whole of the unit and all of its fittings, though the Landlord may enter without prior notice in an emergency to the extent permitted by law [1]."
    assert plain.duty(long, One()) == clause + ", though the Landlord may enter without prior notice in an emergency to the extent permitted by law [1]."
    endless = "The Tenant must provide the notice required by law for " + "each and every room, " * 20 + "always [1]."
    assert plain.duty(endless, One()) == endless


def test_of_several_markers_the_page_that_holds_the_claims_figures_comes_first(monkeypatch):
    class Two:
        pages = [(1, 1), (1, 11), (2, 4)]
    held = {1: "A printers' index follows the plates.", 11: "Brass Orchard | Tidemill Press, Tidemill", 4: "The estimate was −3% (not significant)."}
    monkeypatch.setattr(plain, "page_text", lambda sources, doc, number: held[number])
    assert plain.shown_first('- "Paper Weather" (5 Nov 2022): the Brass Orchard plates are by Tidemill Press [1][2].', Two()).endswith("Press [2][1].")
    assert plain.shown_first("The replication gives -3% [1][3].", Two()) == "The replication gives -3% [3][1]."
    for same in ("The replication gives -3% [3][1].", "Plates are listed [1][2].", "The replication gives -4% [1][3]."):
        assert plain.shown_first(same, Two()) == same


def small_library(tmp_path, docs):
    vec = Vectors().texts([0])[0]
    s = Store(tmp_path / "library.db")
    for title, dated, texts in docs:
        doc = s.add_doc(title, tmp_path / f"{title}.pdf", title, dated=dated)
        for n, text in enumerate(texts, 1):
            s.add_page(doc, n, "text", text, "", (600, 800), 1.0, False)
            s.add_passages(doc, [(n, "text", "", text, [0, 0, 10, 10], vec)])
        s.finish_doc(doc, len(texts), "done", "")
    return answer.Sources(s)


def test_a_document_that_is_still_being_read_is_not_named_as_left_out(tmp_path):
    db = small_library(tmp_path, [("Soup book", "", ["Red lentil soup."]), ("Boiler manual", "", ["The boiler valve."]), ("Lease", "", ["Rent."])]).store
    db.db.execute("UPDATE docs SET read = 0 WHERE title != 'Soup book'")
    db.db.execute("UPDATE docs SET status = 'working' WHERE title = 'Boiler manual'")
    hits = [{"title": "Soup book", "score": -9.0}]
    assert "Boiler manual" not in plain.left_out(db, Vectors(), ["boiler manual valve"], True, hits)
    db.db.execute("UPDATE docs SET status = 'done'")
    assert "Boiler manual" in plain.left_out(db, Vectors(), ["boiler manual valve"], True, hits)


def test_the_page_beside_the_cited_one_that_holds_the_claims_phrase_is_cited_too(tmp_path):
    sources = small_library(tmp_path, [("The Painted Table", "2020-01-01", ["Red lentil soup: 1.2 litres vegetable or light chicken stock, 1 onion.",
                                                                          "Pour in the 1.2 litres of stock. Serve with vegetable crisps or light bread."])])
    one = sources.number(1, 2)
    text = f"Red lentil soup needs 1.2 litres of vegetable or light chicken stock [{one}]."
    got = plain.next_page(text, sources, "red lentil soup how much stock")
    assert got.endswith("[1][2].") and sources.pages == [(1, 2), (1, 1)]
    same = "Pour in the 1.2 litres of stock and serve [1]."
    assert plain.next_page(same, sources, "how do I finish the soup") == same


def test_the_original_study_that_was_given_but_not_cited_speaks_for_itself(tmp_path):
    import types
    sources = small_library(tmp_path, [("Exudate pulses", "2014-03-12", ["Exudate pulses raised subsoil carbon loss by 38% over the control."]),
                                       ("A replication", "2019-05-01", ["The replication estimate was -3% and not significant."])])
    old, new = sources.number(1, 1), sources.number(2, 1)
    quotes = [(new, "The replication estimate was -3% and not significant.", "passage"), (old, "Exudate pulses raised subsoil carbon loss by 38% over the control.", "passage")]
    text = f"The replication found -3% [{new}], unlike the first study [{new}]."
    says = lambda t: types.SimpleNamespace(ask=lambda *a, **k: {"found": True, "says": t})
    got = plain.own_account(says("Subsoil carbon loss rose by 38%."), "how does it compare with the first study", text, sources, quotes, 1)
    assert got == text + f' "Exudate pulses" (12 Mar 2014) itself: Subsoil carbon loss rose by 38% [{old}].'
    assert plain.own_account(says("Subsoil carbon loss rose by 45%."), "q", text, sources, quotes, 1) == text
    cites_it = text + f" It gave 38% [{old}]."
    assert plain.own_account(says("Subsoil carbon loss rose by 38%."), "q", cites_it, sources, quotes, 1) == cites_it


def _library(tmp_path, *docs):
    s = Store(tmp_path / "library.db")
    sources = answer.Sources(s)
    for k, (title, dated, pages) in enumerate(docs):
        doc = s.add_doc(f"sha{k}", tmp_path / f"{k}.pdf", title, dated=dated)
        for n, said in enumerate(pages, 1):
            s.add_page(doc, n, "text", said)
            sources.number(doc, n)
    return sources


def test_who_gets_the_notice_is_not_turned_round_when_the_receiver_stands_before_with(tmp_path):
    clause = "The Tenant shall give the Landlord access to the Premises for repair on the notice required by law."
    sources = _library(tmp_path, ("Lease", "2024-08-12", [clause + " In an emergency the Landlord may enter without prior notice."]))
    said = "The Tenant must provide the Landlord with the notice required by law for repair, though the Landlord may enter without notice in an emergency [1]."
    assert plain.duty(said, sources) == clause.rstrip(".") + ", though the Landlord may enter without notice in an emergency [1]."
    fair = _library(tmp_path / "b", ("Lease", "2024-08-12", ["The Tenant shall provide the Landlord with the notice required by law for repair."]))
    assert plain.duty(said, fair) == said


def test_an_address_that_a_cited_page_calls_closed_is_said_to_be_closed(tmp_path):
    sources = _library(tmp_path, ("Instructions 2026", "2026-10-01", ["Send returns to PO Box 77. Our old address at PO Box 410 closed on 30 June 2026. Check the envelope."]),
                       ("Notes 2025", "2025-09-15", ["Returns shall be dispatched to PO Box 410, Calder Quay."]))
    said = "Send returns to PO Box 77 [1]. For 2025, send them to PO Box 410 [2].\n\nAlso in your documents:\n- Permit Papers: Use the back of the form [2]."
    assert plain.ended(said, sources) == said.replace("PO Box 410 [2].", "PO Box 410 [2]. PO Box 410 closed on 30 June 2026 [1].")
    listed = "- For 2026: PO Box 77 [1]\n- For 2025: PO Box 410 [2]"
    assert plain.ended(listed, sources) == listed + "\n\nPO Box 410 closed on 30 June 2026 [1]."
    for right in ("Send returns to PO Box 77 [1].", "Send returns to PO Box 77, as PO Box 410 has closed [1].", "For 2025, send them to PO Box 410 [2].",
                  "- Address: PO Box 77 [1] (formerly PO Box 410 [2])"):
        assert plain.ended(right, sources) == right


def test_a_line_from_the_page_the_answer_cites_is_part_of_the_answer():
    first = "When you move house, refit the bolts first [9]."
    line = "- Washing Machine: User Manual (30 Jun 2022): remove all 4 bolts before first use [9]."
    other = '- "Moving House" (1 May 2023): Hire a van [3].'
    assert plain.same_page(f"{first}\n\nAlso in your documents:\n{line}") == f"{first} Remove all 4 bolts before first use [9]."
    assert plain.same_page(f"{first}\n\nAlso in your documents:\n{line}\n{other}") == f"{first} Remove all 4 bolts before first use [9].\n\nAlso in your documents:\n{other}"
    assert plain.same_page(f"{first}\n\nAlso in your documents:\n{other}") == f"{first}\n\nAlso in your documents:\n{other}"
    denial = f"Your documents don't say this [9].\n\nAlso in your documents:\n{line}"
    assert plain.same_page(denial) == denial


def test_an_answer_about_another_thing_of_a_like_name_is_a_denial(tmp_path):
    sources = _library(tmp_path, ("Bestiary", "2022-02-08", ["The Sedge Widow is a hag of the fens. CR 5."]),
                       ("Crypts", "2022-11-02", ["The Widow of the Soundings: Take Below sinks a creature.", "The Widow of the Soundings hates the Sedge Widow."]))
    said = "The Widow of the Soundings can sink a creature [2]."
    out = plain.something_else("sedge widow lair actions", said, sources)
    assert out == "Your documents don't say this for the Sedge Widow: what was found is about the Widow of the Soundings." and plain.DENIAL.search(out)
    for question, right in (("sedge widow lair actions", "The Sedge Widow has CR 5 [1]."), ("sedge widow lair actions", said.replace("[2]", "[3]")),
                            ("marsh widow lair actions", said), ("widow lair actions", said),
                            ("sedge widow lair actions", said + '\n\nAlso in your documents:\n- "Bestiary" (8 Feb 2022): The Sedge Widow has CR 5 [1].')):
        assert plain.something_else(question, right, sources) == right


def test_a_date_goes_from_a_number_that_does_not_stand_beside_it(tmp_path):
    head = "## Account statement\nAccount number: {}\nStatement date: {}\n"
    sources = _library(tmp_path, ("Statements 2024", "2024-01-03", [head.format(60441827, "31 July 2024"), head.format(60441827, "31 August 2024"),
                                                                 head.format(60441827, "30 September 2024"), "18 Sep payment\n" + head.format(31680427, "31 October 2024")]))
    assert len(sources.issued(sources.pages[0][0])) == 4
    said = "Account 31680427 (31 Oct 2024, 30 Sep 2024) and account 60441827 (31 Aug 2024, 30 Sep 2024) [1][2][3][4]."
    assert plain.misdated(said, sources) == "Account 31680427 (31 Oct 2024) and account 60441827 (31 Aug 2024, 30 Sep 2024) [1][2][3][4]."
    right = "Account 31680427 (31 Oct 2024, 30 Nov 2024) and account 60441827 (31 Aug 2024, 30 Sep 2024) [1][2][3][4]."
    assert plain.misdated(right, sources) == right


def test_two_documents_that_give_another_amount_for_one_step_are_said_to_differ(tmp_path):
    sources = _library(tmp_path, ("Ward Formulary", "2025-11-10", ["10 mL NaCl 0.9% slow push"]), ("Fever Guideline", "2025-09-22", ["Flush: 20 mL NaCl 0.9%"]))
    said = "A 10 mL NaCl 0.9% slow push is given before and after [1], while a 20 mL NaCl 0.9% flush is given afterwards [2]."
    out = plain.two_values("how to flush", said, sources)
    assert out == said + ' Your documents differ on this: "Ward Formulary" (10 Nov 2025) gives 10 mL [1], "Fever Guideline" (22 Sep 2025) gives 20 mL [2]. Check which one applies to you.'
    for question, right in (("how to flush", out), ("compare the two flushes", said), ("how to flush", said.replace("20 mL", "10 mL")), ("how to flush", said.replace("[2]", "[1]")),
                            ("wolf and bear weight", "The wolf weighs 40 kg when grown [1], while the bear weighs 300 kg in autumn [2].")):
        assert plain.two_values(question, right, sources) == right


def test_single_steps_can_be_left_out_and_none_is_by_default(store, monkeypatch):
    chat = Chat()
    run(store, chat)
    n = re.search(r'\[(\d+)\] \\"Handbook\\"[^\\]*, page 1', chat.final)[1]
    first = f"The bins live in the shared store, as figure 4 shows [{n}]."
    says = f"Answer: {first}\n\nAlso in your documents:\n- \"Handbook\": The bins are shared [{n}]."
    full = run(store, Chat(says))[-1]["done"]
    assert plain.SKIP == set() and [name for name, _ in full["steps"]] == ["repeated", "empty_also"]
    assert full["text"] == "The bins live in the shared store, as figure 4 shows [1]."
    monkeypatch.setattr(plain, "SKIP", {"repeated"})
    assert run(store, Chat(says))[-1]["done"]["text"] == "The bins live in the shared store, as figure 4 shows [1]. The bins are shared [1]."
    monkeypatch.setattr(plain, "SKIP", {"repeated", "same_page"})
    assert run(store, Chat(says))[-1]["done"]["text"] == 'The bins live in the shared store, as figure 4 shows [1].\n\nAlso in your documents:\n- "Handbook": The bins are shared [1].'
    monkeypatch.setattr(plain, "SKIP", set(plain.STEPS))
    assert run(store, Chat(says))[-1]["done"]["steps"] == []


def test_the_steps_to_leave_out_come_from_the_environment_and_must_exist():
    import ast
    import inspect
    import os
    import subprocess
    import sys
    show = [sys.executable, "-c", "from pdfrag import plain; print(sorted(plain.SKIP))"]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    assert subprocess.run(show, env=env | {"PDFRAG_SKIP": " same_page, duty,"}, capture_output=True, text=True, timeout=60).stdout == "['duty', 'same_page']\n"
    wrong = subprocess.run(show, env=env | {"PDFRAG_SKIP": "dutty"}, capture_output=True, text=True, timeout=60)
    assert wrong.returncode and "no step is called dutty" in wrong.stderr
    calls = [c for c in ast.walk(ast.parse(inspect.getsource(plain.written))) if isinstance(c, ast.Call) and getattr(c.func, "id", "") == "step"]
    named = [k.arg for c in sorted(calls, key=lambda c: c.lineno) for k in c.keywords]
    assert ["by_year", *named, "flagged", "prune_clusters", "also_dated", "note_marks", "not_searched"] == list(plain.STEPS)


def test_the_mark_of_a_note_is_not_part_of_the_number_in_an_answer(tmp_path):
    for given, shown in (("The pit produced 410 ¹ thousand tonnes [1].", "The pit produced 410 thousand tonnes [1]."), ("It ran for 14 ⁴ weeks and employed 86 ¹,².", "It ran for 14 weeks and employed 86."),
                         ("The tanks held 10⁶ cells and 3.2 × 10^-4 per second.",) * 2, ("The board is 6 ¹/2 inches and 12 m² [1].",) * 2, ("The rock had 5 ¹³C atoms.",) * 2):
        assert plain.note_marks(given) == shown
    store = small_library(tmp_path, [("Quarries", "2024-01-01", ["The Northgate pit produced 410 ¹ thousand tonnes of stone in 2024."])]).store
    assert run(store, Chat("Answer: The Northgate pit produced 410 ¹ thousand tonnes in 2024 [1]."), "How much did the Northgate pit produce?")[-1]["done"]["text"] == (
        "The Northgate pit produced 410 thousand tonnes in 2024 [1].")


def test_a_title_a_holiday_or_a_street_is_not_another_person():
    minutes = ["It was proposed by Councillor Hayes, and seconded by Councillor Okoro, that the playground be resurfaced. In the end Hayes thanked Robert.",
               "Present: Councillor Robert Hayes (Chair). A letter from Hayes was read."]
    leaflet = ["The museum is closed on Christmas Day and the day after it. The cafe is closed on New Year's Day."]
    court = ["Your hearing before Judge Moreno is on 4 May."]
    streets = ["Permit holders of Bridge Street use the car park in Market Street."]
    for question, said, passages in (("What did Robert Hayes propose about the playground?", "Councillor Hayes proposed that the playground be resurfaced [1].", minutes),
                                     ("What did Robert Hayes propose about the playground?", "Councillor Hayes proposed that the playground be resurfaced [1].", minutes[:1]),
                                     ("Is the museum open on Boxing Day?", "No, the museum is closed on Christmas Day and the day after it [1].", leaflet),
                                     ("When is my hearing with Elena Moreno?", "Your hearing before Judge Moreno is on 4 May [1].", court),
                                     ("Where do Bridge Street permit holders park?", "They use the car park in Market Street [1].", streets)):
        assert plain.someone_else(question, said, passages) == said
    family = ["The house went to Robert. Later on Hayes sold it, and his sister, Margaret, moved out."]
    assert plain.someone_else("When was Robert Hayes born?", "Margaret Hayes was born in 1921 [1].", family) == (
        "Your documents don't say this for Robert Hayes: what was found is about Margaret Hayes, another person.")


def test_a_second_fact_from_the_answers_page_stays_and_a_repeat_goes(tmp_path):
    def left(first, line, question):
        return plain.repeated(f"{first}\n\nAlso in your documents:\n{line}", question) != f"{first}\n\nAlso in your documents:"
    excess = "What is the excess on my home insurance?"
    assert left("The standard excess for each claim is £250 [1].", "- Home Insurance Policy: for escape of water the excess is £1,000 [1].", excess)
    assert left("She has a day rate of £320 [3].", '- "Selected Work" (10 Jun 2025): The day rate is £380 from 1 July 2025 [3].', "flat fee for a book cover")
    assert left("You have thirty (30) days to fix a default after written notice [1].",
                '- "Shop Lease" (15 Feb 2024): A default that cannot reasonably be cured in those days is no breach, provided the Tenant pursues it continuously [1].', "how many days do i get to fix a default")
    assert not left("The standard excess for each claim is £250 [1].", "- Home Insurance Policy: the excess is £250 for each claim [1].", excess)
    assert not left("The density is 1025 kg per m³ [1].", "- Data Sheet: the density is roughly 1,025 kg per m³ [1].", "seawater density")
    assert not left("The rotor has a minimum thickness of 24.0 mm [1].", '- "Repair Guide" (2 Aug 2021): The parking cable has 5 clips [1].', "rotor minimum thickness")
    assert not left("Replace the front pads below 3.0 mm at the thinnest point [1].", '- "Repair Guide" (2 Aug 2021): The front rotor has a minimum thickness of 24.0 mm [1].', "front pad min mm")
    assert not left("The rotor has a minimum thickness of 24.0 mm [1].", '- "Repair Guide" (2 Aug 2021): A technical diagram shows a thickness of 10 mm at the top of the rotor [1].', "rotor min thickness")
    assert not left("The trough result was 7.4 mg/L [1].", '- "Pathology Reports" (17 Feb 2026): Figure 1 shows a peak of 14.2 mg/L and a target trough of 2.0 mg/L [1].', "day 3 trough")
    assert not left("The average number of persons employed in 2024 was 52 [1].", '- "Annual Report" (22 Apr 2025): The average number of persons employed in 2023 was 48 [1].', "average number employed 2024")
    assert left("The average number of persons employed was 52 [1].", '- "Annual Report" (22 Apr 2025): The average number of persons employed in 2023 was 48 [1].', "average number employed")
    asked = "Is it right that I can carry over 10 days of holiday?"
    denial = ("Your documents do not say that you can carry over 10 days [1].\n\nAlso in your documents:\n"
              "- Employment Contract: you may carry over up to 5 days, but only until 31 March [1].")
    assert plain.repeated(denial, asked) == denial
    s = small_library(tmp_path, [("Home Insurance Policy", "2024-01-01", ["The standard excess for each claim is £250. For escape of water the excess is £1,000."])]).store
    says = "The standard excess for each claim is £250 [1].\n\nAlso in your documents:\n- Home Insurance Policy (1 Jan 2024): for escape of water the excess is £1,000 [1]."
    assert run(s, Chat(f"Answer: {says}"), excess)[-1]["done"]["text"] == "The standard excess for each claim is £250 [1]. For escape of water the excess is £1,000 [1]."


def test_an_address_that_the_question_is_about_too_stays(tmp_path):
    sources = small_library(tmp_path, [("Lease 12 Oak Street", "", ["Rent $1,200."]), ("Lease 48 Elm Road", "", ["Rent $1,850."]), ("Boat Mooring Contract 7 Quay Lane", "", ["Fee $90."])])
    for doc in (1, 2, 3):
        sources.number(doc, 1)
    said = "The rent for 12 Oak Street is $1,200 per month [1]. The rent for 48 Elm Road is $1,850 per month [2]."
    question = "What is the rent for the Oak Street and the Elm Road apartments?"
    both = "The rent for 12 Oak Street is $1,200 {Lease 12 Oak Street|1}. The rent for 48 Elm Road is $1,850 {Lease 48 Elm Road|1}."
    assert run(sources.store, Writes(both), question)[-1]["done"]["text"] == (
        'The rent for 12 Oak Street is $1,200 ("Lease 12 Oak Street") [1]. The rent for 48 Elm Road is $1,850 ("Lease 48 Elm Road") [2].')
    listed = "Oak Street repairs take 14 days [1].\n\nAlso in your documents:\n- Lease 48 Elm Road: repairs take 30 days [2]."
    for question in ("What is the rent for the Oak Street and the Elm Road apartments?", "Compare the rent of my leases", "What do I pay for each apartment?", "and on elm road?"):
        assert plain.other_address(said, sources, question) == said
    for question in ("Which landlord repairs faster?", "who's faster on repairs, flat landlord or shop landlord"):
        assert plain.other_address(listed, sources, question) == listed
    assert plain.other_address(listed, sources, "which day is the rent due") == "Oak Street repairs take 14 days [1]."
    assert plain.other_address(said, sources, "What is the rent for Oak Street?") == "The rent for 12 Oak Street is $1,200 per month [1]."
    assert plain.other_address(said, sources, "Is there a road tax in the rent?") == "The rent for 12 Oak Street is $1,200 per month [1]."
    boat = "The rent is $1,200 [1]. The mooring costs $90 [3]."
    assert plain.other_address(boat, sources, "What do my flat and my mooring cost?") == boat


def test_a_follow_up_keeps_the_year_and_the_former_edition_of_the_question_before_it(tmp_path):
    guides = small_library(tmp_path, [(f"Council Tax Guide {y}", f"{y}-02-01", [f"The first instalment is due on {d} April {y}."]) for y, d in ((2024, 8), (2025, 14))])
    earlier = "FROM DOCUMENTS FOR AN EARLIER YEAR"
    def prompt(question, *before):
        chat = Writes("It was due on 8 April 2024 {Council Tax Guide 2024|1}.")
        run(guides.store, chat, question, [(q, "x") for q in before])
        return chat.final
    follow = "And when was the first instalment due?"
    assert earlier in prompt(follow) and earlier in prompt(follow, "What is the single person discount on council tax?")
    assert earlier not in prompt(follow, "What was the single person discount on council tax in 2024?")
    assert earlier not in prompt("And the second instalment?", "What was the council tax discount in 2024?", follow)
    assert plain.in_time("And in 2025?", [("The discount in 2024?", "")]) == "And in 2025?"

    class Editions:
        pages, old = [(1, 1), (2, 1)], {1: (2, True)}
    quotes = [(1, "a", "text"), (2, "b", "text")]
    assert plain.apart(quotes, Editions(), plain.in_time("and the fee?", [("What did the former edition say on noise?", "")])) == (quotes, [])
    assert plain.apart(quotes, Editions(), plain.in_time("and the fee?", [("What does it say on noise?", "")])) == (quotes[1:], quotes[:1])


def test_a_right_duty_is_not_swapped_for_another_sentence_about_the_same_party(tmp_path):
    clause = "The Tenant shall give the Landlord access for repair on the notice required by law."
    two = _library(tmp_path, ("Lease", "2024-08-12", [clause + " The Landlord shall give the notice required by law."]))
    assert plain.duty("The Tenant must provide the notice required by law for repair [1].", two) == clause.rstrip(".") + " [1]."
    for said, page in (("The seller must provide a receipt within 7 days of the sale [1].", "A receipt must be issued within 7 days of the sale. The seller will not accept returns without a receipt."),
                       ("The Tenant must pay the deposit within 7 days [1].", "The deposit falls due 7 days after signing. The Tenant will not be given keys without the deposit."),
                       ("The Tenant must pay the deposit within 7 days [1].", "The deposit falls due 7 days after signing. The Tenant will get the keys on the deposit."),
                       ("The Traveller must provide a passport copy before departure [1].",
                        "The Traveller must provide a passport copy before departure. The Traveller will get the tickets with a passport copy before departure.")):
        assert plain.duty(said, _library(tmp_path / said[4:8] / str(len(page)), ("Terms", "2024-08-12", [page]))) == said


def test_a_year_that_stands_elsewhere_in_the_cited_document_is_not_denied(tmp_path):
    store = small_library(tmp_path, [("Home Insurance Policy", "", ["Period of insurance: 1 January 2024 to 31 December 2024.", "The standard excess for each claim is £250."]),
                                     ("Season Ticket Terms", "2025-06-20", ["Season 2025/26", "A junior ticket costs £95."]),
                                     ("Village Bus Timetable", "", ["September 2025 to July 2026", "The last bus leaves the square at 22:40."])]).store
    for question, said in (("What is the excess on my home insurance for 2024?", "The standard excess for each claim is £250 {Home Insurance Policy|2}."),
                           ("How much is a junior season ticket for 2026?", "A junior ticket costs £95 {Season Ticket Terms|2}."),
                           ("When does the last bus go in 2026?", "The last bus leaves the square at 22:40 {Village Bus Timetable|2}.")):
        assert run(store, Writes(said), question)[-1]["done"]["text"] == re.sub(r"\{.*\}", "[1]", said)
    late = run(store, Writes("The last bus leaves the square at 22:40 {Village Bus Timetable|2}."), "When does the last bus go in 2028?")[-1]["done"]["text"]
    assert late == "Your documents don't settle this for 2028: none of them names that year. The last bus leaves the square at 22:40 [1]."


def test_the_number_of_a_model_or_an_amount_is_not_a_year(tmp_path):
    store = small_library(tmp_path, [("Printer Manual", "", ["Models WF-2010 and XL.", "Hold the button for 5 seconds to reset the printer."]),
                                     ("Supplier Invoices", "", ["Invoice F-2290 was paid on 3 May.", "Invoice F-2291 is open."])]).store
    reset = "Hold the button for 5 seconds {Printer Manual|2}."
    assert run(store, Writes(reset), "How do I reset the printer WF-2010?")[-1]["done"]["text"] == "Hold the button for 5 seconds [1]."
    assert run(store, Writes(reset), "How do I reset the printer WF-2055?")[-1]["done"]["text"] == "Your documents don't say this for WF-2055. Hold the button for 5 seconds [1]."
    paid = run(store, Writes("It was paid on 3 May {Supplier Invoices|1}."), "When was invoice F-2291 paid?")[-1]["done"]["text"]
    assert "Your documents don't say this for F-2291." in paid
    assert plain.years_in("reset the WF-2010") == plain.years_in("can I tow 2000 kg or borrow £2000") == []
    assert plain.years_in("fees from Jan-2024, mid-2025 and 2026-27") == ["2024", "2025", "2026"] and plain.asked_for("the mid-2025 fee") == ["2025"]


def test_two_things_with_a_value_each_are_no_conflict(tmp_path):
    sources = _library(tmp_path, ("Car Insurance Policy", "", ["You can cancel within 30 days of the start date."]), ("Pet Insurance Policy", "", ["You can cancel within 14 days of the start date."]),
                       ("Bread", "", ["Bake the loaf for 45 minutes in a hot oven."]), ("Tea Time", "", ["Bake the scones for 12 minutes in a hot oven."]),
                       ("Kettle Manual", "", ["Covered for 24 months from the date of purchase."]), ("Toaster Manual", "", ["Covered for 12 months from the date of purchase."]))
    covers = "Your pet policy can be cancelled within 14 days of the start date [2], while your car policy can be cancelled within 30 days of the start date [1]."
    for question, said in (("How long do I have to cancel my pet and car insurance?", covers),
                           ("How long does it bake?", "The loaf bakes for 45 minutes in a hot oven [3], while the scones bake for 12 minutes in a hot oven [4]."),
                           ("How long is the warranty on the kettle and the toaster?",
                            "The kettle is covered for 24 months from the date of purchase [5], whereas the toaster is covered for 12 months from the date of purchase [6].")):
        assert plain.two_values(question, said, sources) == said
    assert "Your documents differ on this" in plain.two_values("How long do I have to cancel?", covers, sources)


def test_a_number_that_the_document_spells_out_or_spaces_is_not_from_nowhere(tmp_path):
    known = ("The Customer gives ninety days' written notice, the Supplier one hundred and eighty days' and the agent forty-five days'. The term is two thousand five hundred hours."
             " Replace the belt at 120 000 km. Signed on 17 October 2023, box 12 300 mm wide.")
    said = ("It ends by notice.\n\n- The Customer gives 90 days.\n- The Supplier gives 180 days, the agent 45.\n- The term is 2,500 hours.\n- Replace the belt at 120,000 km."
            "\n- It was signed on 17/10/23.\n- Box 12 300 mm wide.")
    assert answer.grounded(said, known) == said
    for wrong in ("The Customer gives 95 days.", "The Supplier gives 280 days.", "Replace the belt at 130,000 km.", "It was signed on 17/10/22.", "It was signed on 19/10/23."):
        assert answer.grounded("It ends by notice. " + wrong, known) == "It ends by notice."
    assert answer.spelled("one hundred and eighty, twenty-one and a hundred") == {"1", "80", "180", "20", "21", "100"}
    assert answer.spelled("between thirty and sixty days") == {"30", "60"}
    chat = _Asked("")
    for right in ("The Customer must give 90 days' notice [1].", "The term is 14 weeks [1].", "It was signed on 17/10/23 [1]."):
        assert plain.computed(chat, "q", right, known + " fourteen weeks") == right
    store = small_library(tmp_path, [("Supplier Agreement", "", ["The Customer may end this agreement by giving ninety days' written notice."])]).store
    says = "The Customer must give 90 days' written notice {Supplier Agreement|1}."
    assert run(store, Writes(says), "How much notice must the customer give?")[-1]["done"]["text"] == "The Customer must give 90 days' written notice [1]."


def test_a_page_of_definitions_does_not_take_a_citation(tmp_path):
    sources = _library(tmp_path, ("Travel Insurance Policy", "", [
        "If your bags are lost, let us know within 24 hours of finding out and get a report from the airline.",
        "Policyholder means the person who bought the cover. Belongings means luggage and personal items. Insurer means Northfield Mutual. Notify means to tell in writing."]),
                       ("Rental Agreement", "", ["If something breaks, call the office the same day. We fix it at our cost.",
                                                 "Tenant means the person who rents the home. Landlord means Marlow Homes. Defect means damage to the premises. Report means to tell the landlord."]))
    for question, said in (("What do I do when an airline loses my bags?", "The policyholder has to notify the insurer promptly about missing belongings [1]."),
                           ("What do I do when an airline loses my bags?", "You must notify the insurer within 24 hours of finding out and get a report from the airline [1]."),
                           ("What do I do if something breaks?", "The tenant must report the defect to the landlord on the same day [3].")):
        assert plain.elsewhere(said, sources, question) == said


def test_a_list_for_each_document_keeps_its_lines(tmp_path):
    sources = _library(tmp_path, ("Car Manual Diesel", "", ["Engine oil 5.2 litres. Coolant 7.1 litres."]), ("Car Manual Petrol", "", ["Engine oil 4.1 litres. Coolant 6.0 litres."]))
    said = "Diesel:\n- Engine oil 5.2 litres [1]\n- Coolant 7.1 litres [1]\n\nPetrol:\n- Engine oil 4.1 litres [2]\n- Coolant 6.0 litres [2]"
    assert plain.told_apart(said, sources) == said.replace("7.1 litres", '7.1 litres ("Car Manual Diesel")').replace("6.0 litres", '6.0 litres ("Car Manual Petrol")')


def test_there_is_no_fee_with_its_page_is_an_answer(tmp_path):
    store = small_library(tmp_path, [("Gym Agreement", "", ["You may cancel at any time. There is no fee for cancelling after the first year."])]).store
    done = run(store, Writes("There is no cancellation fee after the first year {Gym Agreement|1}."), "Is there a cancellation fee after a year?")[-1]["done"]
    assert done["text"] == "There is no cancellation fee after the first year [1]." and not done["denied"]
    quotes = [(1, "There is no fee for cancelling.", "text")]
    asked = _Asked("", {"answered": True, "answer": "Cancelling is free [1]."})
    assert plain.restated(asked, "Is there a fee?", "There is no fee [1].", answer.Sources(store), quotes) == "There is no fee [1]."
    for still in ("There is no information on a fee in your documents [1].", "There is no mention of a fee [1].", "There is no exact amount given [1].", "There is no fee."):
        assert plain.denied(still)


def test_a_date_of_birth_or_retirement_is_not_the_date_of_the_page():
    said = "| Statement date: June 30, 2025 |\n| Normal retirement date | April 1, 2045 |\n| Date of birth | March 3, 2013 |\n\nLast payment\n\nMay 1, 2051\n\n## Date of birth: March 3, 2013"
    assert [when for _, when in answer.issue_dates(said)] == ["2025-06-30"]
