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
