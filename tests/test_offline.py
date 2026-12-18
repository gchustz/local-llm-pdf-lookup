"""The app works with no network at all, and every socket it opens stays on this computer.

Needs the models and llama-server, so it runs only where PDFRAG_MODELS and PDFRAG_LLAMA are set. Set PDFRAG_APP instead of PDFRAG_LLAMA to test
a packaged program with the llama-server inside it, and PDFRAG_ANSWERS=1 to include the language model."""
import http.cookiejar
import json
import os
import subprocess
import sys
import time
import urllib.request

import psutil
import pytest
from test_ingest import pdf

pytestmark = pytest.mark.skipif(not (os.environ.get("PDFRAG_MODELS") and (os.environ.get("PDFRAG_LLAMA") or os.environ.get("PDFRAG_APP"))), reason="needs the models")
ONLY_HERE = """(version 1)(allow default)(deny network*)
(allow network-bind (local ip "localhost:*"))(allow network-inbound (local ip "localhost:*"))(allow network-outbound (remote ip "localhost:*"))
(allow network* (remote unix-socket))(allow network* (local unix-socket))"""
ANSWERS = os.environ.get("PDFRAG_ANSWERS") == "1"


def bundled(path):
    """PDFRAG_APP may name a macOS .app bundle: run the program inside it (a bundle itself cannot be executed)."""
    if path.endswith(".app") and os.path.isdir(path):
        import plistlib
        with open(os.path.join(path, "Contents", "Info.plist"), "rb") as f:
            return os.path.join(path, "Contents", "MacOS", plistlib.load(f)["CFBundleExecutable"])
    return path


def sockets(root, seen):
    for p in [root, *root.children(recursive=True)]:
        try:
            for c in p.net_connections(kind="inet"):
                for a in (c.laddr, c.raddr):
                    if a:
                        seen.add(a.ip)
        except psutil.Error:
            pass


def test_everything_stays_on_this_computer(tmp_path):
    from pdfrag.store import Store
    home = tmp_path / "home"
    home.mkdir()
    s = Store(home / "library.db")
    with s.db as db:
        db.execute("INSERT INTO settings VALUES ('answers', ?)", ("1" if ANSWERS else "0",))
    s.db.close()
    f = pdf(tmp_path / "pump.pdf", "The oil capacity of the pump is fourteen litres.\nChange the oil every 4000 hours.")
    app = [bundled(os.environ["PDFRAG_APP"])] if os.environ.get("PDFRAG_APP") else [sys.executable, "-m", "pdfrag"]
    fence = ["sandbox-exec", "-p", ONLY_HERE] if sys.platform == "darwin" else []
    if fence:  # the fence itself has to work, or the test proves nothing
        out = subprocess.run([*fence, sys.executable, "-c", "import socket; socket.create_connection(('1.1.1.1', 443), 5)"], capture_output=True, text=True)
        assert "not permitted" in out.stderr
    p = subprocess.Popen([*fence, *app, "--no-open", str(f)], stdout=subprocess.PIPE, stderr=open(tmp_path / "err.log", "w"), text=True,
                         env={**{k: v for k, v in os.environ.items() if k != "PDFRAG_LLAMA" or not os.environ.get("PDFRAG_APP")}, "PDFRAG_HOME": str(home)})
    seen = set()
    try:
        url = p.stdout.readline().strip()
        web = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        web.open(url).read()
        base = url.split("?")[0]

        def post(path, body):
            return web.open(urllib.request.Request(base + path, json.dumps(body).encode(), {"Content-Type": "application/json"}), timeout=180).read().decode()
        deadline = time.time() + 240
        while time.time() < deadline:
            sockets(psutil.Process(p.pid), seen)
            state = json.load(web.open(base + "api/state"))
            if [d for d in state["docs"] if d["status"] == "done"] and state["ready"]["answers"] == ANSWERS:
                break
            time.sleep(0.3)
        found = json.loads(post("api/search", {"q": "oil capacity", "all": True}))
        assert "fourteen" in found["hits"][0]["passages"][0]["text"]
        if ANSWERS:
            assert "ourteen" in post("api/ask", {"q": "How much oil does the pump take?", "all": True})
        sockets(psutil.Process(p.pid), seen)
    finally:
        p.terminate()
        p.wait(30)
    assert seen and seen <= {"127.0.0.1", "::1"}, seen
