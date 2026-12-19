import hashlib
import http.server
import threading

import pytest

from pdfrag import fetch

DATA = bytes(range(256)) * 20000


class Site(http.server.BaseHTTPRequestHandler):
    cut = 0  # how many answers stop half-way

    def log_message(self, *_):
        pass

    def do_GET(self):
        if "gone" in self.path:
            return self.send_error(404)
        start = int((self.headers.get("Range") or "bytes=0-")[6:-1])
        self.server.starts.append(start)
        self.send_response(206 if start else 200)
        self.send_header("Content-Length", str(len(DATA) - start))
        self.end_headers()
        body = DATA[start:]
        if len(self.server.starts) <= self.server.cut:
            body = body[:len(body) // 2]
        self.wfile.write(body)


@pytest.fixture
def site():
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    s.starts, s.cut = [], 0
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s
    s.shutdown()


def get(site, path, name="a", sha=hashlib.sha256(DATA).hexdigest(), **kw):
    fetch.one(f"http://127.0.0.1:{site.server_port}/{name}", path, len(DATA), sha, wait=0.01, **kw)


def test_goes_on_after_a_broken_connection(site, tmp_path):
    site.cut = 2
    get(site, tmp_path / "m.gguf")
    assert (tmp_path / "m.gguf").read_bytes() == DATA
    assert site.starts[0] == 0 and 0 < site.starts[1] < site.starts[2]
    assert not (tmp_path / "m.gguf.part").exists()


def test_damaged_file_never_gets_its_name(site, tmp_path):
    with pytest.raises(OSError):
        get(site, tmp_path / "m.gguf", sha="0" * 64, tries=2)
    assert not (tmp_path / "m.gguf").exists()


def test_missing_file_says_so_at_once(site, tmp_path):
    with pytest.raises(OSError, match="404"):
        get(site, tmp_path / "m.gguf", name="gone")


def test_stop_keeps_what_arrived(site, tmp_path):
    calls = []
    with pytest.raises(fetch.Stopped):
        get(site, tmp_path / "m.gguf", stop=lambda: len(calls) > 2 or calls.append(1))
    assert 0 < (tmp_path / "m.gguf.part").stat().st_size < len(DATA)
    get(site, tmp_path / "m.gguf")
    assert (tmp_path / "m.gguf").read_bytes() == DATA and site.starts[-1] > 0


def test_a_lost_connection_is_tried_until_it_is_back(site, tmp_path):
    site.cut = 9  # more than the tries that other failures get
    get(site, tmp_path / "m.gguf", tries=2, patient=lambda: True)
    assert (tmp_path / "m.gguf").read_bytes() == DATA
    with pytest.raises(OSError, match="404"):  # this doesn't get better by waiting
        get(site, tmp_path / "n.gguf", name="gone", tries=2, patient=lambda: True)
    with pytest.raises(OSError, match="damaged"):
        get(site, tmp_path / "n.gguf", sha="0" * 64, tries=2, patient=lambda: True)


def test_nobody_there_is_waited_for_and_try_now_ends_the_pause(tmp_path):
    import socket
    import time
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()  # refused at once; a port that is bound and not listening times out after 7.8 s on macOS 26
    now, seen, t = threading.Event(), [], time.time()

    def progress(have, what):
        seen.append(what)
        now.set()
    with pytest.raises(fetch.Stopped):
        fetch.one(f"http://127.0.0.1:{port}/a", tmp_path / "m.gguf", len(DATA), "0", tries=2, wait=5, patient=lambda: True, now=now, progress=progress, stop=lambda: len(seen) > 4)
    assert seen == ["waiting"] * 5 and time.time() - t < 4
    with pytest.raises(OSError, match="no connection"):
        fetch.one(f"http://127.0.0.1:{port}/a", tmp_path / "m.gguf", len(DATA), "0", tries=2, wait=0.01)


def test_the_pause_between_two_attempts_is_told_and_the_time_without_a_connection_is_not_counted(tmp_path, monkeypatch):
    import threading
    import time
    from pdfrag import fetch
    d = fetch.Download.__new__(fetch.Download)
    d.files, d.total, d.have, d.what, d.error, d.file = [], 100, 10, "waiting", "", ""
    d.seen, d.again, d.now, d.stopping = [(time.time(), None)], 0, threading.Event(), threading.Event()
    d._pausing(12)
    assert 11 <= d.state()["again"] <= 12 and d.state()["seconds_left"] is None
    d._pausing(0)
    assert d.state()["again"] == 0
