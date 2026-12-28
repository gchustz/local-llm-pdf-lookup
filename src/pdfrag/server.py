"""The app's web server. It listens on this machine only, and only answers pages that carry this launch's token.

Server mode (`--serve ADDRESS`, an explicit setting) listens on one tailnet address instead, never on all interfaces or the LAN, with a token that
is kept in the data folder so that the address can be bookmarked."""
import contextlib
import hashlib
import hmac
import ipaddress
import os
import http.server
import json
import mimetypes
import pathlib
import re
import secrets
import shutil
import socket
import sqlite3
import sys
import tempfile
import time
import traceback
import urllib.parse

from . import once
from .reader import ReaderError

HOST = "127.0.0.1"
WEB = pathlib.Path(__file__).with_name("web")
MAX_BODY = 1 << 20
MAX_UPLOAD = 2 << 30
TICKET = 300
TELLS = sys.platform.startswith("linux")
OPEN = {("get", "index"), ("get", "app"), ("get", "style"), ("get", "notices"), ("post", "api_session")}
PICTURES = {("get", "api_page"), ("get", "api_cover")}


TAILNET = ipaddress.ip_network("100.64.0.0/10")  # tailnet addresses (carrier-grade NAT space, never a home LAN)


def serve_address(given):
    """The address server mode may listen on: a tailnet address, or loopback; never all interfaces or a LAN address."""
    try:
        ip = ipaddress.ip_address(given)
    except ValueError:
        raise ValueError(f"server mode needs your tailnet address (in 100.64.0.0/10), not {given!r}") from None
    if ip.version != 4 or not (ip in TAILNET or ip.is_loopback):
        raise ValueError(f"server mode listens only on a tailnet address (100.64.0.0/10) or loopback, not {given}")
    return str(ip)


def app_size(app):
    from .app import STAYS, folder_size
    return folder_size(app.home, skip=STAYS)


def kept_token(home):
    """Server mode's token, kept in the data folder (readable by its owner only) so that the address stays the same between starts."""
    path = pathlib.Path(home) / "server-token"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(24))
    return path.read_text().strip()


def same(given, right):
    return hmac.compare_digest((given or "").encode("utf-8", "replace"), right.encode())


def whose(address):
    """The number of the user whose program is at the other end of a connection on this computer, or None: only Linux tells."""
    ip = f"{int.from_bytes(socket.inet_aton(address[0]), sys.byteorder):08X}"
    for table, name in (("tcp", ip), ("tcp6", "0000000000000000FFFF0000" + ip)):
        try:
            rows = pathlib.Path("/proc/net", table).read_text().splitlines()[1:]
        except OSError:
            continue
        for row in map(str.split, rows):
            if row[1] == f"{name}:{address[1]:04X}":
                return int(row[7])
    return None


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    desktop = None  # the file dialogs, when the app runs in its own window
    leaving = False

    def __init__(self, app, port=0, host=None, names=()):
        """host: server mode's address (checked by serve_address), with its token kept in the app's folder; names: other names of that host, such
        as its tailnet name, that the browser may use in the address bar."""
        self.host = serve_address(host) if host else HOST
        self.app, self.token = app, kept_token(app.home) if host else secrets.token_urlsafe(24)
        self.pictures, self.tickets = hmac.new(self.token.encode(), b"pictures", hashlib.sha256).hexdigest(), {}
        super().__init__((self.host, port), Handler)
        self.names = {f"{self.host}:{self.server_port}", f"localhost:{self.server_port}", *(f"{n}:{self.server_port}" for n in names)}
    @property
    def url(self):
        return f"http://{self.host}:{self.server_port}/?token={self.token}"

    def entry(self):
        """What to start a browser with. The list of processes shows it to every user of the computer. Where the system tells whose a connection is, it is
        an address that opens the app only once, only for a while and only for this user. Elsewhere it is a page that only this user can read, and that
        goes on to such an address."""
        for old in [t for t, (end, _) in list(self.tickets.items()) if end < time.monotonic()]:
            self.forget(old)
        ticket = secrets.token_urlsafe(24)
        address, page = f"http://{self.host}:{self.server_port}/?ticket={ticket}", None
        if not TELLS:
            fd, page = tempfile.mkstemp(prefix="pdf-library-", suffix=".html", dir=once.own())
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(f'<!doctype html><meta charset="utf-8"><title>PDF Library</title><meta http-equiv="refresh" content="0;url={address}"><a href="{address}">Open PDF Library</a>')
        self.tickets[ticket] = time.monotonic() + TICKET, page
        return pathlib.Path(page).as_uri() if page else address

    def redeem(self, ticket, peer):
        if self.tickets.get(ticket, (0, None))[0] < time.monotonic() or TELLS and whose(peer) not in (0, os.getuid()):
            return False
        return self.forget(ticket)

    def forget(self, ticket):
        """Whether the ticket was still there."""
        kept = self.tickets.pop(ticket, None)
        if kept and kept[1]:
            once.drop(pathlib.Path(kept[1]))
        return kept is not None

    def server_close(self):
        super().server_close()
        for ticket in list(self.tickets):
            self.forget(ticket)


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def allowed(self, method, name):
        """Another website open in the browser can reach this port too, so the Host, the Origin and the token must all fit. The token comes in a header
        that only the app's own page sets: a cookie would go to every server on this computer. Pictures have a key of their own in their address. The
        page itself holds nothing of the library, and gets the token for what its address or an earlier visit gave it."""
        if self.headers.get("Host") not in self.server.names:
            return False
        origin = self.headers.get("Origin")
        if origin and urllib.parse.urlsplit(origin).netloc not in self.server.names:
            return False
        return (method, name) in OPEN or (method, name) in PICTURES and same(self.query.get("key"), self.server.pictures) or same(self.headers.get("X-Pdfrag") or self.query.get("token"), self.server.token)

    def reply(self, body, kind="application/json", code=200, **headers):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in headers.items():
            self.send_header(k.replace("_", "-"), v)
        self.end_headers()
        self.wfile.write(data)

    def handle_one(self, method):
        parts = urllib.parse.urlsplit(self.path)
        self.query = dict(urllib.parse.parse_qsl(parts.query))
        name = (parts.path.strip("/").replace("/", "_") or "index").split(".")[0]
        if not self.allowed(method, name):
            return self.reply({"error": "Open the app from its own window."}, code=403)
        try:
            run = getattr(self, f"{method}_{name}", None)
            if run is None:
                return self.reply({"error": "not found"}, code=404)
            run()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (KeyError, ValueError, TypeError, ReaderError) as e:
            self.reply({"error": f"{type(e).__name__}: {e}"}, code=400)
        except (OSError, sqlite3.Error) as e:
            traceback.print_exc()
            full = shutil.disk_usage(self.server.app.home).free < 50e6
            self.close_connection = True
            self.reply({"error": "The disk is full." if full else f"{type(e).__name__}: {e}"}, code=500)

    def do_GET(self):
        self.handle_one("get")

    def do_POST(self):
        self.handle_one("post")

    def body(self):
        size = int(self.headers.get("Content-Length") or 0)
        if size > MAX_BODY or "application/json" not in (self.headers.get("Content-Type") or ""):
            raise ValueError("expected a small JSON body")
        return json.loads(self.rfile.read(size) or b"{}")

    # --- pages

    def get_index(self):
        page = (WEB / "index.html").read_bytes()
        self.reply(page, "text/html; charset=utf-8", Set_Cookie="pdfrag=; Max-Age=0; HttpOnly; SameSite=Strict; Path=/", Cache_Control="no-store",
                   Content_Security_Policy="default-src 'self'; img-src 'self' blob:; style-src 'self' 'unsafe-inline'; script-src 'self'; frame-ancestors 'none'")

    def asset(self, name):
        self.reply((WEB / name).read_bytes(), f"{mimetypes.guess_type(name)[0]}; charset=utf-8", Cache_Control="no-store")

    def get_api_heading(self):
        found = self.server.app.heading([int(d) for d in self.query.get("docs", "").split(",")[:30] if d])
        self.reply({"doc": found[0], "heading": found[1]} if found else {})

    def get_app(self):
        self.asset("app.js")

    def get_style(self):
        self.asset("style.css")

    def get_notices(self):
        if not (WEB / "notices.txt").exists():
            return self.reply({"error": "only the packaged app carries the licence texts"}, code=404)
        self.asset("notices.txt")

    def get_api_state(self):
        self.reply({**self.server.app.state(), "desktop": self.server.desktop is not None})

    def kept(self, seconds):
        """Pictures may be kept by the browser only under an address that names the file's content."""
        row = self.server.app.store.db.execute("SELECT sha256 FROM docs WHERE id = ?", (int(self.query["doc"]),)).fetchone()
        return f"private, max-age={seconds}" if row and self.query.get("sum") == row[0][:16] else "no-store"

    def get_api_page(self):
        box = [float(v) for v in self.query["box"].split(",")] if self.query.get("box") else None
        png = self.server.app.picture(int(self.query["doc"]), int(self.query["page"]), box, 320 if self.query.get("small") else 1000, int(self.query.get("width") or 0))
        self.reply(png, "image/png", Cache_Control=self.kept(3600))

    def get_api_cover(self):
        self.reply(self.server.app.cover(int(self.query["doc"])), "image/jpeg", Cache_Control=self.kept(86400))

    def get_api_text(self):
        row = self.server.app.store.db.execute("SELECT text, status, note FROM pages WHERE doc = ? AND page = ?",
                                               (int(self.query["doc"]), int(self.query["page"]))).fetchone()
        self.reply(dict(zip(("text", "status", "note"), row or ("", "", "no such page"))))

    # --- actions

    def post_api_session(self):
        b = self.body()
        if not self.server.redeem(str(b.get("ticket")), self.client_address) and not same(str(b.get("token")), self.server.token):
            return self.reply({"error": "Open the app from its own window."}, code=403)
        self.reply({"token": self.server.token, "pictures": self.server.pictures}, Cache_Control="no-store")

    def post_api_place(self):
        b = self.body()
        self.reply(self.server.app.place(int(b["doc"]), int(b["page"]), [str(p)[:6000] for p in b.get("parts", [])[:60]], [str(k)[:40] for k in b.get("keys", [])[:20]]))

    def post_api_search(self):
        b = self.body()
        if self.server.app.embedder is None:
            return self.reply({"error": "still starting"}, code=503)
        self.reply(self.server.app.find(str(b["q"])[:2000], not b.get("all"), pictures=bool(b.get("pictures")), before=str(b.get("before") or "")[:2000]))

    def get_api_problems(self):
        self.reply(self.server.app.problems(int(self.query["doc"])))

    def post_api_storage(self):
        self.server.app.storage()
        self.reply({})

    def post_api_folder(self):
        self.server.app.open_folder(str(self.body()["which"]))
        self.reply({"ok": True})

    def post_api_open(self):
        self.server.app.open_file(int(self.body()["doc"]))
        self.reply({"ok": True})

    def post_api_again(self):
        self.reply({"gone": self.server.app.index_again(self.body()["ids"])})

    def post_api_ask(self):
        b = self.body()
        app = self.server.app
        if app.chat is None and not app.returning():
            return self.reply({"error": "the language model is still starting. Ask again in a moment."}, code=503)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        events = app.ask(str(b["q"])[:4000], [(str(q), str(a)) for q, a in b.get("history", [])][-3:], not b.get("all"), again=bool(b.get("again")))
        try:
            for e in events:
                self.wfile.write(b"data: " + json.dumps(e, ensure_ascii=False).encode() + b"\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            events.close()  # the window was closed or the user pressed Stop
        except Exception as e:
            self.wfile.write(b"data: " + json.dumps({"error": f"{type(e).__name__}: {e}"}).encode() + b"\n\n")
        self.close_connection = True

    def post_api_add(self):
        b = self.body()
        app = self.server.app
        paths = [str(p) for p in b["paths"]]
        bad = [p for p in paths if not pathlib.Path(p).exists()]
        n = sum(app.watch(p) if pathlib.Path(p).is_dir() and b.get("watch") else app.add([p]) for p in paths)
        self.reply({"queued": n, "not_found": bad})

    def post_api_show(self):
        """The program was started once more: it hands over its files, and this copy comes to the front."""
        b, desktop, address = self.body(), self.server.desktop, ""
        if self.server.leaving:
            return self.reply({"error": "the app is closing"}, code=503)
        if b.get("paths"):
            self.server.app.add([str(p) for p in b["paths"]])
        if b.get("show") and desktop and not b.get("browser"):
            desktop.show()
        elif b.get("show"):
            address = self.server.entry()
        self.reply({"open": address})

    def post_api_pick(self):
        """Let the user choose files or a folder in the desktop's own dialog, and add them."""
        folder, app = bool(self.body().get("folder")), self.server.app
        paths = self.server.desktop.pick(folder) if self.server.desktop else []
        self.reply({"queued": sum(app.watch(p) if folder else app.add([p]) for p in paths), "chosen": len(paths)})

    def post_api_save(self):
        b = self.body()
        self.reply({"saved": bool(self.server.desktop and self.server.desktop.save(str(b["name"]), str(b["text"])))})

    def post_api_upload(self):
        """A file dropped on the window. It is copied into the app's own folder."""
        size = int(self.headers.get("Content-Length") or 0)
        name = re.sub(r"[^\w .()\[\]&,'+-]", "_", pathlib.PurePath(self.query["name"].replace("\\", "/")).name).strip(". ") or "document.pdf"
        if not 0 < size <= MAX_UPLOAD or not name.lower().endswith(".pdf"):
            raise ValueError("only PDF files can be added")
        folder = self.server.app.home / "files"
        folder.mkdir(exist_ok=True)
        path, n = folder / name, 1
        while path.exists():
            n += 1
            path = folder / f"{name[:-4]} ({n}).pdf"
        if size > shutil.disk_usage(folder).free - 500e6:
            self.close_connection = True
            return self.reply({"error": f"There is not enough space on the disk for {name}."}, code=507)
        try:
            with open(path, "wb") as f:
                while size > 0 and (part := self.rfile.read(min(size, 1 << 20))):
                    f.write(part)
                    size -= len(part)
            if size:
                raise OSError("the file did not arrive in full")
        except OSError:
            path.unlink(missing_ok=True)
            raise
        self.reply({"queued": self.server.app.add([path])})

    def post_api_read(self):
        b = self.body()
        self.server.app.set_read(b["ids"], b["read"])
        self.reply({"ok": True})

    def get_api_where(self):
        app = self.server.app
        self.reply({**app.where(), "used": app_size(app)})

    def post_api_move(self):
        """Move the library and the models to another folder: one chosen in the desktop's own dialog, or the path given."""
        b, app = self.body(), self.server.app
        if b.get("pick"):
            paths = self.server.desktop.pick(True) if self.server.desktop else []
            if not paths:
                return self.reply({"chosen": False})
            to = paths[0]
        else:
            to = str(b["to"])
        if b.get("check"):  # only say where it would go and whether it fits
            target = app.move_target(to)
            return self.reply({"chosen": True, "to": str(target)})
        app.move(to)
        self.reply({"chosen": True, "to": app.moving["to"]})

    def post_api_read_waiting(self):
        b = self.body()
        self.server.app.set_read_waiting(str(b["path"]), bool(b["read"]))
        self.reply({"ok": True})

    def post_api_unlock(self):
        b = self.body()
        self.reply({"opened": self.server.app.unlock(int(b["id"]), str(b["password"])[:500], others=bool(b.get("others")))})

    def post_api_remove(self):
        self.server.app.remove(self.body()["ids"])
        self.reply({"ok": True})

    def post_api_download(self):
        b = self.body()
        self.server.app.download(stop=bool(b.get("stop")), now=bool(b.get("now")))
        self.reply({"ok": True})

    def post_api_cancel(self):
        self.server.app.cancel(str(self.body()["path"]))
        self.reply({})

    def post_api_retry(self):
        self.server.app.try_again()
        self.reply({"ok": True})

    def post_api_restart(self):
        self.server.app.restart_chat()
        self.reply({"ok": True})

    def post_api_set(self):
        b = self.body()
        self.server.app.choose(str(b["name"]), str(b["value"]), fetch=bool(b.get("fetch")))
        self.reply({"ok": True})

    def post_api_unwatch(self):
        app, folder = self.server.app, self.body()["folder"]
        app.set("folders", json.dumps([f for f in json.loads(app.setting("folders", "[]")) if f != folder]))
        self.reply({"ok": True})
