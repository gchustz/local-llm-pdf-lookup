"""The window itself, in Chromium, with stand-ins for the models. Skipped where Playwright has no browser."""
import hashlib
import re
import threading
import time

import numpy as np
import pytest
from test_app import app, filled  # noqa: F401
from test_ingest import pdf
from test_lifecycle import models  # noqa: F401

from pdfrag.search import search
from pdfrag.server import Server

playwright = pytest.importorskip("playwright.sync_api")


class Words:
    """A search model that knows words."""

    def one(self, text):
        v = np.full(768, 1e-3, np.float32)
        for w in re.findall(r"\w{3,}", text.lower()):
            v[int(hashlib.md5(w.encode()).hexdigest(), 16) % 768] += 1
        return v / np.linalg.norm(v)

    texts = lambda self, items: np.stack([self.one(f"{a} {b}") for a, b in items])
    image = lambda self, _: self.one("picture")
    query = lambda self, q: self.one(q)
    free = alive = lambda self, _=None: True
    be = close = lambda self, _=None: None


class Writer:
    sees, ctx = False, 16384
    close = lambda self: None


def written(asked):
    def answer(store, embedder, chat, q, history=(), read_only=True, **_):
        asked.append(q)
        yield {"hits": []}
        cites, marks, text = {}, [], ""
        for n, h in enumerate(search(store, embedder, q, k=3, read_only=read_only)[:1], 1):
            p = h["passages"][0]
            line = p["text"].split("\n")[0]
            cites[n] = {"doc": h["doc"], "page": h["page"], "title": h["title"], "dated": "", "box": p["box"], "quotes": [line], "pictures": []}
            marks.append({"n": n, "parts": [line], "boxes": [], "keys": []})
            text += f"{line} [{n}]"
        yield {"text": text}
        yield {"done": {"text": text, "citations": cites, "marks": marks, "closest": [], "denied": not cites}}
    return answer


@pytest.fixture(scope="module")
def chromium():
    with playwright.sync_playwright() as p:
        try:
            browser = p.chromium.launch(args=["--no-sandbox"])
        except playwright.Error as e:
            pytest.skip(f"no browser: {str(e).splitlines()[0]}")
        yield browser
        browser.close()


class Window:
    def __init__(self, app, browser, asked):
        self.app, self.asked = app, asked
        self.server = Server(app)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.context = browser.new_context(viewport={"width": 1280, "height": 860})
        self.context.set_default_timeout(20000)
        self.page = self.context.new_page()

    def until(self, script, arg=None, seconds=20):
        """Playwright's own wait runs a string as a script, which the page's policy refuses."""
        end = time.time() + seconds
        while time.time() < end:
            if self.page.evaluate(script, arg):
                return
            time.sleep(0.05)
        raise TimeoutError(script)

    def open(self):
        self.page.goto(self.server.url)
        self.until("() => !!state.platform")
        return self.page

    def settle(self, n):
        end = time.time() + 40
        while time.time() < end:
            docs = self.app.library()
            if len(docs) == n and not self.app.jobs.qsize() and not self.app.working and all(d["status"] != "working" for d in docs):
                self.page.evaluate("refresh()")
                return docs
            time.sleep(0.05)
        raise TimeoutError([(d["file"], d["status"]) for d in self.app.library()])

    def ask(self, q):
        self.page.click("#tab-ask")
        self.page.fill("#q", q)
        self.page.press("#q", "Enter")
        self.page.wait_for_selector("#turns .cite:is(button)")

    def shown(self):
        """The picture of the page beside the answer, as the browser drew it."""
        self.until("() => { const i = document.getElementById('page'); return i.complete && i.naturalWidth > 0 && !i.classList.contains('waits'); }")
        return self.pixels("#page")

    def pixels(self, which):
        return self.page.evaluate("""which => { const i = document.querySelector(which), c = document.createElement('canvas'); c.width = i.naturalWidth; c.height = i.naturalHeight;
            const x = c.getContext('2d'); x.drawImage(i, 0, 0); const d = x.getImageData(0, 0, c.width, c.height).data; let n = 0; for (let k = 0; k < d.length; k += 4) if (d[k] < 128) n++; return n; }""", which)


@pytest.fixture
def window(app, chromium, monkeypatch, tmp_path):
    asked = []
    for name, value in {"missing": lambda: [], "server": "llama-server", "_card_trouble": lambda: False, "_size": lambda whole: None, "_enrich_one": lambda: None,
                        "_start_search": lambda: True}.items():
        monkeypatch.setattr(app, name, value)
    monkeypatch.setattr("pdfrag.app.plain.answer", written(asked))
    app.embedder = Words()

    def start():
        app.chat = Writer()
    monkeypatch.setattr(app, "_start_chat", start)
    monkeypatch.setattr(app, "try_again", start)
    app.start()
    w = Window(app, chromium, asked)
    w.folder = tmp_path / "papers"
    w.folder.mkdir()
    yield w
    w.context.close()
    w.server.shutdown()
    w.server.server_close()


def test_a_citation_opens_the_corrected_page_after_refresh_from_file(window):
    f = pdf(window.folder / "sheet.pdf", "The torque of the bolts is 95 newton metres.")
    window.app.add([f])
    page = window.open()
    window.settle(1)
    window.ask("torque of the bolts")
    page.click("#turns .cite")
    before = window.shown()
    pdf(f, "The torque of the bolts is 140 newton metres.\n" + "And this line was not there in the first version of the sheet.\n" * 20)
    page.click("#tab-library")
    page.check("#docs input[type=checkbox]")
    page.click("#again")
    end = time.time() + 30
    while "140" not in " ".join(t for (t,) in window.app.store.db.execute("SELECT text FROM passages")) and time.time() < end:
        time.sleep(0.05)
    window.settle(1)
    window.ask("torque of the bolts is what")
    page.click("#turns .cite")
    assert window.shown() > 3 * before


def test_a_new_document_does_not_get_the_cover_of_a_removed_one(window):
    page = window.open()
    covers = []
    for name, lines in (("full.pdf", 30), ("short.pdf", 1)):
        window.app.add([pdf(window.folder / name, "A line of words on the page of this document.\n" * lines)])
        doc = window.settle(1)[0]
        page.click("#tab-library")
        page.click("#as-covers")
        window.until("name => state.docs.length === 1 && state.docs[0].file === name && document.querySelector('#covers img')?.naturalWidth > 0", name)
        covers.append(window.pixels("#covers img"))
        window.app.remove([doc["id"]])
    assert covers[0] > 5 * covers[1]


def test_an_old_answer_says_that_its_document_has_gone(window):
    window.app.add([pdf(window.folder / "red.pdf", "The bank statement shows a red number.")])
    page = window.open()
    doc = window.settle(1)[0]
    window.ask("bank statement")
    window.app.remove([doc["id"]])
    window.app.add([pdf(window.folder / "blue.pdf", "The lease names a rent of nine hundred.")])
    assert window.settle(1)[0]["id"] != doc["id"]
    page.click("#turns .cite")
    page.wait_for_selector("#notice:has-text('removed or read again')")
    assert page.is_hidden("#viewer")


def test_the_window_says_that_files_wait_for_memory(window, monkeypatch):
    game = [True]

    def size(whole):
        if whole and game:
            (window.app.home / "embedder.log").write_text("out of memory")
            raise OSError("the part that searches could not start")
    monkeypatch.setattr(window.app, "_size", size)
    page = window.open()
    window.app.add([pdf(window.folder / "invoice.pdf", "An invoice for the kitchen.")])
    page.click("#tab-library")
    page.wait_for_selector("#notice:has-text('Adding invoice.pdf is paused: not enough memory is free')", timeout=30000)
    page.wait_for_selector("#docs:has-text('Paused until there is enough memory.')")
    game.clear()
    window.settle(1)
    page.wait_for_selector("#docs tr:not(.queued):has-text('invoice')")
    assert "paused" not in page.inner_text("#notice")


def test_a_document_that_is_read_again_has_one_row_and_can_be_opened_meanwhile(window, monkeypatch):
    page = window.open()
    window.app.add([pdf(window.folder / f"{name}.pdf", f"The {name} chapter tells of a lighthouse.") for name in ("first", "second")])
    window.settle(2)
    window.ask("lighthouse chapter")
    go, texts = threading.Event(), window.app.embedder.texts
    monkeypatch.setattr(window.app.embedder, "texts", lambda items: (go.wait(20), texts(items))[1], raising=False)
    page.click("#tab-library")
    page.check("#all")
    page.click("#again")
    page.wait_for_selector("#docs tr.queued:has-text('Being read again')")
    window.until("() => state.working.what === 'indexing' || state.working.what === 'reading'")
    assert page.locator("#docs tr").count() == 2 and page.inner_text("#count") == "2"
    page.click("#tab-ask")
    page.click("#turns .cite")
    page.wait_for_selector("#viewer:not([hidden])")
    go.set()
    window.settle(2)
    page.click("#tab-library")
    window.until("() => document.querySelectorAll('#docs tr:not(.queued)').length === 2")


def test_another_model_is_downloaded_from_settings_while_the_present_one_answers(models, chromium):
    app, made, started = models
    w = Window(app, chromium, [])
    page = w.open()
    page.on("dialog", lambda d: d.accept())
    page.click("#tab-settings")
    page.click("#set-more summary")
    page.click("#set-model button[value='gemma-4-31b-qat']")
    page.wait_for_selector("#to-come:not([hidden])")
    assert len(made) == 2 and "3.0 GB of 12.0 GB" in page.inner_text("#to-come-state") and app.model("chat") == "gemma-4-12b-qat"
    page.click("#to-come-stop")
    page.wait_for_selector("#to-come-go")
    page.click("#to-come-go")
    page.wait_for_selector("#to-come-stop")
    made[2].arrive.set()
    page.wait_for_selector("#to-come", state="hidden")
    w.until("() => document.querySelector('#set-model input[value=\"gemma-4-31b-qat\"]')?.checked")
    assert started[-1] == "gemma-4-31b-qat"
    w.context.close()
    w.server.shutdown()
    w.server.server_close()


def test_the_first_download_is_exchanged_for_another_only_after_a_question(models, chromium):
    app, made, _ = models
    for path, _ in made[0].want:
        path.unlink(missing_ok=True)
    app.problem = "models"
    app.download()
    w = Window(app, chromium, [])
    page, asked, answer = w.open(), [], ["dismiss", "accept"]
    page.on("dialog", lambda d: (asked.append(d.message), getattr(d, answer.pop(0))()))
    page.click("#tab-settings")
    page.click("#set-more summary")
    page.click("#set-model button[value='gemma-4-31b-qat']")
    w.until("() => !changing")
    time.sleep(0.5)
    assert len(asked) == 1 and "Stop the download" in asked[0]
    assert len(made) == 2 and not made[1].stopping.is_set() and app.model("chat") == "gemma-4-12b-qat"
    page.click("#set-model button[value='gemma-4-31b-qat']")
    w.until("() => state.chat_model === 'gemma-4-31b-qat'")
    assert len(made) == 3 and made[1].stopping.is_set() and "gemma-4-31b-qat" in made[2].names
    w.context.close()
    w.server.shutdown()
    w.server.server_close()


def test_a_download_is_not_stopped_for_a_model_that_is_there_without_a_question(models, chromium):
    app, made, _ = models
    app.set("chat model", "gemma-4-31b-qat")
    for path, _ in made[0].want:
        if app.model("ocr") in str(path):
            path.unlink()
    app.problem = "models"
    app.download()
    w = Window(app, chromium, [])
    page, asked, answer = w.open(), [], ["dismiss", "accept"]
    page.on("dialog", lambda d: (asked.append(d.message), getattr(d, answer.pop(0))()))
    assert page.evaluate("state.chat_models['gemma-4-12b-qat'].fetch") == 0
    page.click("#tab-settings")
    page.click("#set-more summary")
    page.click("#set-model input[value='gemma-4-12b-qat']")
    w.until("() => !changing")
    time.sleep(0.5)
    assert len(asked) == 1 and "Stop the download" in asked[0] and "on this computer already" in asked[0]
    assert len(made) == 2 and not made[1].stopping.is_set() and app.model("chat") == "gemma-4-31b-qat"
    page.click("#set-model input[value='gemma-4-12b-qat']")
    w.until("() => state.chat_model === 'gemma-4-12b-qat'")
    assert len(made) == 3 and made[1].stopping.is_set() and "gemma-4-31b-qat" not in made[2].names
    w.context.close()
    w.server.shutdown()
    w.server.server_close()


def test_titles_in_the_library_can_be_read_at_every_width(window):
    names = ["Rental agreement for the flat in Mill Lane", "Service manual of the washing machine", "Minutes of the owners' meeting in the community hall"]
    window.app.add([pdf(window.folder / f"{n}.pdf", f"{n}. Nothing else is said here.") for n in names])
    page = window.open()
    window.settle(3)
    with window.app.store.writing() as db:
        db.execute("UPDATE docs SET dated = '2023-05-14'")
    page.click("#tab-library")
    page.evaluate("refresh()")
    window.until("() => /2023/.test(document.getElementById('docs').textContent)")
    wide = {}
    for w in (601, 640, 683, 720, 768, 850, 851, 900):
        page.set_viewport_size({"width": w, "height": 800})
        wide[w] = page.evaluate("document.querySelector('#docs tr > :nth-child(2)').clientWidth")
    assert min(wide.values()) >= 170, wide


@pytest.fixture
def starting(window):
    """The language model is still being loaded, until ready() is called."""
    window.app.add([pdf(window.folder / "lease.pdf", "The deposit is two thousand euros.\nThe rent is nine hundred euros.")])
    page = window.open()
    window.settle(1)
    window.app.loading.acquire()
    window.app.chat = None
    window.until("async () => { await refresh(); return !state.ready.answers; }")

    def ready():
        window.app.chat = Writer()
        window.app.loading.release()
    page.fill("#q", "What is the deposit?")
    page.press("#q", "Enter")
    page.wait_for_selector("text=Starting the language model")
    yield window, page, ready
    if window.app.loading.locked():
        window.app.loading.release()


def test_a_question_asked_while_the_model_starts_replaces_the_one_before(starting):
    window, page, ready = starting
    page.fill("#q", "What is the rent?")
    page.press("#q", "Enter")
    window.until("() => document.querySelector('#turns h2').textContent === 'What is the rent?'")
    ready()
    page.wait_for_selector("#turns .cite:is(button)")
    time.sleep(3)
    assert window.asked == ["What is the rent?"] and page.locator("#turns h2").all_inner_texts() == ["What is the rent?"]
    assert page.locator("#earlier li").count() == 0


def test_a_question_can_be_stopped_while_the_model_starts(starting):
    window, page, ready = starting
    page.click("#stop")
    page.wait_for_selector("#turns >> text=Stopped.")
    assert page.is_hidden("#stop") and page.is_visible("#go")
    ready()
    time.sleep(3)
    assert window.asked == []
    window.ask("What is the rent?")
    assert window.asked == ["What is the rent?"]


def test_a_file_that_was_removed_can_be_chosen_again(window):
    f = pdf(window.folder / "lease.pdf", "The deposit is two thousand euros.")
    page = window.open()
    devtools = window.context.new_cdp_session(page)

    def choose():
        """As the browser's own dialog does it: the page only hears of it when the choice is another one than before."""
        box = devtools.send("Runtime.evaluate", {"expression": "document.querySelector('#files')"})["result"]["objectId"]
        devtools.send("DOM.setFileInputFiles", {"files": [str(f)], "objectId": box})
        return window.settle(1)
    (d,) = choose()
    window.app.remove([d["id"]])
    window.settle(0)
    choose()


def test_a_file_that_is_gone_is_named_wherever_it_is_needed(window):
    f = pdf(window.folder / "sheet.pdf", "The torque of the bolts is 95 newton metres.")
    window.app.add([f])
    page = window.open()
    window.settle(1)
    f.rename(window.folder / "moved.pdf")
    page.click("#tab-library")
    page.check("#docs input[type=checkbox]")
    page.click("#again")
    page.wait_for_selector("#picked >> text=was not read again")
    assert str(f) in page.inner_text("#picked")
    window.ask("torque of the bolts")
    page.click("#turns .cite")
    page.wait_for_selector("#viewer-note >> text=no longer at")
    assert str(f) in page.inner_text("#viewer-note")
    page.click("#open")
    page.wait_for_selector("#viewer-note >> text=The file is no longer at")
    assert "Error" not in page.inner_text("#viewer-note")


def stranger():
    """Another local web server, opened in the same browser. Keeps what the browser sends it."""
    import http.server

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            sent.append(str(self.headers))
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<p>A recipe</p>")
        log_message = lambda *_: None
    sent, server = [], http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, sent


def test_no_other_server_is_told_the_token(window):
    window.app.add([pdf(window.folder / "diary.pdf", "The safe code is 4471 and nobody must know.")])
    page = window.open()
    window.settle(1)
    window.ask("safe code")
    other, sent = stranger()
    try:
        aside = window.context.new_page()
        aside.goto(f"http://127.0.0.1:{other.server_port}/")
        assert sent and window.server.token not in "".join(sent) + str(window.context.cookies())
        reached = aside.evaluate("""async a => { const out = []; for (const o of [{}, { credentials: 'include' }, { credentials: 'include', mode: 'no-cors' }])
            out.push(await fetch(a, o).then(r => r.text(), e => '')); return out.join('') + localStorage.length; }""", f"http://127.0.0.1:{window.server.server_port}/api/state")
        assert reached == "0"
    finally:
        other.shutdown()
        other.server_close()
    assert window.server.token not in page.evaluate("location.href")


@pytest.mark.parametrize("storage", ["kept", "refused"])
def test_the_page_works_from_an_address_for_one_visit_and_after_a_reload(window, storage):
    window.app.add([pdf(window.folder / "lease.pdf", "The rent is nine hundred euros.")])
    page = window.page
    if storage == "refused":
        page.add_init_script("Object.defineProperty(window, 'localStorage', { get() { throw new Error('refused'); } })")
    page.goto(window.server.entry())
    window.until("() => !!state.platform")
    window.settle(1)
    for _ in range(3):
        window.ask("rent")
        page.click("#turns .cite")
        assert window.shown() > 50
        page.click("#tab-library")
        page.click("#as-covers")
        window.until("() => { const i = document.querySelector('#covers img'); return i?.complete && i.naturalWidth > 0; }")
        page.reload()
        window.until("() => !!state.platform")
    assert (window.server.token in page.evaluate("location.href")) == (storage == "refused")


def test_the_page_opens_from_a_private_file(window, monkeypatch):
    monkeypatch.setattr("pdfrag.server.TELLS", False)
    monkeypatch.setattr("pdfrag.server.whose", lambda peer: None)
    entry = window.server.entry()
    assert entry.startswith("file:")
    window.page.goto(entry)
    window.page.wait_for_url(f"http://127.0.0.1:{window.server.server_port}/")
    window.until("() => !!state.platform")
    assert not window.server.tickets


def test_a_page_that_is_not_the_apps_own_says_so(window):
    window.page.goto(window.server.url.split("?")[0])
    window.page.wait_for_selector("text=This page is not connected to your library")
    window.open()
    assert window.page.locator("body.stopped").count() == 0
