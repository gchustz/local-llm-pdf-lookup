"""Who gets into the app's web server, and what a second start of the program does."""
import json
import os
import pathlib
import re
import subprocess
import sys
import threading
import time
import types
import urllib.error
import urllib.request

import pytest
from test_app import app, filled  # noqa: F401

from pdfrag import server as module
from pdfrag.server import Server

SRC = str(pathlib.Path(module.__file__).parents[1])


@pytest.fixture
def server(filled):
    s = Server(filled[0])
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s
    s.shutdown()
    s.server_close()


def ask(url, body=None, **headers):
    data = None if body is None else json.dumps(body).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data, {"Content-Type": "application/json", **headers}), timeout=20) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def address_in(entry):
    """Where a browser ends up that is started with this."""
    if not entry.startswith("file:"):
        return entry
    return re.search(r"url=([^\"]+)", pathlib.Path(urllib.request.url2pathname(entry.removeprefix("file://"))).read_text())[1]


def signed_in(url, **way):
    code, body = ask(url.split("?")[0] + "api/session", way or dict([url.split("?")[1].split("=", 1)]))
    return json.loads(body) if code == 200 else None


def test_a_cookie_opens_nothing_and_none_is_given_out(server):
    base = server.url.split("?")[0]
    assert ask(base + "api/state", Cookie=f"pdfrag={server.token}")[0] == 403
    with urllib.request.urlopen(server.url) as r:
        assert server.token not in str(r.headers) and server.token.encode() not in r.read()


def test_the_address_for_a_browser_works_once(server, monkeypatch):
    first, late = address_in(server.entry()), address_in(server.entry())
    assert server.token not in first
    got = signed_in(first)
    assert got["token"] == server.token and signed_in(first) is None
    assert ask(first.split("?")[0] + "api/state", **{"X-Pdfrag": got["token"]})[0] == 200
    assert ask(late.replace("/?", "/api/state?"))[0] == 403
    monkeypatch.setattr(module.time, "monotonic", lambda now=time.monotonic(): now + 3600)
    assert signed_in(late) is None
    assert signed_in(server.url, ticket="", token="wrong") is None and signed_in(server.url)["token"] == server.token


def test_another_user_of_the_computer_can_not_use_the_address(server, monkeypatch):
    monkeypatch.setattr(module, "TELLS", True, raising=False)
    address = server.entry()
    for user in (65000, None):
        monkeypatch.setattr(module, "whose", lambda peer: user)
        assert signed_in(address) is None
    monkeypatch.setattr(module, "whose", lambda peer: os.getuid())
    assert signed_in(address)


def test_where_nobody_tells_whose_a_connection_is_the_address_stands_in_a_private_file(server, monkeypatch):
    monkeypatch.setattr(module, "TELLS", False, raising=False)
    monkeypatch.setattr(module, "whose", lambda peer: None)
    first, unused = server.entry(), server.entry()
    page, other = (pathlib.Path(urllib.request.url2pathname(e.removeprefix("file://"))) for e in (first, unused))
    address = address_in(first)
    assert address.split("ticket=")[1] not in first and "ticket" not in first
    if os.name != "nt":
        assert page.stat().st_mode & 0o777 == 0o600
    assert signed_in(address) and signed_in(address) is None and not page.exists() and other.exists()
    server.server_close()
    assert not other.exists()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="only Linux tells whose a connection is")
def test_the_user_at_the_other_end_of_a_connection_is_known():
    import socket
    with socket.create_server(("127.0.0.1", 0)) as s, socket.create_connection(s.getsockname()) as c:
        assert module.whose(c.getsockname()) == os.getuid()
    assert module.whose(("127.0.0.1", 1)) is None


def test_the_key_of_the_pictures_opens_nothing_else(server):
    base, key = server.url.split("?")[0], signed_in(server.url)["pictures"]
    doc = server.app.library()[0]["id"]
    code, png = ask(f"{base}api/page?doc={doc}&page=1&key={key}")
    assert code == 200 and png.startswith(b"\x89PNG") and ask(f"{base}api/cover?doc={doc}&key={key}")[0] == 200
    assert ask(f"{base}api/page?doc={doc}&page=1")[0] == ask(f"{base}api/page?doc={doc}&page=1&key=wrong")[0] == 403
    for path in ("api/state", f"api/text?doc={doc}&page=1", "api/session"):
        assert ask(f"{base}{path}{'&' if '?' in path else '?'}key={key}", **{"X-Pdfrag": key})[0] == 403
        assert ask(f"{base}{path}?token={key}")[0] == 403
    assert ask(f"{base}api/remove?key={key}", {"ids": [doc]})[0] == 403


@pytest.mark.skipif(sys.platform == "win32", reason="the browser is a shell script")
def test_the_command_line_of_the_browser_does_not_open_the_library_again(tmp_path):
    seen, browser = tmp_path / "seen", tmp_path / "browser"
    browser.write_text(f'#!/bin/sh\nprintf %s "$*" > "{seen}.part"\nmv "{seen}.part" "{seen}"\n')
    browser.chmod(0o755)
    p = subprocess.Popen([sys.executable, "-m", "pdfrag", "--browser"], stdout=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": SRC, "PDFRAG_HOME": str(tmp_path / "home"), "BROWSER": f"{browser} %s"})
    try:
        own = p.stdout.readline().strip()
        end = time.time() + 20
        while not seen.exists() and time.time() < end:
            time.sleep(0.05)
        shown = seen.read_text()
        assert signed_in(own) and signed_in(own)["token"] not in shown
        address = address_in(shown)
        assert signed_in(address) and signed_in(address) is None
    finally:
        p.terminate()
        p.wait(20)


@pytest.fixture
def start(tmp_path):
    """Starts the real program, on one data folder."""
    def run(*args, home="home"):
        p = subprocess.Popen([sys.executable, "-m", "pdfrag", *map(str, args)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=tmp_path,
                             env={**os.environ, "PYTHONPATH": SRC, "PDFRAG_HOME": str(tmp_path / home), "BROWSER": "true"})
        running.append(p)
        return p
    running = []
    yield run
    for p in running:
        p.kill()
        p.communicate()


def state_of(address):
    base, token = address.strip().split("?token=")
    return json.loads(ask(base + "api/state", **{"X-Pdfrag": token})[1])


def test_a_second_start_hands_its_files_to_the_first(start, tmp_path):
    from test_ingest import pdf
    pdf(tmp_path / "lease.pdf", "The rent is nine hundred euros.")
    first = start("--no-open")
    address = first.stdout.readline()
    assert state_of(address)["docs"] == []
    second = start("--no-open", "lease.pdf")
    assert second.communicate(timeout=30)[0] == address and second.returncode == 0
    assert [w["file"] for w in state_of(address)["waiting"]] == ["lease.pdf"] and first.poll() is None


def test_two_starts_at_the_same_time_leave_one_copy(start):
    both = [start("--no-open"), start("--no-open")]
    addresses = [p.stdout.readline() for p in both]
    assert addresses[0] == addresses[1] and addresses[0]
    end = time.time() + 20
    while time.time() < end and all(p.poll() is None for p in both):
        time.sleep(0.05)
    assert sorted(p.poll() is None for p in both) == [False, True]


@pytest.mark.parametrize("ending", ["terminate", "kill"])
def test_the_app_starts_again_after_it_was_closed_or_killed(start, ending):
    first = start("--no-open")
    address = first.stdout.readline()
    getattr(first, ending)()
    second = start("--no-open")
    again = second.stdout.readline()
    assert again.startswith("http") and again != address and state_of(again)["docs"] == [] and second.poll() is None


def test_server_mode_does_not_start_beside_the_open_app(start):
    first = start("--no-open")
    first.stdout.readline()
    second = start("--serve", "127.0.0.1")
    out, err = second.communicate(timeout=30)
    assert second.returncode == 1 and "already open" in err and not out and first.poll() is None


def test_a_second_start_brings_the_window_to_the_front(server):
    base, shown = server.url.split("?")[0], []
    right = {"X-Pdfrag": server.token}
    server.desktop = type("Desktop", (), {"show": lambda self: shown.append(1)})()
    code, body = ask(base + "api/show", {"paths": [], "show": True}, **right)
    assert code == 200 and shown == [1] and json.loads(body)["open"] == ""
    code, body = ask(base + "api/show", {"paths": [], "show": True, "browser": True}, **right)
    assert shown == [1] and signed_in(address_in(json.loads(body)["open"]))
    assert ask(base + "api/show", {"paths": [], "show": True})[0] == 403
    server.leaving = True
    assert ask(base + "api/show", {"paths": [], "show": True}, **right)[0] == 503 and shown == [1]


@pytest.mark.parametrize("first, then", [("home", "drive"), ("drive", "home")])
def test_one_copy_opens_a_library_that_was_moved(start, tmp_path, first, then):
    from pdfrag.app import POINTER
    from pdfrag.store import Store
    Store(tmp_path / "drive" / "library.db").close()
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / POINTER).write_text(json.dumps({"home": str(tmp_path / "drive")}))
    one = start("--no-open", home=first)
    address = one.stdout.readline()
    two = start("--no-open", home=then)
    assert two.stdout.readline() == address and two.wait(30) == 0 and one.poll() is None


def test_the_models_are_not_downloaded_beside_the_open_app(start, tmp_path):
    first = start("--no-open")
    first.stdout.readline()
    second = start("--fetch-models")
    out, err = second.communicate(timeout=30)
    assert second.returncode == 1 and "already open" in err and not out and first.poll() is None


def test_a_start_during_a_download_without_the_app_says_so(start, tmp_path):
    from pdfrag import once
    held, _ = once.claim(tmp_path / "home", {})
    once.say(doing="The models are on their way.")
    try:
        out, err = start("--no-open").communicate(timeout=30)
        assert "on their way" in err and not out
    finally:
        once.SAID.clear()
        once.give_up(tmp_path / "home")


def another(folder, then=""):
    """Another program that takes the lock of this folder, says whether it has it, and then does this."""
    code = f"import pathlib, sys; from pdfrag import once; held = once.lock(pathlib.Path(sys.argv[1])); print(held is not None, flush=True); {then}"
    return subprocess.Popen([sys.executable, "-c", code, str(folder)], env={**os.environ, "PYTHONPATH": SRC}, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)


def free(folder):
    return another(folder).communicate(timeout=60)[0].strip() == "True"


def test_a_folder_that_another_copy_takes_while_it_is_given_up_has_one_lock(tmp_path, monkeypatch):
    from pdfrag import once
    monkeypatch.setattr(once, "HELD", {})
    assert once.take(tmp_path) and not free(tmp_path)
    (folder, held), = once.HELD.items()
    second = []

    class Held:
        def close(self):
            held.close()
            second.append(another(folder, "sys.stdin.read()"))
            assert second[0].stdout.readline().strip() == "True"
    once.HELD[folder] = Held()
    once.give_up(tmp_path)
    try:
        assert not free(tmp_path)
    finally:
        second[0].communicate(timeout=60)
    assert free(tmp_path)


def test_the_lock_goes_with_the_library_and_stays_in_the_usual_folder(tmp_path, monkeypatch):
    from pdfrag import once
    from pdfrag.app import App
    base, other = tmp_path / "home", tmp_path / "drive" / "pdf"
    monkeypatch.setenv("PDFRAG_HOME", str(base))
    monkeypatch.delenv("PDFRAG_MODELS", raising=False)
    monkeypatch.setenv("PDFRAG_LLAMA", str(tmp_path / "llama-server"))
    held, _ = once.claim(base, {})
    app = App()
    server = Server(app)
    once.announce(base, server)
    app.start()

    def move(to):
        app.move(str(to))
        end = time.time() + 30
        while app.moving["what"] not in ("done", "failed") and time.time() < end:
            time.sleep(0.05)
        assert app.moving["what"] == "done" and app.home == to.resolve() and not app.moving["left"]

    move(other)
    assert not free(base) and not free(other)
    for folder in (base, other):
        assert json.loads((folder / once.ADDRESS).read_text())["token"] == server.token
        if os.name != "nt":
            assert (folder / once.ADDRESS).stat().st_mode & 0o777 == 0o600
    move(base)
    assert not free(base) and free(other)
    once.SAID.clear()
    server.server_close()
    app.close()
    held.close()


def test_on_windows_what_lets_someone_in_stands_in_the_users_own_folder(filled, tmp_path, monkeypatch):
    from pdfrag import once
    local, library = tmp_path / "local", tmp_path / "shared" / "library"
    monkeypatch.setattr(once, "HELD", {})
    monkeypatch.setattr(once, "SAID", {})
    monkeypatch.setattr(once, "sys", types.SimpleNamespace(platform="win32"), raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setattr(module, "TELLS", False)
    monkeypatch.setattr(module, "whose", lambda peer: None)
    server = Server(filled[0])
    threading.Thread(target=server.serve_forever, daemon=True).start()
    files = lambda folder: [f for f in folder.rglob("*") if f.is_file() and f.name != once.LOCK]
    try:
        assert once.take(library)
        once.announce(library, server)
        page = pathlib.Path(urllib.request.url2pathname(server.entry().removeprefix("file://")))
        assert local in page.parents and not files(library) and len(files(local)) == 2
        assert once.hand_over(library, {"paths": [], "show": False})["token"] == server.token
        assert once.hand_over(tmp_path / "another", {}) is None
    finally:
        once.leave(*once.HELD)
        server.shutdown()
        server.server_close()
        once.give_up(library)
    assert not files(local) and list(local.iterdir()) == []
