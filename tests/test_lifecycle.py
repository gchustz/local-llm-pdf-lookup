"""What becomes of the library when files, models and copies of the app come and go."""
import hashlib
import os
import sqlite3
import threading
import time

import pytest
from test_app import app, drain, filled, look, rounds, scans, swapping  # noqa: F401
from test_ingest import pdf, scanned


def until(done, seconds=20):
    return next((True for _ in range(seconds * 20) if done() or time.sleep(0.05)), False)


@pytest.fixture
def working(filled, monkeypatch):
    """The app at work: its own loop, with a stand-in for the search model."""
    app, folder = filled
    for name, value in {"missing": lambda: [], "server": "llama-server", "_start_chat": lambda: None, "_start_search": lambda: True, "_card_trouble": lambda: False}.items():
        monkeypatch.setattr(app, name, value)
    app.embedder.alive, app.embedder.be = lambda: True, lambda whole: None
    return app, folder


def words_of(app):
    return " ".join(t for (t,) in app.store.db.execute("SELECT text FROM passages ORDER BY doc, id"))


def files_of(app):
    return sorted(d["file"] for d in app.library() if d["status"] == "done")


def test_a_file_saved_again_while_it_is_read_is_read_again(working, monkeypatch):
    app, folder = working
    texts, saved = app.embedder.texts, []

    def save(items):
        if not saved:
            saved.append(1)
            pdf(folder / "c.pdf", "The rent is now eleven hundred euros a month.")
            os.utime(folder / "c.pdf", (time.time() + 5, time.time() + 5))
        return texts(items)
    monkeypatch.setattr(app.embedder, "texts", save)
    pdf(folder / "c.pdf", "The rent is nine hundred euros a month.")
    app.start()
    assert until(lambda: "nine hundred" in words_of(app))
    app._looked = 0
    assert until(lambda: "eleven hundred" in words_of(app) and "nine hundred" not in words_of(app))


def test_no_document_gets_the_number_of_a_removed_one(filled):
    app, folder = filled
    last = max(d["id"] for d in app.library())
    app.remove([last])
    app.add([pdf(folder / "new.pdf", "A lease that names a rent of nine hundred.")])
    drain(app)
    assert [d["id"] for d in app.library() if d["file"] == "new.pdf"] == [last + 1]


@pytest.mark.parametrize("name", ["handbook 2023.pdf", "handbook-old.pdf", "handbook (1).pdf", "archive/handbook.pdf", "old handbook.pdf"])
def test_an_old_edition_that_was_renamed_stays_beside_the_new_one(filled, name):
    app, folder = filled
    pdf(folder / "handbook.pdf", "Edition of 2023. The notice period is four weeks.")
    look(app)
    (folder / name).parent.mkdir(exist_ok=True)
    (folder / "handbook.pdf").rename(folder / name)
    pdf(folder / "handbook.pdf", "Edition of 2024. The notice period is eight weeks.")
    os.utime(folder / "handbook.pdf", (1, 1))
    for _ in range(3):
        look(app)
    text = dict(app.store.db.execute("SELECT path, text FROM docs JOIN pages ON doc = docs.id").fetchall())
    assert "2024" in text[str(folder / "handbook.pdf")] and "2023" in text.get(str(folder / name), "") and len(text) == 4


@pytest.mark.parametrize("edited", ["contract backup.pdf", "contract.pdf"])
def test_a_copy_stays_in_the_library_when_the_other_one_is_edited(filled, edited):
    import shutil
    app, folder = filled
    pdf(folder / "contract.pdf", "The first wording of the contract.")
    shutil.copy(folder / "contract.pdf", folder / "contract backup.pdf")
    look(app)
    pdf(folder / edited, "The second wording of the contract.")
    os.utime(folder / edited, (1, 1))
    for _ in range(3):
        look(app)
    assert files_of(app) == ["a.pdf", "b.pdf", "contract backup.pdf", "contract.pdf"]
    text = dict(app.store.db.execute("SELECT path, text FROM docs JOIN pages ON doc = docs.id").fetchall())
    other = ({"contract backup.pdf", "contract.pdf"} - {edited}).pop()
    assert "second" in text[str(folder / edited)] and "first" in text[str(folder / other)]


def test_a_file_that_becomes_a_copy_of_another_leaves_no_old_text(filled):
    import shutil
    app, folder = filled
    shutil.copy(folder / "a.pdf", folder / "b.pdf")
    os.utime(folder / "b.pdf", (1, 1))
    look(app)
    assert files_of(app) == ["a.pdf"] and "document b" not in words_of(app)


@pytest.mark.parametrize("way", ["refresh", "edit", "restart"])
def test_a_book_that_is_left_out_stays_out_while_it_is_read_again(working, monkeypatch, way):
    from pdfrag.ingest import ingest
    from pdfrag.search import search
    app, folder = working
    book = pdf(folder / "novel.pdf", *["The murderer is Colonel Zebra, says the last letter." + " Zebra." * n for n in range(3)])
    look(app)
    novel = next(d["id"] for d in app.library() if d["file"] == "novel.pdf")
    app.set_read([novel], False)
    shown, texts = [], app.embedder.texts
    monkeypatch.setattr("pdfrag.ingest.BATCH", 1)

    def peek(items):
        shown.append([h["title"] for h in search(app.store, None, "Colonel Zebra", k=5)])
        return texts(items)
    monkeypatch.setattr(app.embedder, "texts", peek)
    if way == "refresh":
        app.index_again([novel])
    else:
        pdf(book, *["The murderer is Colonel Zebra, says the very last letter." + " Zebra." * n for n in range(3)])
        os.utime(book, (1, 1))
        app._watch(every=0)
    if way == "restart":
        with pytest.raises(InterruptedError):
            ingest(app.store, app.embedder, book, lambda done, total, what: (_ for _ in ()).throw(InterruptedError()) if what == "indexing" else None)
    drain(app)
    assert len(shown) >= 3 and not any(shown)
    assert [d["read"] for d in app.library() if d["file"] == "novel.pdf"] == [False]


def test_the_switch_of_a_waiting_file_holds_when_it_is_read(filled):
    app, folder = filled
    for read in (False, True):
        pdf(folder / "a.pdf", f"Document a says something else now: {read}.")
        os.utime(folder / "a.pdf", (1 + read, 1 + read))
        app._watch(every=0)
        app.set_read_waiting(str(folder / "a.pdf"), read)
        drain(app)
        assert [d["read"] for d in app.library() if d["file"] == "a.pdf"] == [read]


def test_adding_can_be_cancelled_while_the_file_is_being_opened(working):
    app, folder = working
    opening, go = threading.Event(), threading.Event()
    app.embedder.be = lambda whole: whole and (opening.set(), go.wait(10))
    app.start()
    wrong = pdf(folder / "wrong.pdf", "Nobody wants this file in the library.")
    app.add([wrong])
    assert opening.wait(10) and app.state()["working"]["what"] == "opening"
    app.cancel(str(wrong))
    go.set()
    assert until(lambda: not app.state()["working"]) and not app.state()["waiting"]
    assert files_of(app) == ["a.pdf", "b.pdf"] and app.log[-1]["text"] == "wrong.pdf was not added."
    app._looked = 0
    assert not until(lambda: "wrong.pdf" in files_of(app), 3)


@pytest.fixture
def short_of_memory(working):
    app, folder = working
    (app.home / "embedder.log").write_text("ggml_backend_cuda: failed to allocate CUDA0 buffer")
    game = [True]

    def be(whole):
        if whole and game:
            raise RuntimeError("llama-server stopped with code 1")
    app.embedder.be = be
    return app, folder, game


def test_files_wait_while_memory_is_short(short_of_memory):
    app, folder, game = short_of_memory
    app.set("folders", "[]")
    app.start()
    files = [pdf(folder / f"invoice {n}.pdf", f"Invoice number {n} for the kitchen.") for n in range(3)]
    app.add(files)
    assert until(lambda: app.log and "interrupted" in app.log[-1]["text"] or (app.state().get("short") or {}).get("tries", 0) > 2, 30)
    s = app.state()
    assert [w["file"] for w in s["waiting"]] == [f.name for f in files] and "enough free memory" in s["short"]["why"]
    app.cancel(str(files[0]))
    game.clear()
    assert until(lambda: files_of(app) == ["a.pdf", "b.pdf", "invoice 1.pdf", "invoice 2.pdf"], 30) and app.state()["short"] is None


def test_a_file_whose_drive_is_gone_says_so_and_can_be_tried_again(working):
    app, folder = working
    drive = folder.parent / "drive"
    drive.mkdir()
    paper = pdf(drive / "paper.pdf", "A paper that is kept on another drive.")
    app.add([paper])
    drive.rename(folder.parent / "unplugged")
    app.start()
    assert until(lambda: [d["status"] for d in app.library() if d["file"] == "paper.pdf"] == ["failed"])
    row = next(d for d in app.library() if d["file"] == "paper.pdf")
    assert "drive is not connected" in row["note"]
    (folder.parent / "unplugged").rename(drive)
    app.index_again([row["id"]])
    assert until(lambda: files_of(app) == ["a.pdf", "b.pdf", "paper.pdf"]) and len(app.library()) == 3


def test_a_waiting_file_that_was_deleted_from_a_watched_folder_leaves_no_row(working):
    app, folder = working
    app.add([pdf(folder / "c.pdf", "A third document.")])
    (folder / "c.pdf").unlink()
    app.start()
    assert until(lambda: app.log and app.log[-1]["text"].startswith("c.pdf")) and files_of(app) == ["a.pdf", "b.pdf"] and len(app.library()) == 2


def test_refresh_from_file_keeps_the_document_until_the_new_reading_is_done(short_of_memory):
    app, folder, game = short_of_memory
    before = {d["file"]: d["id"] for d in app.library()}
    app.set_read([before["b.pdf"]], False)
    app.start()
    app.index_again(before.values())
    assert until(lambda: app.log and "interrupted" in app.log[-1]["text"] or (app.state().get("short") or {}).get("tries", 0) > 2, 30)
    assert {d["file"]: d["id"] for d in app.library()} == before
    s = app.state()
    assert [d["status"] for d in s["docs"]] == ["done", "done"] and [bool(w["again"]) for w in s["waiting"]] == [True, True]
    game.clear()
    assert until(lambda: not app.state()["waiting"], 30)
    assert files_of(app) == ["a.pdf", "b.pdf"] and not {d["id"] for d in app.library()} & set(before.values())
    assert {d["file"]: d["read"] for d in app.library()} == {"a.pdf": True, "b.pdf": False} and app.store.again() == {}


def test_a_refresh_survives_a_restart_and_a_reading_that_was_broken_off(working, monkeypatch):
    from pdfrag.app import App
    from pdfrag.ingest import ingest
    app, folder = working
    a = next(d["id"] for d in app.library() if d["file"] == "a.pdf")
    app.index_again([a])
    with pytest.raises(InterruptedError):
        ingest(app.store, app.embedder, folder / "a.pdf", lambda *_: (_ for _ in ()).throw(InterruptedError()))
    assert sorted((d["file"], d["status"]) for d in app.library()) == [("a.pdf", "done"), ("a.pdf", "working"), ("b.pdf", "done")]
    later = App(app.home)
    assert later.unfinished() == [str(folder / "a.pdf")]
    for path in later.unfinished():
        later.jobs.put(path)
    assert [w["file"] for w in later.state()["waiting"]] == ["a.pdf"] and len(later.state()["docs"]) == 2
    later.embedder = app.embedder
    drain(later)
    assert files_of(later) == ["a.pdf", "b.pdf"] and len(later.library()) == 2 and a not in [d["id"] for d in later.library()]
    later.close()


def test_a_refresh_can_be_cancelled_and_the_document_stays(working):
    app, folder = working
    before = [d["id"] for d in app.library()]
    app.index_again(before)
    app.cancel(str(folder / "a.pdf"))
    assert [w["file"] for w in app.state()["waiting"]] == ["b.pdf"]
    begun, go, texts = threading.Event(), threading.Event(), app.embedder.texts
    app.embedder.texts = lambda items: (begun.set(), go.wait(10), texts(items))[2]
    app.start()
    assert begun.wait(10)
    app.cancel(str(folder / "b.pdf"))
    go.set()
    assert until(lambda: not app.state()["waiting"] and not app.working) and [d["id"] for d in app.library()] == before
    assert "b.pdf was not read again." in [entry["text"] for entry in app.log]
    app._looked = 0
    pdf(folder / "a.pdf", "Document a was changed after all of that.")
    os.utime(folder / "a.pdf", (1, 1))
    assert until(lambda: "changed after all" in words_of(app))


def test_a_document_that_is_removed_during_its_refresh_is_gone(working):
    app, folder = working
    app.index_again([d["id"] for d in app.library()])
    app.remove([d["id"] for d in app.library()])
    app.start()
    assert not app.state()["waiting"] and not until(lambda: app.library(), 2)


@pytest.mark.parametrize("change", ["removed", "replaced"])
def test_an_answer_is_finished_when_its_document_goes_meanwhile(filled, change):
    from test_answer import Chat
    app, folder = filled
    pdf(folder / "pump.pdf", "The pump delivers forty litres per minute.")
    look(app)
    (pump,) = [d["id"] for d in app.library() if d["file"] == "pump.pdf"]

    class Slow(Chat):
        def stream(self, messages):
            if change == "removed":
                threading.Thread(target=app.remove, args=([pump],)).start()
            else:
                pdf(folder / "pump.pdf", "The pump delivers sixty litres per minute since May.")
                threading.Thread(target=look, args=(app,)).start()
            assert until(lambda: elsewhere(app, "SELECT count(*) FROM docs WHERE id = ?", pump) == 0)
            yield from super().stream(messages)
    Slow.close = lambda self: None
    app.chat, app.mode = Slow("The pump delivers forty litres per minute [1]."), None
    done = [e["done"] for e in app.ask("How much does the pump deliver per minute?") if "done" in e][-1]
    assert "forty litres" in done["text"] and [c["doc"] for c in done["citations"].values()] == [pump]
    assert pump not in [d["id"] for d in app.library()]


def elsewhere(app, question, *values):
    out = []
    t = threading.Thread(target=lambda: out.append(app.store.db.execute(question, values).fetchone()[0]))
    t.start()
    t.join()
    return out[0]


@pytest.fixture
def models(app, monkeypatch, tmp_path):
    """Tiny model files; a download is done when its `arrive` is set."""
    from pdfrag import app as module

    class Download:
        def __init__(self, folder, want, names):
            self.want = [(folder / m / f["name"], f["size"]) for m in names for f in want[m]["files"]]
            self.names, self.arrive, self.stopping, self.now = names, threading.Event(), threading.Event(), threading.Event()
            self.thread = threading.Thread(target=self.run, daemon=True)
            self.thread.start()
            made.append(self)

        def run(self):
            while not self.stopping.wait(0.02):
                if self.arrive.is_set():
                    for path, size in self.want:
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes(b"x" * size)
                    return

        def state(self):
            what = "stopped" if self.stopping.is_set() else "downloading" if self.thread.is_alive() else "done"
            return {"have": 3e9, "total": 12e9, "what": what, "error": "", "file": "", "again": 0, "seconds_left": 600}
    made, tiny = [], {m: {**x, "files": [{**f, "size": 3} for f in x["files"]]} for m, x in module.manifest().items()}
    monkeypatch.setattr(module, "manifest", lambda: tiny)
    monkeypatch.setattr(module.fetch, "Download", Download)
    monkeypatch.setattr(module, "card_memory", lambda _: 24576)
    app.models, app.server = tmp_path / "models", tmp_path / "llama-server"
    app.set("chat model", "gemma-4-12b-qat")
    started = []

    def start():
        started.append(app.model("chat"))
        app.chat = type("Chat", (), {"close": lambda self: None, "sees": False, "ctx": 16384})()
    monkeypatch.setattr(app, "_start_chat", start)
    app.embedder = type("Finder", (), {"close": lambda self: None})()
    app.download()
    made[0].arrive.set()
    made[0].thread.join(5)
    app.try_again()
    assert until(lambda: started == ["gemma-4-12b-qat"]) and not app.missing()
    return app, made, started


def test_a_model_that_is_downloaded_later_starts_when_it_is_there(models):
    app, made, started = models
    present = app.chat
    app.choose("chat model", "gemma-4-31b-qat", fetch=True)
    assert len(made) == 2 and "gemma-4-31b-qat" in made[1].names
    assert app.chat is present and app.model("chat") == "gemma-4-12b-qat" and app.state()["next_model"] == "gemma-4-31b-qat"
    app.download(stop=True)
    made[1].thread.join(5)
    time.sleep(0.2)
    assert app.model("chat") == "gemma-4-12b-qat" and app.chat is present
    app.download()
    assert "gemma-4-31b-qat" in made[2].names
    made[2].arrive.set()
    assert until(lambda: started[1:] == ["gemma-4-31b-qat"] and app.chat is not None)
    assert app.model("chat") == "gemma-4-31b-qat" and not app.state()["next_model"]


def test_the_present_model_can_be_kept_after_all(models):
    app, made, started = models
    present = app.chat
    app.choose("chat model", "gemma-4-31b-qat", fetch=True)
    app.choose("chat model", "gemma-4-12b-qat")
    assert made[1].stopping.is_set() and not app.state()["next_model"] and app.chat is present and app.model("chat") == "gemma-4-12b-qat"
    time.sleep(0.2)
    assert started == ["gemma-4-12b-qat"]


@pytest.mark.parametrize("there", [True, False])
def test_a_model_that_was_being_downloaded_when_the_app_was_closed(models, monkeypatch, there):
    from pdfrag.app import App
    app, made, _ = models
    app.choose("chat model", "gemma-4-31b-qat", fetch=True)
    made[1].stopping.set()
    made[1].thread.join(5)
    if there:
        for path, size in made[1].want:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x" * size)
    later = App(app.home)
    later.models = app.models
    monkeypatch.setattr(later, "_run", lambda: None)
    later.start()
    assert (later.model("chat"), later.state()["next_model"]) == (("gemma-4-31b-qat", "") if there else ("gemma-4-12b-qat", "gemma-4-31b-qat"))
    assert len(made) == 2 and not later.missing()
    later.close()


def test_a_library_of_an_earlier_version_opens_and_goes_on_counting(filled):
    from pdfrag.app import App
    app, folder = filled
    app.store.close()
    old = sqlite3.connect(app.home / "library.db")
    old.execute("DELETE FROM settings WHERE name IN ('last doc', 'again', 'next model')")
    old.execute("UPDATE docs SET id = 40 WHERE path LIKE '%b.pdf'")
    old.execute("UPDATE passages SET doc = 40 WHERE doc = 2")
    old.execute("UPDATE pages SET doc = 40 WHERE doc = 2")
    old.commit()
    old.close()
    later = App(app.home)
    later.embedder = app.embedder
    assert {d["file"]: d["id"] for d in later.library()} == {"a.pdf": 1, "b.pdf": 40} and later.state()["next_model"] == ""
    later.add([pdf(folder / "c.pdf", "A lease that names a rent of nine hundred.")])
    drain(later)
    later.remove([41])
    later.index_again([1])
    drain(later)
    assert {d["file"]: d["id"] for d in later.library()} == {"a.pdf": 42, "b.pdf": 40}
    later.close()


def test_a_page_is_never_drawn_from_a_file_that_took_the_place_of_its_own(filled, monkeypatch):
    from pdfrag.reader import ReaderError
    app, folder = filled
    a = next(d["id"] for d in app.library() if d["file"] == "a.pdf")
    own, read, digest = (folder / "a.pdf").read_bytes(), [], hashlib.file_digest
    monkeypatch.setattr("pdfrag.store.hashlib.file_digest", lambda f, name: (read.append(f.name), digest(f, name))[1])
    drawn = app.picture(a, 1)
    assert not read
    pdf(folder / "a.pdf", "Another lease altogether, with another rent.")
    for look_at in (lambda: app.picture(a, 1), lambda: app.cover(a)):
        with pytest.raises(ReaderError):
            look_at()
    assert len(read) == 1 and not (app.home / "covers").exists()
    assert app.place(a, 1, ["This is document a with a few words on its only page."])["boxes"] == []
    (folder / "a.pdf").write_bytes(own)
    assert app.picture(a, 1) == drawn and app.picture(a, 1) == drawn and len(read) == 2 and app.cover(a)


def test_a_file_replaced_while_its_page_is_drawn_is_not_shown(filled, monkeypatch):
    from pdfrag.reader import ReaderError
    app, folder = filled
    a, use = next(d["id"] for d in app.library() if d["file"] == "a.pdf"), app.readers.use
    monkeypatch.setattr(app.readers, "use", lambda path, do: (pdf(path, "Another lease altogether, with another rent."), use(path, do))[1])
    with pytest.raises(ReaderError):
        app.picture(a, 1)


@pytest.mark.parametrize("answers", ["1", "0"])
@pytest.mark.parametrize("when", ["before", "meanwhile"])
def test_a_scan_is_not_read_from_a_file_that_took_the_place_of_its_own(app, scans, monkeypatch, tmp_path, answers, when):
    from pdfrag import enrich
    a = scans(app)
    a.set("answers", answers)
    monkeypatch.setattr(a, "_have_model", lambda model: True)
    own, info, there = (tmp_path / "one.pdf").read_bytes(), enrich.Reader.scan_info, []

    def replace():
        there.append(1)
        scanned(tmp_path / "one.pdf", ["\n".join(["Another book."] * 7)] * 2)
    if when == "before":
        replace()
    monkeypatch.setattr(enrich.Reader, "scan_info", lambda self, page: (there or replace(), info(self, page))[1])
    rounds(a)
    texts = lambda: [t for (t,) in a.store.db.execute("SELECT text FROM pages WHERE doc = 1 ORDER BY page")]
    assert not any("lines" in t for t in texts()) and any("changed since it was read" in x["text"] for x in a.log)
    assert a.store.db.execute("SELECT enriched FROM docs WHERE id = 1").fetchone() == (0,)
    (tmp_path / "one.pdf").write_bytes(own)
    os.utime(tmp_path / "one.pdf", (1, 1))
    a.all_read = None
    rounds(a)
    assert "3 lines" in texts()[0] and "4 lines" in texts()[1]


def test_an_edition_that_is_left_out_stays_out_when_it_is_renamed_and_a_new_one_takes_its_name(filled):
    app, folder = filled
    pdf(folder / "manual.pdf", "Edition of 2023. The notice period is four weeks.")
    look(app)
    old = next(d["id"] for d in app.library() if d["file"] == "manual.pdf")
    app.set_read([old], False)
    (folder / "manual.pdf").rename(folder / "z-archive.pdf")
    pdf(folder / "manual.pdf", "Edition of 2024. The notice period is eight weeks.")
    os.utime(folder / "manual.pdf", (1, 1))
    assert look(app) == ["manual.pdf", "z-archive.pdf"]
    assert [(d["id"], d["read"]) for d in app.library() if d["file"] == "z-archive.pdf"] == [(old, False)] and len(app.library()) == 4


@pytest.mark.parametrize("way", ["refresh", "add"])
def test_a_renamed_edition_keeps_its_number_and_its_mark_when_the_folder_was_not_looked_at_yet(filled, way):
    app, folder = filled
    manual = pdf(folder / "manual.pdf", "Edition of 2023. The notice period is four weeks.")
    look(app)
    old = next(d["id"] for d in app.library() if d["file"] == "manual.pdf")
    app.set_read([old], False)
    manual.rename(folder / "archive.pdf")
    pdf(manual, "Edition of 2024. The notice period is eight weeks.")
    os.utime(manual, (1, 1))
    app.index_again([old]) if way == "refresh" else app.add([manual])
    assert drain(app) == ["manual.pdf"]
    assert [(d["id"], d["read"]) for d in app.library() if d["file"] == "archive.pdf"] == [(old, False)]
    assert look(app) == [] and files_of(app) == ["a.pdf", "archive.pdf", "b.pdf", "manual.pdf"]


@pytest.mark.parametrize("when", ["read", "written"])
def test_removing_a_scan_while_it_is_read_without_a_language_model_stops_nothing(app, scans, monkeypatch, when):
    from pdfrag import app as module
    a = scans(app)
    a.set("answers", "0")
    monkeypatch.setattr(a, "_have_model", lambda model: True)
    rescan = module.rescan

    def removed(*_):
        if a.store.db.execute("SELECT 1 FROM docs WHERE id = 1").fetchone():
            a.remove([1], forget=False)
            return True

    def opening(path):
        if removed():
            raise module.ReaderError("the PDF reader crashed")
        return module.Reader(path)
    if when == "read":
        monkeypatch.setattr("pdfrag.enrich.Reader", opening)
    else:
        monkeypatch.setattr(module, "rescan", lambda *args: (removed(), rescan(*args)))
    rounds(a)
    assert "5 lines" in " ".join(t for (t,) in a.store.db.execute("SELECT text FROM pages WHERE doc = 2")) and not a.log and a.working == {}


def test_a_scan_on_a_drive_that_comes_back_is_read_without_a_language_model(app, scans, monkeypatch, tmp_path):
    a = scans(app)
    a.set("answers", "0")
    monkeypatch.setattr(a, "_have_model", lambda model: True)
    (tmp_path / "one.pdf").rename(tmp_path / "away.pdf")
    rounds(a)
    assert a.all_read == a.store.db.total_changes and len(a.log) == 1
    (tmp_path / "away.pdf").rename(tmp_path / "one.pdf")
    rounds(a)
    assert "3 lines" in " ".join(t for (t,) in a.store.db.execute("SELECT text FROM pages WHERE doc = 1")) and a.all_read == a.store.db.total_changes


def test_a_locked_scan_is_read_without_a_language_model_once_it_is_unlocked(app, scans, monkeypatch, tmp_path):
    from pdfrag import reader
    a = scans(app)
    a.set("answers", "0")
    monkeypatch.setattr(reader, "KEYS", {})
    monkeypatch.setattr("pdfrag.app.KEYS", reader.KEYS)
    monkeypatch.setattr(a, "_have_model", lambda model: True)
    a.store.mark_locked(a.store.db.execute("SELECT sha256 FROM docs WHERE id = 1").fetchone()[0])
    text = lambda: " ".join(t for (t,) in a.store.db.execute("SELECT text FROM pages WHERE doc = 1"))
    rounds(a)
    assert "3 lines" not in text() and a.all_read == a.store.db.total_changes
    assert a.unlock(1, "secret") == 1
    rounds(a)
    assert "3 lines" in text()


def test_a_scan_that_failed_is_tried_again_after_a_restart_on_a_level_that_swaps(swapping):
    from pdfrag.app import App
    app, _ = swapping
    with app.store.writing() as db:
        db.execute("UPDATE docs SET enriched = 1")
        db.execute("UPDATE pages SET status = 'ocr', close = 2 WHERE doc = 1")
    again = App(app.home)
    again.models, again.embedder = app.models, app.embedder
    again._start_chat()
    assert again.mode == "pictures" and again._next_doc()[0] == 1
    with again.store.writing() as db:
        db.execute("UPDATE docs SET enriched = 1")
    again._swap_check()
    assert again.mode == "answers"
    again.close()


@pytest.mark.parametrize("read", [True, False])
def test_in_answers_changed_during_a_refresh_holds_afterwards(working, monkeypatch, read):
    app, folder = working
    a = next(d["id"] for d in app.library() if d["file"] == "a.pdf")
    app.set_read([a], not read)
    texts, changed = app.embedder.texts, []
    monkeypatch.setattr(app.embedder, "texts", lambda items: (changed or changed.append(app.set_read([a], read)), texts(items))[1])
    app.start()
    app.index_again([a])
    assert until(lambda: changed and not app.state()["waiting"] and not app.working)
    assert [(d["id"] != a, d["read"]) for d in app.library() if d["file"] == "a.pdf"] == [(True, read)]


@pytest.mark.parametrize("when", ["taken", "finished", "failing", "waiting twice"])
def test_a_document_that_is_removed_at_any_moment_of_its_refresh_is_gone(working, monkeypatch, when):
    app, folder = working
    a = next(d["id"] for d in app.library() if d["file"] == "a.pdf")
    changed, finish, texts, removed = app._changed, app.store.finish_doc, app.embedder.texts, []

    def remove():
        if not removed:
            removed.append(1)
            app.remove([a])
            return True

    def failing(items):
        if remove():
            raise OSError("the search model is gone")
        return texts(items)
    app.start()
    if when in ("taken", "waiting twice"):
        monkeypatch.setattr(app, "_changed", lambda path: (remove(), changed(path))[1])
    elif when == "finished":
        monkeypatch.setattr(app.store, "finish_doc", lambda *args, **more: (remove(), finish(*args, **more))[1])
    else:
        monkeypatch.setattr(app.embedder, "texts", failing)
    if when == "waiting twice":
        app.jobs.put(str(folder / "a.pdf"))
    app.index_again([a])
    assert until(lambda: removed and not app.state()["waiting"] and not app.working)
    app._looked = 0
    until(lambda: files_of(app) != ["b.pdf"], 3)
    assert files_of(app) == ["b.pdf"] and not app.store.again() and len(app.library()) == 1, list(app.log)


@pytest.mark.parametrize("edited", [False, True])
@pytest.mark.parametrize("when", ["at once", "later"])
@pytest.mark.parametrize("what", ["remove", "leave out"])
def test_a_change_that_still_names_the_number_from_before_the_refresh_is_made(working, monkeypatch, what, when, edited):
    app, folder = working
    a = next(d["id"] for d in app.library() if d["file"] == "a.pdf")
    if edited:
        pdf(folder / "a.pdf", "Document a says something else since yesterday.")
    change, finish, made = (lambda: app.remove([a])) if what == "remove" else (lambda: app.set_read([a], False)), app.store._give_way, []

    def at_once(*args):
        if when == "at once" and not made:
            made.append(change())
        finish(*args)
    monkeypatch.setattr(app.store, "_give_way", at_once)
    app.index_again([a])
    app.start()
    assert until(lambda: not app.state()["waiting"] and not app.working and not app.again)
    if when == "later":
        change()
    left = [(d["file"], d["read"]) for d in app.library()]
    assert left == ([("b.pdf", True)] if what == "remove" else [("a.pdf", False), ("b.pdf", True)])
    pdf(folder / "a.pdf", "Document a was changed after all of that.")
    os.utime(folder / "a.pdf", (1, 1))
    app._looked = 0
    assert until(lambda: "changed after all" in words_of(app), 4) == (what != "remove")


def test_a_file_whose_reading_was_cancelled_is_watched_again_after_a_refresh(filled):
    app, folder = filled
    a = next(d["id"] for d in app.library() if d["file"] == "a.pdf")
    for n, text in enumerate(("Document a, second wording.", "Document a, third wording."), 1):
        pdf(folder / "a.pdf", text)
        os.utime(folder / "a.pdf", (n, n))
        if n == 1:
            app._watch(every=0)
            app.cancel(str(folder / "a.pdf"))
            assert look(app) == []
            app.index_again([a])
            assert drain(app) == ["a.pdf"]
    assert look(app) == ["a.pdf"] and "third wording" in words_of(app)


@pytest.mark.parametrize("when", ["opened", "read"])
def test_a_file_replaced_after_its_checksum_was_taken_is_read_anew(working, monkeypatch, when):
    from pdfrag import ingest
    app, folder = working
    app._looked, replaced = time.time() + 999, []

    class Reader(ingest.Reader):
        def __init__(self, path):
            self.replace(path, "opened")
            super().__init__(path)

        def page(self, i):
            self.replace(self.path, "read")
            return super().page(i)

        def replace(self, path, at):
            if at == when and not replaced:
                replaced.append(path)
                pdf(folder / "new.pdf", "The second wording of the contract, which is longer.").replace(path)
    monkeypatch.setattr(ingest, "Reader", Reader)
    contract = pdf(folder / "contract.pdf", "The first wording of the contract.")
    app.start()
    app.add([contract])
    assert until(lambda: "contract.pdf" in files_of(app) and not app.working)
    assert app.store.db.execute("SELECT sha256 FROM docs WHERE path = ?", (str(contract),)).fetchall() == [(hashlib.sha256(contract.read_bytes()).hexdigest(),)]
    assert "second wording" in words_of(app) and "first wording" not in words_of(app) and len(app.library()) == 3


def test_a_document_that_is_removed_while_its_refresh_is_asked_for_does_not_come_back(filled, monkeypatch):
    from pdfrag import document
    app, folder = filled
    a = next(d["id"] for d in app.library() if d["file"] == "a.pdf")
    title, removing = document.shown_title, threading.Thread(target=app.remove, args=([a],))

    def shown(*args):
        if not removing.ident:
            removing.start()
            removing.join(1)
        return title(*args)
    monkeypatch.setattr(document, "shown_title", shown)
    app.index_again([a])
    removing.join(20)
    drain(app)
    assert files_of(app) == ["b.pdf"] and app.index_again([a]) == []
