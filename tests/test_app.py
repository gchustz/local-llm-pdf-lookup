import json
import urllib.error
import urllib.request

import pytest

from pdfrag.app import App, told
from pdfrag.server import Server


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.delenv("PDFRAG_MODELS", raising=False)
    monkeypatch.setenv("PDFRAG_LLAMA", str(tmp_path / "llama-server"))
    a = App(tmp_path / "home")
    yield a
    a.close()


def test_opens_without_models_and_closes_cleanly(app):
    app.start()
    s = app.state()
    assert s["docs"] == [] and not s["ready"]["search"]


def test_server_wants_its_own_name_and_token(app):
    import threading
    server = Server(app)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base, token = server.url.split("?token=")

    def get(path, **headers):
        try:
            with urllib.request.urlopen(urllib.request.Request(base + path, headers=headers)) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()
    right = {"X-Pdfrag": token}
    assert get("api/state")[0] == 403
    assert get("api/state", **{"X-Pdfrag": "wrong"})[0] == get("api/state?token=wr%C3%B6ng")[0] == 403
    assert get("api/state", Host="evil.example", **right)[0] == get("", Host="evil.example")[0] == 403
    assert get("api/state", Origin="https://evil.example", **right)[0] == 403
    code, body = get("api/state", **right)
    assert code == 200 and json.loads(body)["docs"] == []
    server.shutdown()
    server.server_close()


def test_server_mode_listens_only_on_a_tailnet_address_with_a_kept_token(app):
    from pdfrag.server import serve_address
    for bad in ("0.0.0.0", "::", "192.168.0.20", "10.0.0.2", "172.17.0.1", "8.8.8.8", "nas", "fd7a:115c:a1e0::1"):
        with pytest.raises(ValueError):
            serve_address(bad)
    assert serve_address("100.101.102.103") == "100.101.102.103" and serve_address("127.0.0.1") == "127.0.0.1"
    first = Server(app, host="127.0.0.1", names=["nas"])
    token, port = first.token, first.server_port
    assert (app.home / "server-token").stat().st_mode & 0o777 == 0o600 and f"nas:{port}" in first.names
    first.server_close()
    again = Server(app, host="127.0.0.1")
    assert again.token == token  # the bookmarked address keeps working after a restart
    again.server_close()
    assert Server(app).token != token  # the desktop app keeps a new token per launch


def test_settings_accept_only_known_values(app):
    app.choose("answers", "0")
    assert app.state()["search_only"]
    with pytest.raises(ValueError):
        app.choose("ctx", "999999")


def test_the_language_model_starts_again_on_request_unless_answers_are_off(app, monkeypatch):
    started, closed = [], []
    monkeypatch.setattr(app, "try_again", lambda: started.append(1))
    app.chat = type("Chat", (), {"close": lambda self: closed.append(1)})()
    app.restart_chat()
    assert app.chat is None and closed == [1] and started == [1]
    app.choose("answers", "0")
    started.clear()
    app.restart_chat()
    assert started == []


def test_the_window_opens_only_the_two_folders_of_the_app(app, monkeypatch):
    shown = []
    monkeypatch.setattr(app, "_show", shown.append)
    app.open_folder("home")
    assert shown == [app.home.resolve()]
    with pytest.raises(ValueError, match="not there yet"):  # nothing was downloaded
        app.open_folder("models")
    app.models.mkdir(parents=True)
    app.open_folder("models")
    assert shown[1:] == [app.models.resolve()]
    with pytest.raises(KeyError):
        app.open_folder("/etc")


def test_free_room_for_the_models_is_known_before_their_folder_exists(app):
    assert not app.models.exists() and app.where()["models_free"] > 0


def test_the_library_type_changes_without_a_restart_of_the_language_model(app):
    app.chat = chat = object()
    app.choose("pack", "ttrpg")
    assert app.state()["pack"] == app.pack.name == app.setting("pack", "generic") == "ttrpg" and app.chat is chat
    app.choose("pack", "generic")
    assert app.state()["pack"] == "generic"
    with pytest.raises(ValueError):
        app.choose("pack", "no such type")
    app.chat = None


def test_the_index_is_read_once_before_the_first_question(app, monkeypatch):
    asked = []
    monkeypatch.setattr(app, "find", lambda q, **k: asked.append(q))
    app._read_index()
    assert len(asked) == 1
    monkeypatch.setattr(app, "find", lambda q, **k: 1 / 0)
    app._read_index()  # it never stands in the way of the start


def test_settings_name_the_card_and_the_speed_of_this_computer(app, monkeypatch):
    import types

    from pdfrag import engine
    said = "Available devices:\n  CUDA0: T1000 (8192 MiB, 7000 MiB free)\n  BLAS: x (0 MiB, 0 MiB free)\n"
    monkeypatch.setattr(engine.subprocess, "run", lambda *a, **k: types.SimpleNamespace(stdout=said))
    assert engine.card_memory("llama-server") == 8192
    assert app.state()["speed"] is None  # nothing is said before there are some answers
    app.set("took", json.dumps([5] * 18 + [9, 30]))
    assert app.state()["speed"] == 9
    app.set("took", "[190, 4, 188, 193]")
    assert app.state()["speed"] == 193  # what most answers stay within, not the middle one (ux-8: "about 6 seconds" stood there and it took 9)
    app.choose("ctx", "8192")  # the times were of another setting
    assert app.state()["speed"] is None


def test_plain_words():
    assert told({"text": 3}) == "3 pages added" and told({"ocr": 1}) == "1 page added (1 scanned)"
    assert told({"text": 1}, True) == "the file was read again, 1 page"
    assert told(None) == "already in the library" and "could not be read" in told({"failed": 1})


class Proc:
    """Stands in for a model server's process."""

    def __init__(self, code=None):
        self.returncode = code

    def poll(self):
        return self.returncode

    def wait(self, _):
        if self.returncode is None:
            import subprocess
            raise subprocess.TimeoutExpired("llama-server", 0)


class Model:
    sees = False

    def __init__(self, code=None):
        self.proc = Proc(code)

    def close(self):
        pass


@pytest.fixture
def filled(app, tmp_path):
    """Two documents in a watched folder."""
    from test_ingest import Vectors, pdf
    folder = tmp_path / "books"
    folder.mkdir()
    for name in "ab":
        pdf(folder / f"{name}.pdf", f"This is document {name} with a few words on its only page.")
    app.embedder = Vectors()
    app.watch(folder)
    drain(app)
    return app, folder


def drain(app):
    """Index what is waiting, like the worker does. Returns the file names."""
    from pdfrag.ingest import ingest
    done = []
    while not app.jobs.empty():
        path = app.jobs.get()
        ingest(app.store, app.embedder, path)
        app._seen(path)
        app._unqueue(path)
        done.append(path.rsplit("/", 1)[-1])
    return done


def look(app):
    app._watch(every=0)
    return drain(app)


def test_watched_folder(filled):
    import os
    from test_ingest import pdf
    app, folder = filled
    assert look(app) == []
    pdf(folder / "c.pdf", "A third document arrives in the folder.")
    assert look(app) == ["c.pdf"] and look(app) == []
    pdf(folder / "a.pdf", "Document a now says something else entirely.")
    os.utime(folder / "a.pdf", (1, 1))
    assert look(app) == ["a.pdf"] and len(app.library()) == 3
    ids = {d["file"]: d["id"] for d in app.library()}
    app.remove([ids["b.pdf"]])
    assert look(app) == [] and (folder / "b.pdf").exists()  # removed means removed
    app.add([folder / "b.pdf"])
    assert drain(app) == ["b.pdf"]


def test_dropped_copy_goes_with_the_document_and_other_files_stay(filled):
    from test_ingest import pdf
    app, folder = filled
    (app.home / "files").mkdir()
    copy = pdf(app.home / "files" / "dropped.pdf", "This file was dropped on the window.")
    app.add([copy])
    drain(app)
    ids = [d["id"] for d in app.library()]
    assert app.cover(ids[0])[:2] == b"\xff\xd8" and len(list((app.home / "covers").iterdir())) == 1
    app.index_again(ids)
    assert copy.exists() and len(drain(app)) == 3
    app.remove([d["id"] for d in app.library()])
    assert not copy.exists() and len(list(folder.iterdir())) == 2 and app.library() == []
    assert list((app.home / "covers").iterdir()) == []


def test_a_file_that_is_there_already_is_told_at_once_and_a_moved_one_is_taken(filled):
    import pathlib, shutil
    app, folder = filled
    (app.home / "files").mkdir()
    copy = pathlib.Path(shutil.copy(folder / "a.pdf", app.home / "files" / "again.pdf"))
    drain(app)
    assert app.add([copy]) == 0 and app.jobs.empty()  # the worker may be busy with a picture: this doesn't wait for it
    assert app.log[-1]["good"] == "same" and app.log[-1]["text"].startswith("again.pdf: already in the library as") and not copy.exists()
    assert app.add([folder / "a.pdf"]) == 0 and (folder / "a.pdf").exists()
    moved = (folder / "a.pdf").rename(folder / "elsewhere.pdf")
    assert app.add([moved]) == 1 and not app.jobs.empty()


def test_language_model_that_stops_is_started_again_and_documents_are_not_blamed(filled, monkeypatch):
    app, _ = filled
    started = []
    monkeypatch.setattr(app, "try_again", lambda: started.append(1))

    def broken(*_, **more):
        raise ConnectionResetError("gone")
    monkeypatch.setattr("pdfrag.app.enrich", broken)
    monkeypatch.setattr("pdfrag.app.plain.answer", broken)
    for n in range(3):
        app.chat = Model(code=1)
        if n == 1:
            with pytest.raises(RuntimeError, match="starts again"):
                list(app.ask("anything"))
        else:
            app._enrich_one()
        assert app.chat is None
    assert len(started) == 2 and "three times" in app.trouble["why"]
    assert {d["described"] for d in app.library()} == {False}
    assert {d["pictures_wait"] for d in app.library()} == {False}
    waits = app.library()[0]["id"]
    app.store.db.execute("INSERT INTO passages(doc, page, kind, section, text, box) VALUES (?, 1, 'picture', '', '', '[1, 2, 3, 4]')", (waits,))
    assert [d["id"] for d in app.library() if d["pictures_wait"]] == [waits]
    assert app.store.db.execute("SELECT count(*) FROM docs WHERE enriched = 0").fetchone() == (2,)
    app.chat = Model()  # it runs, so the fault is the document's
    app._enrich_one()
    assert app.store.db.execute("SELECT count(*) FROM docs WHERE enriched = -1").fetchone() == (1,)


def test_full_disk_pauses_indexing_and_says_so(app, monkeypatch):
    from collections import namedtuple
    use = namedtuple("use", "total used free")
    monkeypatch.setattr("pdfrag.app.shutil.disk_usage", lambda _: use(1, 1, 10))
    monkeypatch.setattr(app.stopping, "wait", lambda _: None)
    assert app._disk_full() and app.state()["disk"]["free"] < app.state()["disk"]["need"]
    monkeypatch.setattr("pdfrag.app.shutil.disk_usage", lambda _: use(1, 1, 1e12))
    assert not app._disk_full() and app.state()["disk"] is None and app.log[-1]["good"]


def test_memory_trouble_is_told_in_plain_words(app):
    (app.home / "chat.log").write_text("ggml_backend_cuda: failed to allocate CUDA0 buffer of size 5e9")
    why, do = app._reason("chat.log", "x")
    assert "enough free memory" in why and "Close games" in do
    (app.home / "chat.log").write_text("something else")
    assert "chat.log" in app._reason("chat.log", "x")[0]


def test_waiting_files_survive_a_restart(filled):
    from test_ingest import pdf
    app, folder = filled
    pdf(folder / "c.pdf", "A third document that nobody has read yet.")
    doc = app.library()[0]
    app.index_again([doc["id"]])
    assert [w["again"] for w in app.state()["waiting"]] == [doc["title"]]  # the row keeps its name while it waits (ux-2: student)
    app.set_read([doc["id"]], False)
    app.add([folder / "c.pdf", folder / "gone.pdf"])
    again = App(app.home)
    again.start()  # without models nothing is indexed yet, but the files are there
    assert [w["file"] for w in again.state()["waiting"]] == [doc["file"], "c.pdf"]
    again.close()


def test_the_words_are_settled_when_a_round_of_waiting_removes_nothing(filled, monkeypatch):
    import time
    app, _ = filled
    doc = app.library()[0]["id"]
    app.store.replace_passage(doc, 1, "card", "", "A card.", [0, 0, 0, 0], None)
    app.store.replace_passage(doc, 1, "card", "", "Another card.", [0, 0, 0, 0], None)
    rounds, settled = [], []

    def describe():
        rounds.append(1)
        if len(rounds) == 1:
            app.store.replace_passage(doc, 1, "card", "", "A third card.", [0, 0, 0, 0], None)
    settle = app.store.settle_words
    monkeypatch.setattr(app.store, "settle_words", lambda: settled.append((len(rounds), settle())))
    monkeypatch.setattr(app, "_enrich_one", describe)
    monkeypatch.setattr(app, "missing", lambda: [])
    monkeypatch.setattr(app, "server", "llama-server")
    monkeypatch.setattr(app, "_start_chat", lambda: None)
    app.embedder.alive, app.embedder.be, app.embedder.close = lambda: True, lambda whole: None, lambda: None
    monkeypatch.setattr(app, "_start_search", lambda: True)
    app.start()
    end = time.time() + 15
    while len(settled) < 2 and time.time() < end:
        time.sleep(0.05)
    assert settled[:2] == [(2, True), (3, False)]


def test_quitting_stops_indexing_and_begins_anew_later(filled, monkeypatch):
    import threading
    import time
    app, folder = filled
    app.remove([d["id"] for d in app.library()])
    started = threading.Event()

    def slow(store, embedder, path, progress, *more):
        started.set()
        while True:
            time.sleep(0.01)
            progress(1, 2, "reading")
    monkeypatch.setattr("pdfrag.app.ingest", slow)
    monkeypatch.setattr(app, "missing", lambda: [])
    monkeypatch.setattr(app, "server", "llama-server")
    monkeypatch.setattr(app, "_start_chat", lambda: None)
    app.embedder.alive, app.embedder.be = lambda: True, lambda whole: None
    monkeypatch.setattr(app, "_start_search", lambda: True)
    app.embedder.close = lambda: None
    app.add([folder / "a.pdf"])
    app.start()
    assert started.wait(10)
    app.close()
    assert not app.worker.is_alive() and app.unfinished() == [str(folder / "a.pdf")]


def test_the_whole_search_model_runs_only_while_documents_are_added(filled, monkeypatch):
    """Both sizes beside the language model don't fit on the card. When one doesn't start, the app begins again with the small one."""
    import time
    app, folder = filled
    app.remove([d["id"] for d in app.library()])
    sizes, broken = [], [True]

    def be(whole):
        if not sizes or sizes[-1] != whole:
            sizes.append(whole)
            if whole and broken:
                broken.clear()
                app.embedder.alive = lambda: False
                raise RuntimeError("llama-server stopped with code 1")

    def begin():
        app.embedder.alive, app.embedder.be, app.embedder.close = lambda: True, be, lambda: None
        sizes.append("started")
        return True
    for name, value in {"missing": lambda: [], "server": "llama-server", "_start_chat": lambda: None, "_start_search": begin}.items():
        monkeypatch.setattr(app, name, value)
    app.add([folder])
    app.start()
    end = time.time() + 20
    while (len(app.library()) < 2 or app.jobs.qsize() or sizes[-1] is not False) and time.time() < end:
        time.sleep(0.05)
    app.close()
    assert sizes == ["started", True, "started", True, False] and {d["status"] for d in app.library()} == {"done"}


def test_a_file_that_arrives_on_a_full_disk_waits(filled, monkeypatch):
    import time
    from collections import namedtuple
    app, folder = filled
    app.remove([d["id"] for d in app.library()])
    free = [1e12]
    monkeypatch.setattr("pdfrag.app.shutil.disk_usage", lambda _: namedtuple("use", "total used free")(1e12, 0, free[0]))
    for name, value in {"missing": lambda: [], "server": "llama-server", "_start_chat": lambda: None, "_start_search": lambda: True}.items():
        monkeypatch.setattr(app, name, value)
    app.embedder.alive, app.embedder.be, app.embedder.close = lambda: True, lambda whole: None, lambda: None
    app.start()
    time.sleep(0.3)  # the worker waits for a file now, and has already looked at the disk
    free[0] = 1e6
    app.add([folder / "a.pdf"])
    until = lambda done: next((True for _ in range(200) if done() or time.sleep(0.05)), False)
    assert until(lambda: app.disk) and [w["file"] for w in app.state()["waiting"]] == ["a.pdf"] and not app.library()
    app.add([folder / "b.pdf"])
    app.cancel(str(folder / "b.pdf"))  # the user doesn't want to wait for this one
    free[0] = 1e12
    assert until(lambda: [d["status"] for d in app.library()] == ["done"])
    app.close()


def test_adding_can_be_cancelled_half_way(filled, monkeypatch):
    import threading
    app, folder = filled
    app.remove([d["id"] for d in app.library()])
    for name, value in {"missing": lambda: [], "server": "llama-server", "_start_chat": lambda: None, "_start_search": lambda: True}.items():
        monkeypatch.setattr(app, name, value)
    app.embedder.alive, app.embedder.be, app.embedder.close = lambda: True, lambda whole: None, lambda: None
    begun, go, texts = threading.Event(), threading.Event(), app.embedder.texts
    monkeypatch.setattr(app.embedder, "texts", lambda items: (begun.set(), go.wait(10), texts(items))[2])
    app.start()
    app.add([folder / "a.pdf"])
    assert begun.wait(10) and [d["status"] for d in app.library()] == ["working"]
    app.cancel(app.state()["working"]["path"])
    go.set()
    until = lambda done: next((True for _ in range(200) if done() or __import__("time").sleep(0.05)), False)
    assert until(lambda: not app.library() and not app.state()["working"]) and not app.state()["waiting"]
    app.add([folder / "a.pdf"])  # and it can be added after all
    assert until(lambda: [d["status"] for d in app.library()] == ["done"])
    app.close()


def test_written_answers_start_when_the_card_has_room(app, monkeypatch):
    free, started = iter([3e9, 9e9]), []
    monkeypatch.setattr("pdfrag.app.free_memory", lambda _: next(free))
    monkeypatch.setattr(app.stopping, "wait", lambda _: False)
    monkeypatch.setattr(app, "try_again", lambda: started.append(app.trouble["free"]))
    app._fail("answers", "no room", "", need=8.5e9, free=1e9)
    app.tries = [1]
    app._wait_for_memory(1)
    assert started == [9e9]
    app._wait_for_memory(2)  # somebody has pressed the button since: that attempt has its own watch
    assert started == [9e9]


def test_the_program_ends_while_a_page_is_read(tmp_path):
    """The reading thread once opened the next page while Python waited for its child processes, and both waited forever."""
    from test_ingest import pdf
    import subprocess
    import sys
    pdf(tmp_path / "a.pdf", "Words on a page.")
    code = f"""
import atexit, threading, time
atexit.register(time.sleep, 2)  # runs last, after the children were ended: time enough for the thread to start another
from pdfrag.reader import Reader, ReaderError
def work():
    r = Reader({str(tmp_path / 'a.pdf')!r})
    while True:
        try: r.page(0)
        except ReaderError: time.sleep(0.05)
if __name__ == "__main__":
    threading.Thread(target=work, daemon=True).start()
    time.sleep(2)
"""
    (tmp_path / "run.py").write_text(code)
    assert subprocess.run([sys.executable, tmp_path / "run.py"], timeout=20).returncode == 0


def test_a_search_does_not_wait_while_the_search_model_is_exchanged(app, tmp_path):
    from test_ingest import Vectors
    app.embedder = Vectors()
    doc = app.store.add_doc("x", tmp_path / "a.pdf", "House rules")
    app.store.add_page(doc, 1, "text", "Bicycles stay in the bike room.", "", (600, 800))
    app.store.add_passages(doc, [(1, "text", "", "Bicycles stay in the bike room.", [0.0, 0.0, 9.0, 9.0], Vectors().texts([0])[0])])
    app.store.finish_doc(doc, 1)
    assert app.find("bicycles")["words"] is False
    app.embedder.free = lambda wait: False
    app.embedder.query = None  # it isn't there
    got = app.find("bicycles")
    assert got["words"] and [h["page"] for h in got["hits"]] == [1] and app.find("parking")["hits"] == []


def test_the_user_is_told_how_much_memory_to_free():
    from pdfrag.app import free_up
    assert free_up(1.2 * 2**30) == "Close programs that use about 1.5 GB of memory, and written answers start by themselves."
    assert "about 0.5 GB" in free_up(10)
    assert "about 3 GB" in free_up(3 * 2**30)


class FakeChat:
    """Stands in for qa.Chat: remembers how each server was started."""
    started = []

    def __init__(self, server, model, mmproj=None, ctx=16384, *args, think=False, pictures=None, log=None):
        self.model, self.mmproj, self.ctx, self.args, self.sees, self.proc, self.closed = model, mmproj, ctx, args, mmproj is not None, Proc(), False
        FakeChat.started.append(self)

    def close(self):
        self.closed = True


@pytest.fixture
def swapping(filled, monkeypatch, tmp_path):
    """Two undescribed documents and the level that swaps, with stand-ins for the servers; the model starts at once."""
    from pdfrag import app as module
    app, _ = filled
    monkeypatch.setattr(app, "models", tmp_path / "models")
    for name in ("gemma-4-12b-q3km", "gemma-4-12b-qat"):
        for f in module.manifest()[name]["files"]:
            (app.models / name).mkdir(parents=True, exist_ok=True)
            (app.models / name / f["name"]).write_bytes(b"x")
    monkeypatch.setenv("PDFRAG_LEVEL", "q3swap")
    monkeypatch.setattr(module, "free_memory", lambda _: None)
    monkeypatch.setattr(module, "mac_available", lambda: None)
    monkeypatch.setattr(module.qa, "Chat", FakeChat)
    monkeypatch.setattr(app, "try_again", app._start_chat)
    FakeChat.started = []
    described = []
    monkeypatch.setattr(module, "enrich", lambda store, embedder, chat, doc, *more: described.append((doc, chat.sees)))
    return app, described


def test_an_answer_says_which_of_its_pages_are_scans(swapping, monkeypatch):
    from pdfrag import app as module
    app, _ = swapping
    app._start_chat()
    app.store.add_page(1, 901, "ocr", "read from a scan")
    app.store.add_page(1, 902, "text", "printed")
    monkeypatch.setattr(module.plain, "answer", lambda *a, **kw: iter([{"done": {"citations": {n: {"doc": 1, "page": 900 + n} for n in (1, 2)}}}]))
    (event,) = app.ask("what?")
    assert [c["scan"] for c in event["done"]["citations"].values()] == [True, False]


def test_a_level_that_swaps_describes_pictures_on_the_card_and_answers_without_them(swapping, monkeypatch):
    import time
    from pdfrag import app as module
    app, described = swapping
    app._start_chat()
    first = FakeChat.started[-1]
    assert app.mode == "pictures" and app.state()["mode"] == "pictures" and app.state()["ready"]["answers"]
    assert first.mmproj is not None and first.ctx == 6144 and "--no-mmproj-offload" not in app.level["picture_args"]
    app._enrich_one()
    assert described == [(1, True)]

    def answer(store, embedder, chat, q, *more, **kw):
        assert not chat.sees  # answers send no pictures
        yield f"answer to {q}"
    monkeypatch.setattr(module.plain, "answer", answer)
    assert list(app.ask("what?")) == ["answer to what?"]  # questions go first
    second = FakeChat.started[-1]
    assert first.closed and app.mode == "answers" and second.mmproj is None and second.ctx == 12288 and app.chat is second
    app._enrich_one()
    assert described == [(1, True)]  # nothing is described without the part that reads pictures
    app._swap_check()
    assert app.mode == "answers" and app.chat is second  # someone has just asked
    app.asked = time.time() - module.SWAP_IDLE - 1
    app._swap_check()
    assert app.mode == "pictures" and second.closed and FakeChat.started[-1].sees
    with app.store.writing() as db:
        db.execute("UPDATE docs SET enriched = 1")
    app._swap_check()
    assert app.mode == "answers" and FakeChat.started[-1].mmproj is None and len(FakeChat.started) == 4
    app._swap_check()
    assert len(FakeChat.started) == 4  # it stays so


def test_a_named_level_whose_file_is_missing_or_that_does_not_exist_says_so(swapping, monkeypatch):
    """0.2.1 on Linux: the chat thread ended on the error and answers never came, with no word."""
    from pdfrag import app as module
    app, _ = swapping
    for f in module.manifest()["gemma-4-12b-q3km"]["files"]:
        (app.models / "gemma-4-12b-q3km" / f["name"]).unlink()
    app._start_chat()
    assert FakeChat.started == [] and app.problem == "answers" and "q3swap" in app.trouble["why"] and "not downloaded" in app.trouble["why"]
    monkeypatch.setenv("PDFRAG_LEVEL", "nosuch")
    app._start_chat()
    assert FakeChat.started == [] and app.problem == "answers" and "no level 'nosuch'" in app.trouble["why"]


def test_an_8gb_card_takes_the_level_that_swaps_by_itself(swapping, monkeypatch):
    """0.2.1 on the Linux T1000: with the q3 file fetched and no PDFRAG_LEVEL, nothing fitted and answers never came."""
    from pdfrag import app as module
    app, _ = swapping
    monkeypatch.delenv("PDFRAG_LEVEL")
    monkeypatch.setattr(app, "search_mib", 0, raising=False)
    monkeypatch.setattr(module, "free_memory", lambda _: 7700 * 2**20)
    app._start_chat()
    assert app.level["name"] == "q3swap" and app.mode == "pictures" and FakeChat.started[-1].ctx == 6144
    app.chat, app.mode = None, None
    monkeypatch.setattr(module, "free_memory", lambda _: 10500 * 2**20)  # a 10 GB card: as before
    app._start_chat()
    assert app.level["name"] == "sharp" and app.mode is None


def test_a_small_card_waits_for_the_smaller_file_that_is_still_being_downloaded(swapping, monkeypatch):
    import threading
    import time
    from types import SimpleNamespace
    from pdfrag import app as module
    app, _ = swapping
    monkeypatch.delenv("PDFRAG_LEVEL")
    monkeypatch.setattr(app, "search_mib", 0, raising=False)
    monkeypatch.setattr(module, "free_memory", lambda _: 7700 * 2**20)
    files = [app.models / "gemma-4-12b-q3km" / f["name"] for f in module.manifest()["gemma-4-12b-q3km"]["files"]]
    files[-1].unlink()
    arrived = threading.Event()
    download = threading.Thread(target=arrived.wait, args=(30,), daemon=True)
    download.start()
    monkeypatch.setattr(app, "fetching", SimpleNamespace(thread=download))
    start = threading.Thread(target=app._start_chat, daemon=True)
    start.start()
    time.sleep(0.5)
    assert start.is_alive() and FakeChat.started == [] and app.problem == ""
    files[-1].write_bytes(b"x")
    arrived.set()
    start.join(10)
    assert app.level["name"] == "q3swap" and len(FakeChat.started) == 1 and "q3km" in str(FakeChat.started[0].model)


def test_a_failed_start_is_tried_again_when_the_missing_model_has_arrived(swapping, monkeypatch):
    from pdfrag import app as module
    app, _ = swapping
    there = iter([False, True])
    monkeypatch.setattr(app, "fetched", lambda: ["small"])
    monkeypatch.setattr(app, "_have_model", lambda m: next(there))
    monkeypatch.setattr(module, "free_memory", lambda _: 5 * 2**30)
    monkeypatch.setattr(module, "memory_users", lambda: [])
    monkeypatch.setattr(app.stopping, "wait", lambda s: False)
    again = []
    monkeypatch.setattr(app, "try_again", lambda: again.append(1))
    app.problem, app.trouble, app.tries, app.chat = "answers", {"need": 9 * 2**30}, [0], None
    app._wait_for_memory(1)
    assert again == [1]


def test_a_level_that_swaps_starts_for_answers_when_nothing_waits_or_someone_asked(swapping):
    import time
    app, _ = swapping
    app.asked = time.time()
    app._start_chat()
    assert app.mode == "answers" and FakeChat.started[-1].mmproj is None
    app.chat, app.mode, app.asked = None, None, 0.0
    with app.store.writing() as db:
        db.execute("UPDATE docs SET enriched = -1")  # could not be described: not tried again
    app._start_chat()
    assert app.mode == "answers" and FakeChat.started[-1].mmproj is None


def test_when_the_pictures_turn_does_not_start_answers_do(swapping, monkeypatch):
    from pdfrag import app as module

    class Tight(FakeChat):
        def __init__(self, *a, **kw):
            if a[2] is not None:
                raise RuntimeError("out of memory")
            super().__init__(*a, **kw)
    monkeypatch.setattr(module.qa, "Chat", Tight)
    app, _ = swapping
    app._start_chat()
    assert app.mode == "answers" and app.chat is not None and app.problem == ""
    app.asked = 0.0
    app._swap_check()
    assert app.mode == "answers"  # not tried again at once


def test_levels_that_dont_swap_keep_the_projector_and_have_no_turns(swapping):
    import os
    app, described = swapping
    os.environ["PDFRAG_LEVEL"] = "q3"  # monkeypatch.setenv in the fixture puts it back
    app._start_chat()
    assert app.mode is None and app.state()["mode"] is None and FakeChat.started[-1].mmproj is not None and FakeChat.started[-1].ctx == 12288
    app._swap_check()
    app._enrich_one()
    assert len(FakeChat.started) == 1 and described == [(1, True)]


def test_a_question_after_a_switch_to_pictures_gets_the_answers_turn(swapping, monkeypatch):
    """ask() looks at the turn again while it holds the model, so a switch that began before the question can't leave it the pictures server."""
    import time
    from pdfrag import app as module
    app, _ = swapping
    app.asked = time.time()
    app._start_chat()
    monkeypatch.setattr(module.plain, "answer", lambda store, embedder, chat, q, *more, **kw: iter([chat.sees, chat.ctx]))
    asked = app.ask("now?")  # made in the answers turn; runs after the background has switched
    app.asked, old = 0.0, app.chat
    app._swap_check()
    assert app.mode == "pictures" and old.closed
    assert list(asked) == [False, 12288] and app.mode == "answers"


def _wait_moved(app, timeout=30):
    import time
    end = time.time() + timeout
    while app.moving and app.moving["what"] not in ("done", "failed") and time.time() < end:
        time.sleep(0.05)
    return app.moving


def test_the_library_and_models_move_to_another_folder_and_back(tmp_path, monkeypatch):
    """Keep the models and the library index on another drive. The copy is checked, the old folder is emptied, and the app goes on there."""
    from pdfrag import once
    from pdfrag.app import POINTER, data_dir
    base, other = tmp_path / "home", tmp_path / "drive" / "pdf"
    monkeypatch.setenv("PDFRAG_HOME", str(base))
    monkeypatch.delenv("PDFRAG_MODELS", raising=False)
    monkeypatch.setenv("PDFRAG_LLAMA", str(tmp_path / "llama-server"))
    app = App()
    reopen, seen = App._reopen, []
    monkeypatch.setattr(App, "_reopen", lambda self, *a: (seen.append(self.moving["what"]), reopen(self, *a)))
    try:
        (base / "models" / "m").mkdir(parents=True)
        (base / "models" / "m" / "weights.gguf").write_bytes(b"w" * 5000)
        (base / "files").mkdir()
        dropped = base / "files" / "a.pdf"
        dropped.write_bytes(b"%PDF-1.4 x")
        with app.store.writing() as db:
            db.execute("INSERT INTO docs(sha256, path, title, author, dated, status) VALUES ('s1', ?, 'A', '', '', 'done')", (str(dropped),))
            db.execute("INSERT INTO docs(sha256, path, title, author, dated, status) VALUES ('s2', '/elsewhere/b.pdf', 'B', '', '', 'done')")
        app.start()
        with pytest.raises(ValueError):
            app.move("relative/folder")
        with pytest.raises(ValueError):
            app.move(str(base / "models"))  # inside the library's folder
        app.move(str(other))
        m = _wait_moved(app)
        assert m["what"] == "done", m
        assert app.home == other and app.models == other / "models"
        assert (other / "models" / "m" / "weights.gguf").read_bytes() == b"w" * 5000
        assert sorted(p.name for p in base.iterdir()) == [POINTER]  # the old copy is gone, the pointer stays
        assert data_dir() == other.resolve()
        paths = dict(app.store.db.execute("SELECT title, path FROM docs"))
        assert paths == {"A": str(other.resolve() / "files" / "a.pdf"), "B": "/elsewhere/b.pdf"}
        assert any(l["good"] == "moved" for l in app.state()["log"])
        assert app.state()["home"] == str(other.resolve())
        app.move(str(base))  # and back where it started: no pointer any more
        assert _wait_moved(app)["what"] == "done"
        assert not (base / POINTER).exists() and [f.name for f in other.iterdir()] == [once.LOCK]
        assert app.move_target(str(other)) == other
        assert data_dir() == base and (base / "models" / "m" / "weights.gguf").exists()
        assert dict(app.store.db.execute("SELECT title, path FROM docs"))["A"] == str(base.resolve() / "files" / "a.pdf")
        assert seen == ["cleaning", "cleaning"]  # not said to be done before the library is open again
    finally:
        app.close()


def test_a_move_that_does_not_fit_changes_nothing(app, tmp_path, monkeypatch):
    import pathlib, shutil
    from collections import namedtuple
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda p: usage(10, 10, 0))
    with pytest.raises(ValueError, match="not enough room"):
        app.move(str(tmp_path / "small"))
    assert app.moving is None and not (tmp_path / "small").exists()


def test_a_portable_copy_does_not_move(app, monkeypatch):
    import pdfrag.app as A
    monkeypatch.setattr(A, "portable", lambda exe=None: app.home)
    with pytest.raises(ValueError, match="portable"):
        app.move("/somewhere/else")


def test_a_moved_library_on_a_drive_that_is_not_there_is_not_replaced(tmp_path, monkeypatch):
    import json as j
    import pdfrag.app as A
    monkeypatch.setenv("PDFRAG_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / A.POINTER).write_text(j.dumps({"home": str(tmp_path / "gone")}))
    monkeypatch.setattr(A, "LOST", [])
    assert A.data_dir() == tmp_path / "home" and A.LOST == [str(tmp_path / "gone")]
    assert not (tmp_path / "gone").exists()


def test_a_move_that_fails_half_way_leaves_the_library_where_it_was(tmp_path, monkeypatch):
    import shutil
    from pdfrag import once
    from pdfrag.app import POINTER
    base, other = tmp_path / "home", tmp_path / "drive"
    monkeypatch.setenv("PDFRAG_HOME", str(base))
    monkeypatch.delenv("PDFRAG_MODELS", raising=False)
    monkeypatch.setenv("PDFRAG_LLAMA", str(tmp_path / "llama-server"))
    app = App()
    try:
        (base / "models").mkdir()
        for n in range(3):
            (base / "models" / f"f{n}").write_bytes(b"x" * 100)
        copied, real = [], shutil.copy2
        def copy(src, dst):
            if len(copied) == 2:
                raise OSError(28, "No space left on device")
            copied.append(dst)
            return real(src, dst)
        monkeypatch.setattr(shutil, "copy2", copy)
        app.move(str(other))
        m = _wait_moved(app)
        assert m["what"] == "failed" and "stays in" in m["error"]
        assert app.home == base and not (base / POINTER).exists()
        assert sorted(p.name for p in (base / "models").iterdir()) == ["f0", "f1", "f2"]
        assert [f.name for f in other.rglob("*")] == [once.LOCK]
        assert app.state()["docs"] == []  # the library works again
    finally:
        app.close()


def test_mac_chooses_metal_only_levels_from_available_memory(swapping, monkeypatch):
    """On a Mac, levels that offload the picture reader to the processor are never picked, and the free-up hint counts only levels that can start."""
    from pdfrag import app as module
    app, _ = swapping
    monkeypatch.delenv("PDFRAG_LEVEL", raising=False)
    # Tight enough to exclude small (8992 + 500 = 9492) and fit lean (8989 + 500 = 9489): must skip lean and pick q3 (7807 + 500 = 8307).
    monkeypatch.setattr(module, "free_memory", lambda _: 12123 * 2**20)
    monkeypatch.setattr(module, "mac_available", lambda: (module.MAC_KEEP_MIB + 9490) * 2**20)
    app._start_chat()
    assert app.level["name"] == "q3" and "--no-mmproj-offload" not in app.level["picture_args"]
    # Tight enough to exclude q3 (8307) while q3lean (7800) would fit: must refuse to start on CPU and report free_up based on q3, not q3lean or q3swap.
    app.chat, app.level = None, None
    avail_mib = module.MAC_KEEP_MIB + 7900
    monkeypatch.setattr(module, "mac_available", lambda: avail_mib * 2**20)
    monkeypatch.setattr(app.stopping, "wait", lambda _: app.stopping.set() or True)
    app._start_chat()
    assert app.chat is None and app.problem == "answers"
    assert app.trouble["need"] == (7807 + 500 + module.MAC_KEEP_MIB) * 2**20


def test_mac_data_dir_uses_application_support(monkeypatch):
    import pathlib
    import sys
    from pdfrag import app as module
    monkeypatch.delenv("PDFRAG_HOME", raising=False)
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    assert module.base_dir() == pathlib.Path.home() / "Library/Application Support/pdfrag"


def test_ocr_doc_swaps_chat_off_tight_card_and_restarts(app, tmp_path, monkeypatch):
    from pdfrag import app as module
    doc = app.store.add_doc("sha-scan", tmp_path / "scan.pdf", "Scan")
    app.store.add_page(doc, 1, "ocr", "", "", (612.0, 792.0), 0.0, True)
    app.store.finish_doc(doc, 1)
    (app.models / "glm-ocr").mkdir(parents=True)
    app.server = tmp_path / "llama-server"

    events = []
    class FakeChatObj:
        sees = True
        def close(self):
            events.append("chat-closed")

    class FakeOcrCtx:
        def __init__(self, server, folder, log=None):
            events.append("ocr-started")
        def __enter__(self): return self
        def __exit__(self, *_): events.append("ocr-closed")

    monkeypatch.setattr(module, "free_memory", lambda _: 1500 * 2**20)  # too tight to run beside chat
    monkeypatch.setattr(module, "mac_available", lambda: None)
    monkeypatch.setattr(module, "Ocr", FakeOcrCtx)
    monkeypatch.setattr(module, "ocr_scans", lambda store, ocr, d, prog, stop=None: (events.append("ocr-ran"), store.finish(d, "ocr", 1, "{}")))
    monkeypatch.setattr(app, "try_again", lambda: events.append("chat-restarted"))

    app.chat = FakeChatObj()
    # Swaps chat off card, runs OCR, closes OCR, restarts chat, returns False so enrich waits for chat to return
    assert app._ocr_doc(doc, "Scan") is False
    assert events == ["chat-closed", "ocr-started", "ocr-ran", "ocr-closed", "chat-restarted"]
    assert app.chat is None
    # Once work('ocr') is complete, _ocr_doc is a no-op and returns True
    assert app._ocr_doc(doc, "Scan") is True

    # With PDFRAG_LEVEL set (simulating a 10 GB card on a 24 GB card), _ocr_doc still swaps chat off even with abundant free VRAM
    doc2 = app.store.add_doc("sha-scan-2", tmp_path / "scan2.pdf", "Scan2")
    app.store.add_page(doc2, 1, "ocr", "", "", (612.0, 792.0), 0.0, True)
    app.store.finish_doc(doc2, 1)
    events.clear()
    monkeypatch.setenv("PDFRAG_LEVEL", "light")
    monkeypatch.setattr(module, "free_memory", lambda _: 14000 * 2**20)
    app.chat = FakeChatObj()
    assert app._ocr_doc(doc2, "Scan2") is False
    assert events == ["chat-closed", "ocr-started", "ocr-ran", "ocr-closed", "chat-restarted"]


def test_a_question_waits_while_a_scan_is_read_in_the_models_place(app, tmp_path, monkeypatch):
    """On a 10 GB card the model leaves while a scan is read (ux-9: the bookkeeper got "No answer: still starting" and nothing more)."""
    import threading
    import time
    from pdfrag import app as module
    doc = app.store.add_doc("sha-scan", tmp_path / "scan.pdf", "Scan")
    app.store.add_page(doc, 1, "ocr", "", "", (612.0, 792.0), 0.0, True)
    app.store.finish_doc(doc, 1)
    (app.models / "glm-ocr").mkdir(parents=True)
    app.server = tmp_path / "llama-server"
    reading = threading.Event()

    class Chat:
        sees = True
        close = lambda self: None

    class FakeOcr:
        __init__ = lambda self, *a, **kw: None
        __enter__ = lambda self: self
        __exit__ = lambda self, *_: None

    def ocr_scans(store, ocr, d, progress, stop):
        reading.set()
        while not stop():  # until a question comes
            time.sleep(0.01)
        raise module.OcrInterrupted

    def back():
        app.chat, app.away = Chat(), False
    monkeypatch.setenv("PDFRAG_LEVEL", "light")
    monkeypatch.setattr(module, "Ocr", FakeOcr)
    monkeypatch.setattr(module, "ocr_scans", ocr_scans)
    monkeypatch.setattr(app, "try_again", lambda: threading.Timer(0.3, back).start())
    monkeypatch.setattr(module.plain, "answer", lambda *a, **kw: iter([{"text": "yes"}]))
    app.chat = Chat()
    app.asked = time.time()
    assert app._ocr_doc(doc, "Scan") is False and app.chat is not None  # somebody is asking questions: the scan waits
    app.asked = 0.0
    worker = threading.Thread(target=app._ocr_doc, args=(doc, "Scan"))
    worker.start()
    assert reading.wait(5) and app.chat is None and app.returning() and app.state()["ready"]["answers"]
    assert list(app.ask("is it there?")) == [{"returning": True}, {"text": "yes"}]
    worker.join(5)
    assert not app.returning()


def test_first_run_download_size_and_notices_include_ocr_model(app, tmp_path, monkeypatch):
    import sys
    from collections import namedtuple
    from pdfrag import app as module

    want = module.manifest()
    ocr = app.model("ocr")
    assert ocr in app.needed() and ocr in app.fetched()
    assert want[ocr]["revision"] and want[ocr]["license"].lower() == "mit"
    assert all(len(f["sha256"]) == 64 and f["size"] > 0 for f in want[ocr]["files"])

    app.problem = "models"
    monkeypatch.setattr(sys, "platform", "win32")
    win_size = app.state()["size"]
    assert f"{win_size / 1e9:.1f} GB" == "9.5 GB"

    small = [x["model"] for x in module.profiles.of("chat", app.model("chat"))["levels"] if x.get("model")][-1]
    monkeypatch.setattr(app, "_card", 8192, raising=False)  # Linux T1000: the q3 file was never fetched (0.2.1)
    assert small in app.fetched() and app.state()["size"] > win_size
    monkeypatch.setattr(app, "_card", 24576, raising=False)
    assert small not in app.fetched() and app.state()["size"] == win_size

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(module.psutil, "virtual_memory", lambda: namedtuple("vm", "total")(16 * 2**30))
    mac16_size = app.state()["size"]
    assert f"{mac16_size / 1e9:.1f} GB" == "15.3 GB"

    # Third-party notices generator includes the OCR model's MIT license
    import importlib.util
    spec = importlib.util.spec_from_file_location("notices", module.pathlib.Path(module.__file__).parents[2] / "packaging/notices.py")
    notices = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(notices)
    out = tmp_path / "NOTICES.txt"
    llama_dir = tmp_path / "llama"
    llama_dir.mkdir()
    notices.write(out, [], llama_dir, module.pathlib.Path(module.__file__).with_name("models.json"), list(want))
    text = out.read_text(encoding="utf-8")
    assert f"- {ocr}: mit," in text


def test_a_passage_without_a_place_shows_the_whole_page(filled):
    app, _ = filled
    doc, = app.store.db.execute("SELECT doc FROM passages WHERE page = 1 LIMIT 1").fetchone()
    whole = app.picture(doc, 1)
    assert app.picture(doc, 1, [0, 0, 0, 0]) == whole and app.picture(doc, 1, [50, 90, 50, 90]) == whole
    assert app.picture(doc, 1, [72, 72, 200, 120]) != whole


def test_a_scan_is_marked_by_area_and_a_page_with_text_by_line(filled):
    """ux-6, historian: the row above the cited wage was marked as if it were exact."""
    app, _ = filled
    doc, = app.store.db.execute("SELECT doc FROM passages WHERE page = 1 LIMIT 1").fetchone()
    text, = app.store.db.execute("SELECT text FROM pages WHERE doc = ? AND page = 1", (doc,)).fetchone()
    exact = app.place(doc, 1, [text], ["only"])  # its own text layer: exact, also in a library made before lines could be called sure
    assert exact["boxes"] and not exact["about"] and not exact["unsure"]
    app.store.db.execute("UPDATE pages SET note = 'read closely' WHERE doc = ?", (doc,))
    rows = [[100, 200, 300, 210, "Loom Fixers 52 cents $28.08"], [100, 200, 300, 210, "Weavers Weaving Room 42 cents $22.68"], [100, 400, 300, 410, "The mill opens again on Monday."]]
    write = lambda runs: app.store.db.execute("INSERT OR REPLACE INTO lines VALUES (?, 1, ?)", (doc, json.dumps(runs)))
    write(rows)
    scan = app.place(doc, 1, ["| Weavers | Weaving Room | 42 cents | $22.68 |"], ["42", "22.68"])
    assert scan["unsure"] and not scan["boxes"] and not scan["strong"]
    (x0, y0, x1, y1), = scan["about"]
    assert (x0, x1) == (100, 300) and y0 < 180 and 230 < y1 < 400
    assert scan["near"] == 3
    write([[*r, 1] for r in rows])  # within one line: a smaller area
    (x0, y0, x1, y1), = (close := app.place(doc, 1, ["| Weavers | Weaving Room | 42 cents | $22.68 |"], ["42"]))["about"]
    assert 180 < y0 < 200 and 210 < y1 < 230 and close["near"] == 1 and not close["boxes"]
    write([[*r, 9] for r in rows])  # nothing is known: no area
    lost = app.place(doc, 1, ["| Weavers | Weaving Room | 42 cents | $22.68 |"], ["42"])
    assert lost["near"] == 9 and not lost["about"] and not lost["boxes"] and lost["unsure"]
    write([[*r, 0] for r in rows])
    assert app.place(doc, 1, ["| Weavers | Weaving Room | 42 cents | $22.68 |"], ["42"])["boxes"] == [[100, 200, 300, 210]]
    write([[*r, True] for r in (rows[0], [100, 215, 300, 225, rows[1][4]], rows[2])])
    sure = app.place(doc, 1, ["| Weavers | Weaving Room | 42 cents | $22.68 |"], ["42", "22.68"])
    assert sure["boxes"] == sure["strong"] == [[100, 215, 300, 225]] and not sure["about"] and not sure["unsure"]
    write(rows)
    app.store.db.execute("UPDATE pages SET note = '' WHERE doc = ?", (doc,))  # read once: each line has the box measured for it
    once = app.place(doc, 1, ["| Weavers | Weaving Room | 42 cents | $22.68 |"], ["42"])
    assert once["boxes"] and not once["about"] and not once["unsure"]


def test_only_pictures_are_called_pictures(filled):
    app, _ = filled
    doc, = app.store.db.execute("SELECT doc FROM passages WHERE page = 1 LIMIT 1").fetchone()
    for kind, box in (("figure", [10, 20, 110, 90]), ("figure", [0, 0, 0, 0]), ("text", [10, 100, 110, 120])):
        app.store.db.execute("INSERT INTO passages(doc, page, kind, section, text, box) VALUES (?, 1, ?, '', 'x', ?)", (doc, kind, json.dumps(box)))
    assert app.figures(doc, 1) == [[10, 20, 110, 90]] == app.place(doc, 1, [])["figures"]


def test_text_only_writer_tier_swaps_to_describer_for_pictures_and_exposes_tier_metadata(swapping, monkeypatch):
    import time
    from pdfrag import app as module
    app, described = swapping
    monkeypatch.delenv("PDFRAG_LEVEL", raising=False)
    monkeypatch.setattr(module, "free_memory", lambda _: 24000 * 2**20)
    monkeypatch.setattr(module, "mac_available", lambda: None)
    # Stage fake files for gpt-oss-20b-mxfp4 (no mmproj) and its describer gemma-4-12b-qat (with mmproj)
    want = module.manifest()
    for mid in ("gpt-oss-20b-mxfp4", "gemma-4-12b-qat"):
        d = app.models / mid
        d.mkdir(parents=True, exist_ok=True)
        for f in want[mid]["files"]:
            (d / f["name"]).write_bytes(b"x")
    app.set("chat model", "gpt-oss-20b-mxfp4")
    assert "gemma-4-12b-qat" in app.needed() and "gpt-oss-20b-mxfp4" in app.needed()
    # Unenriched doc waiting and idle -> starts describer with mmproj in pictures turn
    app._start_chat()
    assert app.mode == "pictures" and FakeChat.started[-1].mmproj is not None and FakeChat.started[-1].model.parent.name == "gemma-4-12b-qat"
    app._enrich_one()
    assert described == [(1, True)]
    # Asking switches to text-only writer (gpt-oss-20b-mxfp4) without mmproj
    app.asked = time.time()
    app._switch("answers")
    assert app.mode == "answers" and FakeChat.started[-1].mmproj is None and FakeChat.started[-1].model.parent.name == "gpt-oss-20b-mxfp4"
    st = app.state()
    assert st["best_chat_model"] == module.profiles.default("chat")
    assert st["chat_models"]["gpt-oss-20b-mxfp4"]["describer"] == "gemma-4-12b-qat"
    assert "fits" in st["chat_models"]["gpt-oss-20b-mxfp4"] and "recommended" in st["chat_models"]["gpt-oss-20b-mxfp4"]


def _stage_complete(models_dir, want, *mids):
    import os
    assert not os.environ.get("PDFRAG_MODELS"), "this would overwrite the real models there"  # it did, in a lab box (18 December 2026)
    for mid in mids:
        d = models_dir / mid
        d.mkdir(parents=True, exist_ok=True)
        for f in want[mid]["files"]:
            (d / f["name"]).write_bytes(b"x" * f["size"])


def test_tier_selection_for_fresh_install_update_and_mac(tmp_path, monkeypatch):
    import sys
    from collections import namedtuple
    from pdfrag import app as module
    monkeypatch.delenv("PDFRAG_MODELS", raising=False)  # set where the models are kept elsewhere: its files would count as installed

    want = {m: {**info, "files": [{**f, "size": 4} for f in info["files"]]} for m, info in module.manifest().items()}
    monkeypatch.setattr(module, "manifest", lambda: want)
    captured = []

    class FakeDownload:
        def __init__(self, models, m, names):
            captured.append(list(names))
            self.thread = type("T", (), {"is_alive": lambda self: False})()

    monkeypatch.setattr(module.fetch, "Download", FakeDownload)

    # 1. Fresh install on Windows/Linux with a 24 GB card: probes card before first download, picks 31B and persists it
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(module, "card_memory", lambda _: 24576)
    fresh = module.App(tmp_path / "fresh24")
    fresh.server = tmp_path / "llama-server.exe"
    assert fresh.model("chat") == "gemma-4-31b-qat"
    assert fresh.state()["best_chat_model"] == "gemma-4-31b-qat"
    fresh.download()
    assert fresh.setting("chat model") == "gemma-4-31b-qat"
    assert "gemma-4-31b-qat" in captured[-1]
    fresh.close()

    # Fresh install on a 10 GB card picks 12B
    monkeypatch.setattr(module, "card_memory", lambda _: 10240)
    fresh10 = module.App(tmp_path / "fresh10")
    fresh10.server = tmp_path / "llama-server.exe"
    assert fresh10.model("chat") == "gemma-4-12b-qat"
    fresh10.close()

    # 2. Update from beta on a 24 GB card (12B + search + ocr complete on disk, no chat model setting):
    #    card starts unknown -> missing() is empty; card later discovered as 24576 -> stays on 12B, missing() still empty,
    #    while best_chat_model recommends 31B, and an explicit choice switches to 31B.
    monkeypatch.setattr(module, "card_memory", lambda _: None)
    upd = module.App(tmp_path / "update24")
    _stage_complete(upd.models, want, "embeddinggemma-2", "glm-ocr", "gemma-4-12b-qat")
    assert upd.missing() == [] and upd.model("chat") == "gemma-4-12b-qat"
    upd.card = 24576
    assert upd.model("chat") == "gemma-4-12b-qat"
    assert upd.missing() == []
    assert upd.state()["best_chat_model"] == "gemma-4-31b-qat"
    upd.choose("chat model", "gemma-4-31b-qat")
    assert upd.model("chat") == "gemma-4-31b-qat" and len(upd.missing()) == 2
    upd.close()

    # 3. Mac (32 GB): existing 12B install stays on 12B while recommending 31B; fresh 32 GB Mac picks 31B; fresh 16 GB Mac picks 12B
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(module.psutil, "virtual_memory", lambda: namedtuple("vm", "total")(32 * 2**30))
    mac_upd = module.App(tmp_path / "mac32_upd")
    _stage_complete(mac_upd.models, want, "embeddinggemma-2", "glm-ocr", "gemma-4-12b-qat")
    assert mac_upd.model("chat") == "gemma-4-12b-qat" and mac_upd.missing() == []
    assert mac_upd.state()["best_chat_model"] == "gemma-4-31b-qat"
    mac_upd.close()

    mac_fresh = module.App(tmp_path / "mac32_fresh")
    assert mac_fresh.model("chat") == "gemma-4-31b-qat"
    mac_fresh.download()
    assert mac_fresh.setting("chat model") == "gemma-4-31b-qat"
    assert "gemma-4-31b-qat" in captured[-1]
    mac_fresh.close()

    monkeypatch.setattr(module.psutil, "virtual_memory", lambda: namedtuple("vm", "total")(16 * 2**30))
    mac16 = module.App(tmp_path / "mac16_fresh")
    assert mac16.model("chat") == "gemma-4-12b-qat"
    mac16.close()


def test_an_older_library_gets_the_places_of_its_scans_worked_out_once(filled, monkeypatch):
    from pdfrag import app as module
    app, folder = filled
    a, b = [d for (d,) in app.store.db.execute("SELECT id FROM docs ORDER BY path")]
    done = []
    monkeypatch.setattr(module, "realign", lambda store, doc, progress: done.append(doc))
    with app.store.writing() as db:
        db.execute("UPDATE pages SET status = 'ocr', note = 'read closely'")
    (folder / "b.pdf").rename(folder / "away")
    app.waiting = 1
    app._realign_one()
    assert done == []  # a question goes first
    app.waiting = 0
    for _ in range(4):
        app._realign_one()
    assert done == [a] and json.loads(app.setting("realign")) == [b]  # its file is out of reach: kept for the next start
    (folder / "away").rename(folder / "b.pdf")
    app.unaligned = set()  # as after a start
    monkeypatch.setattr(module, "realign", lambda store, doc, progress: (_ for _ in ()).throw(module.Stopping()))
    app._realign_one()
    assert json.loads(app.setting("realign")) == [b]  # closed in the middle
    monkeypatch.setattr(module, "realign", lambda store, doc, progress: (progress(1, 9, "aligning scans"), done.append("not stopped")))
    app.jobs.put(folder / "new.pdf")  # the user adds a file meanwhile: it goes first
    app._realign_one()
    assert json.loads(app.setting("realign")) == [b] and "not stopped" not in done and app.working == {}
    app.jobs.get()
    monkeypatch.setattr(module, "realign", lambda store, doc, progress: done.append(doc))
    for _ in range(3):
        app._realign_one()
    assert done == [a, b] and app.setting("realign") == "[]" and app.working == {}


def test_the_places_of_a_scan_are_worked_out_in_the_reader_and_not_in_the_app(filled, monkeypatch):
    from pdfrag import enrich, layout
    from pdfrag.reader import Reader
    _, folder = filled
    text, boxes = "The first line of the page.\n\nThe second line of it.", [[40, 40, 240, 52], [40, 80, 220, 92]]
    here = layout.align_text_to_boxes(text, boxes, with_confidence=True)
    assert len(here) == 2
    with Reader(folder / "a.pdf") as reader:
        with monkeypatch.context() as m:
            m.setattr(layout, "align_text_to_boxes", lambda *_, **__: (_ for _ in ()).throw(AssertionError("in the app")))
            assert enrich._aligned(reader, text, boxes) == here
            assert enrich._aligned(reader, text, []) == []
        monkeypatch.setattr(reader, "align", lambda *_: (_ for _ in ()).throw(enrich.ReaderError("crashed")))
        assert enrich._aligned(reader, text, boxes) == here


def test_changing_the_model_during_the_download_fetches_the_files_of_the_new_one(tmp_path, monkeypatch):
    import sys
    import threading
    from pdfrag import app as module
    monkeypatch.delenv("PDFRAG_MODELS", raising=False)
    want = {m: {**info, "files": [{**f, "size": 4} for f in info["files"]]} for m, info in module.manifest().items()}
    monkeypatch.setattr(module, "manifest", lambda: want)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(module, "card_memory", lambda _: 24576)
    made = []

    class FakeDownload:
        def __init__(self, models, m, names):
            made.append(names)
            self.stopping, self.now = threading.Event(), threading.Event()
            self.thread = threading.Thread(target=self.stopping.wait, daemon=True)
            self.thread.start()

        def state(self):
            return {"what": "downloading"}

    monkeypatch.setattr(module.fetch, "Download", FakeDownload)
    app = module.App(tmp_path / "home")
    app.server, app.problem = tmp_path / "llama-server.exe", "models"
    both = app.state()["chat_models"]
    assert both["gemma-4-31b-qat"]["fits"] and both["gemma-4-31b-qat"]["all"] > 0 and both["gemma-4-12b-qat"]["all"] > 0
    app.download()
    assert "gemma-4-31b-qat" in made[-1]
    app.choose("chat model", "gemma-4-12b-qat")  # while it runs: it goes on with the other files
    assert len(made) == 2 and "gemma-4-12b-qat" in made[-1] and "gemma-4-31b-qat" not in made[-1]
    app.download(stop=True)
    app.fetching.thread.join(5)
    app.choose("chat model", "gemma-4-31b-qat")  # while it is paused: nothing starts unasked
    assert len(made) == 2 and app.fetching is None and app.model("chat") == "gemma-4-31b-qat"
    app.close()


def test_the_example_question_is_about_a_telling_heading(app):
    db = app.store.db
    for i, sections in enumerate((["Guide > Contents", "Guide > 4.2 Boxes 5 to 8", "Guide > Description"], ["Manual > 5. Care > 5.2 Cleaning the drain pump filter", "Manual > Welcome"]), 1):
        db.execute("INSERT INTO docs(id, path, sha256, title, status) VALUES (?, ?, ?, ?, 'done')", (i, f"/{i}.pdf", str(i), f"T{i}"))
        for s in sections:
            for k in range(2):
                db.execute("INSERT INTO passages(doc, page, kind, section, text, box) VALUES (?, 1, 'text', ?, ?, '[]')", (i, s, "x" * 50))
    db.commit()  # the server reads over a connection of its own
    assert app.heading([1]) is None
    assert app.heading([1, 2]) == (2, "Cleaning the drain pump filter")
    import threading
    server = Server(app)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base, token = server.url.split("?token=")
    with urllib.request.urlopen(urllib.request.Request(base + "api/heading?docs=1,2", headers={"X-Pdfrag": token})) as r:
        assert json.loads(r.read()) == {"doc": 2, "heading": "Cleaning the drain pump filter"}
    server.shutdown()
    server.server_close()


def test_a_result_tells_the_paragraph_about_the_question(app):
    db = app.store.db
    db.execute("INSERT INTO docs(id, path, sha256, title, status) VALUES (1, '/b.pdf', 'b', 'Bulletins', 'done')")
    said = "Effective immediately the torque of the caliper bracket bolts is raised to 128 N·m for all vans and pickups."
    for kind, text in (("text", "Caliper Bracket Bolt Torque Revision"), ("card", "A pack about caliper bracket bolt torque and wheel nuts, written for workshop staff and others."),
                       ("text", "Amend all copies of the guide and strike the reusable bolt entry in the margin of the table."), ("text", said)):
        db.execute("INSERT INTO passages(doc, page, kind, section, text, box) VALUES (1, 1, ?, 'S', ?, '[1, 2, 3, 4]')", (kind, text))
    assert app.told_on(1, 1, "caliper bracket bolt torque") == {"kind": "text", "section": "S", "text": said, "box": [1, 2, 3, 4]}
    assert app.told_on(1, 1, "zebra crossing") is None


class ScanReader:
    """Stand-in for the part that reads scans. It knows a page by how many lines are printed on it."""
    fails, starts, down = (), 0, False

    def __init__(self, *_, **more):
        ScanReader.starts += 1
        if ScanReader.down:
            raise RuntimeError("llama-server stopped with code 1")

    __enter__ = lambda self: self
    __exit__ = lambda self, *_: None

    def read(self, image, prompt="", **more):
        import io
        import numpy as np
        from PIL import Image
        ink = (np.asarray(Image.open(io.BytesIO(image)).convert("L")) < 128).any(axis=1)
        lines = int((ink[1:] & ~ink[:-1]).sum())
        if lines in ScanReader.fails:
            raise ConnectionResetError("the connection was closed")
        return "" if prompt.startswith("Table") else f"This page has {lines} lines and tells of herons."


@pytest.fixture
def scans(app, tmp_path, monkeypatch):
    """Two scans, of two pages and one, and a document with text, on a card that holds one model at a time."""
    from pdfrag import app as module
    from pdfrag.ingest import ingest
    from test_ingest import Vectors, pdf, scanned
    ScanReader.fails, ScanReader.starts, ScanReader.down = (), 0, False
    say = lambda n: "\n".join(f"The heron number {k} stands by the river and waits for a fish." for k in range(n))
    for f in (scanned(tmp_path / "one.pdf", [say(3), say(4)]), scanned(tmp_path / "two.pdf", [say(5)]), pdf(tmp_path / "three.pdf", say(6))):
        ingest(app.store, Vectors(), f)
    monkeypatch.setattr(module, "Ocr", ScanReader)
    monkeypatch.setattr(module, "free_memory", lambda _: 1500 * 2**20)
    monkeypatch.setattr(module, "mac_available", lambda: None)

    class Describes(Model):
        sees, ctx, image_tokens = True, 12288, 840

        def ask(self, messages, schema=None, *_, **more):
            return {"title": "Herons", "kind": "book", "date": "", "about": "herons", "topics": [], "replaces": ""} if schema else ""

    def ready(a):
        a.embedder, a.server, a.chat = Vectors(), tmp_path / "llama-server", Describes()
        (a.models / a.model("ocr")).mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(a, "try_again", lambda: setattr(a, "chat", Describes()))
        return a
    return ready


def rounds(a, n=9):
    for _ in range(n):
        a.asked = 0.0
        a._enrich_one()
    return [x for x, in a.store.db.execute("SELECT enriched FROM docs ORDER BY id")]


def test_a_page_that_cannot_be_read_is_left_out_until_the_next_start(app, scans):
    a = scans(app)
    ScanReader.fails = (3,)
    assert rounds(a) == [1, 1, 1] and ScanReader.starts < 6
    pages = lambda: dict(a.store.db.execute("SELECT doc * 10 + page, text FROM pages WHERE status = 'ocr'"))
    assert "4 lines" in pages()[12] and "5 lines" in pages()[21] and "lines" not in pages()[11]
    assert len([x for x in a.log if "page 1 could not be read" in x["text"]]) == 1 == len(a.log)
    ScanReader.fails = ()
    a.chat = None
    again = scans(App(a.home))
    try:
        assert rounds(again) == [1, 1, 1] and "3 lines" in pages()[11] and "4 lines" in pages()[12]
        assert not again.store.db.execute("SELECT 1 FROM pages WHERE close != 0").fetchone()
    finally:
        again.close()


def test_a_page_whose_picture_cannot_be_made_does_not_hold_up_the_library(app, scans, monkeypatch):
    from pdfrag import app as module
    a = scans(app)
    whole = module.Reader.scan_info

    def slow(self, page):
        if page == 1:
            raise module.ReaderError("took longer than 60 s")
        return whole(self, page)
    monkeypatch.setattr(module.Reader, "scan_info", slow)
    assert rounds(a) == [1, 1, 1] and ScanReader.starts == 2
    assert a.store.db.execute("SELECT doc, page FROM pages WHERE close = 2").fetchall() == [(1, 2)]


@pytest.mark.parametrize("free", [1500, 14000])
def test_when_the_scan_reader_does_not_start_no_document_is_blamed(app, scans, monkeypatch, free):
    from pdfrag import app as module
    a = scans(app)
    monkeypatch.setattr(module, "free_memory", lambda _: free * 2**20)
    ScanReader.down = True
    assert rounds(a) == [0, 0, 1] and ScanReader.starts == 1 and len(a.log) == 1 and "in 5 minutes" in a.log[0]["text"]
    a.scans_off = (1, 0.0)
    assert rounds(a) == [0, 0, 1] and ScanReader.starts == 2 and "in 10 minutes" in a.log[-1]["text"]
    ScanReader.down, a.scans_off = False, (2, 0.0)
    assert rounds(a) == [1, 1, 1] and a.scans_off == (0, 0.0)


def test_when_the_scan_reader_fails_on_every_page_it_is_left_alone(app, scans):
    a = scans(app)
    ScanReader.fails = (3, 4, 5)
    assert rounds(a) == [0, 0, 1] and ScanReader.starts == 4 and "at the moment" in a.log[-1]["text"]


def test_a_document_that_is_removed_while_it_is_read_stops_nothing(app, scans, monkeypatch):
    a = scans(app)
    read = ScanReader.read

    def removed_meanwhile(self, image, **more):
        if a.store.db.execute("SELECT 1 FROM docs WHERE id = 1").fetchone():
            a.store.drop_doc(1)
            raise ConnectionResetError("the connection was closed")
        return read(self, image, **more)
    monkeypatch.setattr(ScanReader, "read", removed_meanwhile)
    assert rounds(a) == [1, 1] and a.scans_off == (0, 0.0) and not a.log


def test_a_scan_whose_file_is_away_waits_until_it_is_back(app, scans, tmp_path):
    a = scans(app)
    (tmp_path / "one.pdf").rename(tmp_path / "away.pdf")
    assert rounds(a) == [0, 1, 1] and ScanReader.starts == 2 and len(a.log) == 1 and "can't be opened" in a.log[0]["text"]
    (tmp_path / "away.pdf").rename(tmp_path / "one.pdf")
    assert rounds(a) == [1, 1, 1]


def test_scans_are_read_without_a_language_model_too(app, scans, monkeypatch):
    a = scans(app)
    a.set("answers", "0")
    a.chat = None
    monkeypatch.setattr(a, "_have_model", lambda model: False)
    assert rounds(a) == [0, 0, 0] and ScanReader.starts == 0
    monkeypatch.setattr(a, "_have_model", lambda model: True)
    assert rounds(a) == [0, 0, 0] and ScanReader.starts == 2 and a.chat is None
    found = {(doc, page) for doc, page in a.store.db.execute("SELECT doc, page FROM passages WHERE text LIKE '%tells of herons%'")}
    assert found == {(1, 1), (1, 2), (2, 1)} and a.all_read == a.store.db.total_changes
    a.set("answers", "1")
    a.try_again()
    assert rounds(a) == [1, 1, 1] and ScanReader.starts == 2


def test_search_only_mode_fetches_the_part_that_reads_scans(app):
    app.set("answers", "0")
    assert app.model("ocr") in app.fetched() and app.model("ocr") not in app.needed() and app.model("chat") not in app.fetched()
