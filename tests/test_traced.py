import importlib.util
import json
import pathlib

spec = importlib.util.spec_from_file_location("traced", pathlib.Path(__file__).parent.parent / "tools" / "traced.py")
traced = importlib.util.module_from_spec(spec)
spec.loader.exec_module(traced)


def test_requests_are_written_down_and_answers_stay_the_same(tmp_path):
    class Model:
        def ask(self, messages, max_tokens=5):
            return "yes"

        def stream(self, messages, warm=0):
            yield None
            yield "Größe "
            yield "4"
    traced.trace(Model, tmp_path / "prompts.log")
    m, pic = Model(), {"role": "user", "content": [{"image_url": {"url": "data:image/png;base64," + "A" * 5000}}]}
    assert m.ask([pic], max_tokens=7) == "yes"
    assert list(m.stream([{"role": "user", "content": "how big"}], warm=1)) == [None, "Größe ", "4"]
    cut = m.stream([])
    next(cut), next(cut), cut.close()
    ask, whole, part = [json.loads(x) for x in (tmp_path / "prompts.log").read_text(encoding="utf-8").splitlines()]
    assert ask["said"] == "yes" and ask["given"][1] == {"max_tokens": 7} and len(json.dumps(ask)) < 400
    assert whole["said"] == "Größe 4" and whole["given"][0][0][0]["content"] == "how big"
    assert part["said"] == "Größe "


def test_the_app_has_a_model_to_trace():
    assert [c for c in vars(traced.answer).values() if isinstance(c, type) and "stream" in vars(c) and "ask" in vars(c)]


def test_the_window_gets_the_same_events_and_the_file_gets_all(tmp_path):
    class Plain:
        @staticmethod
        def answer(store, embedder, chat, question, history=(), read_only=True, trace=False, pack=None):
            yield {"hits": [{"title": "Lease", "page": 5}]}
            if trace:
                yield {"prompt": [{"role": "user", "content": "SOURCES"}]}
            yield {"text": "30 "}
            yield {"text": "days"}
            if trace:
                yield {"raw": "Notes: x"}
            yield {"done": {"text": "30 days"}}
    usual = list(Plain.answer(None, None, None, "how long"))
    traced.follow(Plain, tmp_path / "answers.log")
    assert list(Plain.answer(None, None, None, "how long", pack="p")) == usual
    line = json.loads((tmp_path / "answers.log").read_text(encoding="utf-8"))
    assert line["given"]["question"] == "how long" and line["said"]["text"] == "30 days"
    assert [next(iter(e)) for e in line["said"]["events"]] == ["hits", "prompt", "raw", "done"]
