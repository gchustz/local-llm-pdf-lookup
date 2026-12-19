"""The embedding model takes a limited length. A scanned letter that counts as one picture was longer, and its document lost its descriptions."""
import email.message
import urllib.error

import numpy as np
import pytest

from pdfrag import engine
from pdfrag.engine import Embedder


class Small(Embedder):
    def __init__(self, limit):
        self.limit, self.sent = limit, []

    def call(self, path, body=None, timeout=120):
        self.sent.append([len(t) for t in body["input"]])
        if max(self.sent[-1]) > self.limit:
            raise urllib.error.HTTPError(path, 500, "input is too large", email.message.Message(), None)
        return {"data": [{"index": k, "embedding": [len(t), 1.0]} for k, t in enumerate(body["input"])]}


def test_long_texts_are_cut_until_they_fit():
    e = Small(2000)
    got = e.texts([("Letters", "word " * 5000), ("Letters", "short")])
    assert got.shape == (2, 2) and np.allclose(np.linalg.norm(got, axis=1), 1)
    assert len(e.sent) <= 5 and e.sent[-1][1] == e.sent[0][1]  # the short one is never cut
    assert Small(2000).query("why " * 5000).shape == (2,)


def test_another_fault_of_the_server_is_not_hidden():
    with pytest.raises(urllib.error.HTTPError):
        Small(10).texts([("Letters", "short")])


@pytest.mark.parametrize("room", [1.2e9, 9e9])
def test_a_question_waits_while_the_search_model_changes_its_size(monkeypatch, room):
    import threading
    import time
    running, most = set(), []

    class Fake:
        def __init__(self, server, folder, small=False, log=None):
            time.sleep(0.1)
            self.small = small
            running.add(self)
            most.append(len(running))

        def query(self, q):
            assert self in running, "asked after it ended"
            return "small" if self.small else "whole"

        def close(self):
            running.discard(self)
    monkeypatch.setattr(engine, "Embedder", Fake)
    monkeypatch.setattr(engine, "free_memory", lambda server: room)
    f, got, stop, waits = engine.Finder("server", "folder"), [], threading.Event(), []

    def ask():
        while not stop.is_set():
            if f.free(0.02):
                got.append(f.query("why"))
            else:
                waits.append(1)
            time.sleep(0.001)
    t = threading.Thread(target=ask)
    t.start()
    for whole in (True, True, False):
        f.be(whole)
        time.sleep(0.02)
    stop.set()
    t.join()
    f.close()
    assert [g for k, g in enumerate(got) if not k or got[k - 1] != g] in (["small", "whole", "small"], ["whole", "small"]) and not running
    assert (max(most) == 1 and waits) if room < f.BOTH else (max(most) == 2 and not waits)  # never both at once on a full card, and no wait where there is room


def test_the_programs_that_fill_the_graphics_card_are_named():
    from pdfrag.engine import listed
    said = "8547651584\tllama-server\t\r\n5900000000\tharbor-win64\tStar Harbor\r\n1035448320\tdwm\tDesktop Window Manager\r\n243372032\tfirefox\tFirefox\r\n177651712\tfirefox\tFirefox\r\n90000000\tnotes\t\r\nnonsense\r\n"
    assert listed(said, 3, 250e6) == [("Star Harbor", 5900000000), ("Firefox", 421023744)]


def test_time_spent_paused_does_not_count_against_the_start(monkeypatch):
    """On the Mac our jobs are paused while a CI job runs; the search server then seemed not to start in time."""
    clock = iter([0, 0, 1, 2, 500, 501, 502, 503, 504])
    up = iter([False] * 7 + [True])
    monkeypatch.setattr(engine.time, "time", lambda: next(clock))
    monkeypatch.setattr(engine.time, "sleep", lambda s: None)

    def health(url, timeout):
        if not next(up):
            raise urllib.error.URLError("not yet")
    monkeypatch.setattr(engine.urllib.request, "urlopen", health)
    e = engine.Engine.__new__(engine.Engine)
    e.port, e.proc = 1, type("P", (), {"poll": lambda self: None})()
    e._wait("model", 180)  # 500 s went by, but all of it in one gap


def test_the_log_before_a_restart_is_kept(tmp_path, monkeypatch):
    """ux-7: two slow answers could not be explained, because a restart of the model had emptied its log."""
    monkeypatch.setattr(engine.Engine, "_wait", lambda *a: None)
    monkeypatch.setattr(engine.guard, "protect", lambda pid: None)
    started = []
    monkeypatch.setattr(engine.subprocess, "Popen", lambda cmd, stdout, **kw: started.append(stdout) or type("P", (), {"pid": 0})())
    log = tmp_path / "chat.log"
    for text in ("first", "second"):
        engine.Engine("server", "model", log=log)
        started[-1].write(text)
        started[-1].close()
    assert log.read_text() == "second" and (tmp_path / "chat.old.log").read_text() == "first"
