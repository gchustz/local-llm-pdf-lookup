"""The app, with every answer's trace (answers.log: question, search hits, prompt, raw text, result) and every request to the language model
(prompts.log) written to its home folder:  python tools/traced.py [arguments of pdfrag]

For recorded rounds on the test corpus only, so that a wrong answer can be traced to search, evidence or writer (ux-9: wrong answers had to be
searched again). The app itself never writes down what someone asks.
"""
import json
import os
import pathlib
import sys
import threading
import time

from pdfrag import __main__ as app
from pdfrag import answer, plain

LOCK = threading.Lock()


def slim(x):
    """Pictures are named by their size; the text is what matters."""
    if isinstance(x, dict):
        return {k: slim(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [slim(v) for v in x]
    return f"{x[:30]}... {len(x)} characters" if isinstance(x, str) and x.startswith("data:") else x


def note(path, how, began, given, said):
    line = json.dumps({"at": round(began, 2), "took": round(time.time() - began, 2), "how": how, "given": slim(given), "said": said}, ensure_ascii=False, default=lambda o: f"<{type(o).__name__}>")
    with LOCK, open(path, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def trace(model, path):
    """Wraps the two ways in which the app talks to a language model."""
    ask, stream = model.ask, model.stream

    def asked(self, *a, **k):
        began, said = time.time(), None
        try:
            said = ask(self, *a, **k)
            return said
        finally:
            note(path, "ask", began, [a, k], said)

    def streamed(self, *a, **k):
        began, said = time.time(), []
        try:
            for piece in stream(self, *a, **k):
                said.append(piece or "")
                yield piece
        finally:  # also when the reader stops an answer
            note(path, "stream", began, [a, k], "".join(said))

    model.ask, model.stream = asked, streamed


HIDDEN = {"prompt", "raw", "unchecked"}  # what answer() only says when it is asked for a trace; the window must not get it


def follow(module, path):
    """Wraps the answer itself: the same events reach the window, and all of them, with the trace, are written down."""
    answered = module.answer

    def answer_(store, embedder, chat, question, history=(), read_only=True, *a, **k):
        began, events, text = time.time(), [], []
        try:
            for e in answered(store, embedder, chat, question, history, read_only, *a, **{**k, "trace": True}):
                if isinstance(e, dict) and "text" in e:
                    text.append(e["text"])
                else:
                    events.append(slim(e))
                if not (isinstance(e, dict) and HIDDEN & set(e)):
                    yield e
        finally:
            note(path, "answer", began, {"question": question, "history": history, "read_only": read_only}, {"events": events, "text": "".join(text)})

    module.answer = answer_


if __name__ == "__main__":
    home = pathlib.Path(os.environ["PDFRAG_HOME"])  # always a test home, never the one of the person at this computer
    home.mkdir(parents=True, exist_ok=True)
    trace(next(c for c in vars(answer).values() if isinstance(c, type) and "stream" in vars(c) and "ask" in vars(c)), home / "prompts.log")
    follow(plain, home / "answers.log")
    sys.exit(app.main())
