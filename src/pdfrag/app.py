"""The running app: one library, the local model servers, and a background worker that indexes and enriches."""
import collections
import contextlib
import http.client
import io
import json
import math
import os
import pathlib
import queue
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import traceback

import psutil

from . import answer as qa
from . import document, fetch, gpu, guard, packs, places, plain, profiles
from .editions import outdated
from .engine import Finder, free_memory, mac_available, memory_users
from .enrich import enrich
from .ingest import ingest
from .reader import ReaderError, Readers
from .search import search
from .store import Store

CHAT = profiles.default("chat")      # the defaults; the settings may name another model that has a profile
EMBED = profiles.default("search")
ROOM = 500e6  # bytes that must stay free on the disk
# Leave room for macOS and other programs. With only 1 GiB reserved, a Mac reporting
# 9.5 GB available swapped 810 MB within seconds of starting the Q3 model.
MAC_KEEP_MIB = 3072
SWAP_IDLE = 90  # seconds without a question before a level that swaps (profiles.swapping) runs with the part that reads pictures
SWAP_WAIT = 300  # seconds that a question waits for the server to be started again without that part
SWAP_RETRY = 1800  # seconds before the pictures turn is tried again after it could not start


PORTABLE = "portable.txt"  # beside the program: a portable copy, which keeps everything in the folder "data" next to it (Geo, 2026-12-17)


def portable(exe=None):
    """The data folder of a portable copy, or None. Only a built program can be one; deleting its folder removes everything."""
    if exe is None and not getattr(sys, "frozen", False):
        return None
    here = pathlib.Path(exe or sys.executable).parent
    return here / "data" if (here / PORTABLE).exists() else None


def data_dir():
    if os.environ.get("PDFRAG_HOME"):
        return pathlib.Path(os.environ["PDFRAG_HOME"])
    if portable():
        return portable()
    if sys.platform == "win32":
        return pathlib.Path(os.environ["LOCALAPPDATA"]) / "pdfrag"
    if sys.platform == "darwin":
        return pathlib.Path.home() / "Library/Application Support/pdfrag"
    return pathlib.Path(os.environ.get("XDG_DATA_HOME") or pathlib.Path.home() / ".local/share") / "pdfrag"


def free_up(short):
    """What the user is asked when written answers wait for memory: how much to free, in half gigabytes, rounded up."""
    gb = max(0.5, math.ceil(short / 2**30 * 2) / 2)
    return f"Close programs that use about {gb:g} GB of memory, and written answers start by themselves."


def find_server(home):
    """llama-server: shipped with the app, or in the data folder."""
    name = "llama-server.exe" if sys.platform == "win32" else "llama-server"
    if os.environ.get("PDFRAG_LLAMA"):
        return pathlib.Path(os.environ["PDFRAG_LLAMA"])
    for root in (pathlib.Path(getattr(sys, "_MEIPASS", home)) / "llama", home / "llama"):
        if found := sorted(root.rglob(name)):
            return found[-1]
    return None


def manifest():
    return json.loads(pathlib.Path(__file__).with_name("models.json").read_text(encoding="utf-8"))


def pdfs(folder):
    return sorted(str(f) for f in pathlib.Path(folder).rglob("*") if f.suffix.lower() == ".pdf" and f.is_file() and not f.name.startswith("._"))


def told(result):
    """What became of a file, in plain words. result: {page status: number of pages}, or None."""
    if result is None:
        return "already in the library"
    n = sum(result.values())
    if result == {"failed": 1}:
        return "could not be read. The library says why."
    extra = [f"{k} {w}" for s, w in (("ocr", "scanned"), ("image-only", "without text"), ("failed", "could not be read")) if (k := result.get(s))]
    return f"{n} page{'s' * (n != 1)} added" + (f" ({', '.join(extra)})" if extra else "")


class Stopping(Exception):
    """The app is being closed: what was begun is begun anew at the next start."""


class Cancelled(Exception):
    """The user doesn't want the file that is being added."""


class App:
    def __init__(self, home=None):
        self.home = pathlib.Path(home or data_dir())
        self.home.mkdir(parents=True, exist_ok=True)
        self.store = Store(self.home / "library.db")
        self.again = {}  # path: the title of a document that is read again, so that its row keeps its name meanwhile (ux-2: student)
        self.pack = packs.load(self.setting("pack", "generic"))
        self.models = pathlib.Path(os.environ.get("PDFRAG_MODELS") or self.home / "models")
        self.server = find_server(self.home)
        self.embedder = self.chat = self.fetching = None
        self.problem, self.trouble = "", {}  # problem: models, server, search or answers; trouble: why, what to do, and the memory in bytes that is needed and free
        self.working, self.log = {}, collections.deque(maxlen=200)
        self.adding = None  # the file that is being added; None stops it
        self.disk, self.tries = None, []  # disk: free bytes while it is nearly full; tries: when the language model failed to start
        self.jobs, self.stopping = queue.Queue(), threading.Event()
        self.asking = threading.Lock()  # the chat model serves one request at a time; questions go before enrichment
        self.waiting = 0
        self.loading, self.stops = threading.Lock(), []  # stops: when the language model stopped by itself
        self.worker = None
        self.readers = Readers()
        self.mode = None  # with a level that swaps: "pictures" while documents are described, "answers" otherwise; None for other levels
        self.asked = 0.0  # when the last question was asked or answered
        self.swap_failed = 0.0  # when the pictures turn last could not start

    # --- models

    def needed(self):
        return [self.model("search")] if self.setting("answers", "1") == "0" else [self.model("search"), self.model("chat")]

    def fetched(self):
        """What the download step fetches: the models needed, and on a Mac with 16 GB or less also the smallest file of the chat model, since
        the computer's memory is the card's there and with other programs open only that one usually fits. It is not needed to start."""
        more = []
        if sys.platform == "darwin" and self.setting("answers", "1") != "0" and psutil.virtual_memory().total <= 16 * 2**30:
            more = [x["model"] for x in profiles.of("chat", self.model("chat")).get("levels", []) if x.get("model")][-1:]
        return list(dict.fromkeys(self.needed() + more))

    def model(self, kind):
        """The model of that kind in use: the one that the settings name, if it has a profile, or the default."""
        return profiles.chosen(kind, self.setting(f"{kind} model"))

    def sizes(self):
        """The context sizes that the chat model offers, for cards with so many GB."""
        return {str(v) for v in profiles.of("chat", self.model("chat"))["ctx"].values()}

    def download(self, stop=False):
        if self.fetching and self.fetching.thread.is_alive():
            if stop:
                self.fetching.stopping.set()
        elif not stop:
            self.fetching = fetch.Download(self.models, manifest(), self.fetched())

    def missing(self):
        """Model files that are not there yet, with their sizes."""
        want = manifest()
        return [f"{m}/{f['name']}" for m in self.needed() for f in want[m]["files"]
                if not (self.models / m / f["name"]).exists() or (self.models / m / f["name"]).stat().st_size != f["size"]]

    def start(self):
        for path in self.unfinished():
            self.jobs.put(path)
        self.worker = threading.Thread(target=self._run, daemon=True)
        self.worker.start()

    def _run(self):
        while not self.stopping.is_set() and (self.missing() or self.server is None):
            self.problem = "models" if self.server else "server"
            time.sleep(2)
            self.server = self.server or find_server(self.home)
        self.problem = ""
        if not self.stopping.is_set() and self._card_trouble():
            return
        if not self._start_search():
            return
        threading.Thread(target=self._start_chat, daemon=True).start()  # takes longer; search and indexing don't need it
        for (path,) in self.store.db.execute("SELECT path FROM docs WHERE status = 'done' ORDER BY id DESC LIMIT 3"):
            threading.Thread(target=self._warm, args=(path,), daemon=True).start()
        tries = {}
        while not self.stopping.is_set():
            if not self.embedder.alive() and not self._start_search():
                return
            if self._disk_full():
                continue
            try:
                path = self.jobs.get(timeout=1)
            except queue.Empty:
                try:
                    self._size(False)
                except OSError as e:
                    self.note(str(e))
                    continue
                self._swap_check()
                self._enrich_one()
                self._watch()
                continue
            if self._disk_full(path):  # it filled up while nothing was waiting
                continue
            try:
                self.working = {"file": pathlib.Path(path).name, "path": path, "what": "opening", "done": 0, "total": 0}
                self._size(True)
                self.adding = path
                result = ingest(self.store, self.embedder, path, self._progress, self.pack)
                self.adding = None
                if self.store.db.execute("SELECT 1 FROM queue WHERE path = ? AND unread = 1", (path,)).fetchone():
                    self.set_read([i for (i,) in self.store.db.execute("SELECT id FROM docs WHERE path = ?", (path,))], False)
                self._seen(path)
                self._unqueue(path)
                self.note(f"{pathlib.Path(path).name}: " + told(result), good="" if result else "same")
                threading.Thread(target=self._warm, args=(path,), daemon=True).start()  # its pages are the next ones to be looked at
            except Stopping:
                return
            except Cancelled:
                self.adding = None
                self.remove([i for (i,) in self.store.db.execute("SELECT id FROM docs WHERE path = ? AND status = 'working'", (path,))])
                self._unqueue(path)
                self._seen(path, removed=1)
                self.note(f"{pathlib.Path(path).name} was not added.")
            except (OSError, sqlite3.OperationalError) as e:  # the search model is slow or gone, or the file is out of reach: try again later, then give up
                full = shutil.disk_usage(self.home).free < ROOM
                tries[path] = tries.get(path, 0) + (not full)
                if tries[path] < 3:
                    self.jobs.put(path)
                    self.stopping.wait(2)
                else:
                    self._failed(path, f"indexing was interrupted ({e})")
            except Exception as e:  # a bad file must not stop the others
                traceback.print_exc()
                self._failed(path, f"{type(e).__name__}: {e}")
            self.working = {}

    def _warm(self, path):
        """The first pages that someone looks at needn't wait for the start of a process."""
        with contextlib.suppress(ReaderError, OSError):
            self.readers.use(path, lambda reader: None)

    def choose(self, name, value):
        """Change a setting that the window may change; the language model starts again when it has to."""
        if not (name == "answers" and value in ("0", "1") or name == "ctx" and value in self.sizes() or name == "chat model" and value in profiles.PROFILES["chat"]):
            raise ValueError("no such setting")
        if self.setting(name, {"answers": "1", "ctx": "16384", "chat model": CHAT}[name]) == value:
            return
        self.set(name, value)
        self.waiting += 1  # background work lets go of the model
        try:
            with self.asking:
                old, self.chat = self.chat, None
                if old:
                    old.close()
        finally:
            self.waiting -= 1
        self.try_again()

    def try_again(self):
        """Start the language model, if it should run and doesn't."""
        if self.embedder and not self.missing():
            threading.Thread(target=self._start_chat, daemon=True).start()

    def _start_search(self):
        try:
            before = free_memory(self.server)
            self.embedder = Finder(self.server, self.models / self.model("search"), "-ngl", 99, log=self.home / "embedder.log")
            after = free_memory(self.server)
            self.search_mib = max(0, (before - after) / 2**20) if before is not None and after is not None else 0
            return True
        except Exception as e:
            why, do = self._reason("embedder.log", e)
            self._fail("search", why, f"{do} Then start the app again.")
            self.note(f"The part that searches could not start. {why}")
            return False

    def _card_trouble(self):
        """A build with CUDA whose card or driver can't run it says so and starts nothing: llama.cpp would quietly run on the processor."""
        bad = gpu.check(self.server)
        if bad is None and gpu.bundled(self.server) is not None and free_memory(self.server) is None:
            bad = {"kind": "unknown", "title": "The graphics card can't be used", "why": "The part that runs the models (llama-server) finds no NVIDIA card it can use.",
                   "do": f"Restart the computer. If this happens again, install the NVIDIA driver again from {gpu.URL}, then start PDF Library again."}
        if bad is None:
            return False
        bad = dict(bad)
        self._fail("gpu", bad.pop("why"), bad.pop("do"), **bad)
        self.note(f"{bad['title']}.")
        return True

    def _fail(self, problem, why, do, **memory):
        self.problem, self.trouble = problem, {"why": why, "do": do, **memory}

    def _size(self, whole):
        """The search model in the size for what comes next. If it doesn't start, the loop starts it anew, small, and the file is tried again."""
        try:
            self.embedder.be(whole)
        except RuntimeError as e:
            raise OSError(f"the part that searches could not start. {self._reason('embedder.log', e)[0]}") from e

    def _reason(self, log, error):
        """Why a model server stopped, in plain words, and what to do about it."""
        try:
            end = (self.home / log).read_text(encoding="utf-8", errors="replace")[-20000:].lower()
        except OSError:
            end = ""
        if any(w in end for w in ("out of memory", "failed to allocate", "unable to allocate", "outofdevicememory", "insufficient memory")):
            return "There isn't enough free memory on the graphics card or in the computer.", "Close games and other large programs."
        return f"{str(error)[:1].upper()}{str(error)[1:]}. The details are in {self.home / log}.", "Restart the computer if this happens again."

    def _start_chat(self):
        wanted = lambda: (self.setting("answers", "1"), self.setting("ctx", "16384"), self.model("chat"), self.mode)
        with self.loading:
            while self.chat is None and not self.stopping.is_set():
                want = wanted()
                if want[0] == "0":  # search only, for computers without room for the language model
                    self.problem = ""
                    return
                files_of = lambda model: [self.models / model / f["name"] for f in manifest()[model]["files"]]
                there = lambda x: all(f.exists() for f in files_of(x.get("model", want[2])))  # a level that runs a smaller file needs it downloaded
                profile = profiles.of("chat", want[2])
                free = free_memory(self.server)  # what the app has on the card: free now and what its small search model holds
                room = None if free is None else free / 2**20 + getattr(self, "search_mib", 0)
                mac = mac_available()  # on a Mac the card's memory is the computer's: what macOS can give without swapping, less some for the rest
                if mac is not None:
                    room = min(x for x in (room, mac / 2**20 - MAC_KEEP_MIB + getattr(self, "search_mib", 0)) if x is not None)
                level = profiles.level(profile, int(want[1]), room, there, strict=mac is not None)
                if os.environ.get("PDFRAG_LEVEL"):  # for measuring one level by itself, whatever fits
                    level = profiles.named(profile, os.environ["PDFRAG_LEVEL"], int(want[1]))
                if level is None:  # nothing fits now; it starts by itself when other programs give memory back
                    least = min((x.get("need_mib") or 0 for x in profile.get("levels", []) if there(x)), default=0) + profile.get("spare_mib", 0)
                    need = (least + MAC_KEEP_MIB - getattr(self, "search_mib", 0)) * 2**20  # what macOS must count as available
                    self._fail("answers", "", free_up(need - (mac or 0)), need=need, free=mac)
                    self.stopping.wait(3)
                    continue
                self.problem, self.level = "", level
                files = files_of(level.get("model", want[2]))
                need = sum(f.stat().st_size for f in files) + 1.5e9
                swap, mmproj, ctx = profiles.swapping(level), next((f for f in files if "mmproj" in f.name), None), self.level["ctx"]
                if not swap:
                    self.mode = None
                elif self.mode is None:
                    self.mode = "pictures" if self._pictures_due() else "answers"
                if swap and self.mode == "answers":
                    mmproj = None  # answers send no pictures (plain.LOOK = 0)
                elif swap:
                    ctx = min(ctx, swap["ctx"])
                mode, want = self.mode, wanted()
                try:
                    chat = qa.Chat(self.server, files[0], mmproj, ctx,
                                   think=self.setting("think", "0") == "1", pictures=self.level["picture_args"], *self.level.get("args", ()), log=self.home / "chat.log")
                except Exception as e:
                    if mode == "pictures" and self.mode == mode:  # answers come first: without pictures it may fit
                        self.swap_failed, self.mode = time.time(), "answers"
                        continue
                    if self.mode != mode:  # a question wanted the other turn meanwhile
                        continue
                    why, do = self._reason("chat.log", e)
                    memory = {"need": need, "free": free_memory(self.server)} if "memory" in why else {}
                    self._fail("answers", why, do, retry=True, **memory)
                    self.tries.append(time.time())
                    if memory.get("free") is not None:
                        threading.Thread(target=self._wait_for_memory, args=(len(self.tries),), daemon=True).start()
                    return
                if self.stopping.is_set() or wanted() != want:  # the settings, or the turn of a level that swaps, changed while it was loading
                    chat.close()
                    continue
                self.chat = chat
                if self.tries:
                    self.note("Written answers are available again.", good="answers")
                self.tries = []

    def _wait_for_memory(self, tries):
        """Start the language model as soon as the graphics card has room for it. Ends when somebody else has tried."""
        self.trouble = {**self.trouble, "users": memory_users()}
        while not self.stopping.wait(15) and len(self.tries) == tries and self.problem == "answers" and self.chat is None:
            free = free_memory(self.server)
            if free is not None and len(self.tries) == tries and self.problem == "answers":
                self.trouble = {**self.trouble, "free": free, "users": memory_users()}
                if free >= self.trouble["need"]:
                    self.try_again()
                    return

    def _chat_stopped(self, chat):
        """True if the language model's server has ended by itself. Then it starts again, unless it keeps stopping."""
        try:
            chat.proc.wait(2)
        except subprocess.TimeoutExpired:
            return False
        if self.chat is chat and not self.stopping.is_set():
            self.chat = None
            self.stops = [t for t in self.stops if time.time() - t < 600] + [time.time()]
            why, do = self._reason("chat.log", f"the language model ended with code {chat.proc.returncode}")
            self.note(f"The language model stopped. {why}")
            if len(self.stops) < 3:
                self.try_again()
            else:
                self._fail("answers", f"The language model stopped three times. {why}", do, retry=True)
        return True

    def _disk_full(self, path=None):
        """Indexing waits while the disk is nearly full. Searching goes on. path: the file that was to come next; it goes back to the others."""
        free = shutil.disk_usage(self.home).free
        if free < ROOM:
            if path:
                with self.jobs.mutex:
                    self.jobs.queue.appendleft(path)
            self.disk = free
            self.stopping.wait(2)
            return True
        if self.disk is not None:
            self.disk = None
            waits = list(self.jobs.queue)
            self.note("There is enough disk space again." + (f" Adding {pathlib.Path(waits[0]).name} now." if waits else ""), good="disk")
        return False

    def _progress(self, done, total, what):
        if self.stopping.is_set():
            raise Stopping
        if what in ("reading", "indexing", "pictures") and self.adding is None:
            raise Cancelled
        self.working = {**self.working, "what": what, "done": done, "total": total, **({"pages": total} if what == "reading" else {})}

    def _failed(self, path, why):
        self.note(f"{pathlib.Path(path).name}: {why}")
        try:
            self._unqueue(path)
            with self.store.writing() as db:
                db.execute("UPDATE docs SET status = 'failed', note = ? WHERE path = ? AND status = 'working'", (why, str(path)))
        except sqlite3.Error:  # it stays "working" and is tried again at the next start
            traceback.print_exc()

    def _pictures_due(self):
        """With a level that swaps: are there documents to describe, and has nobody asked anything for a while?"""
        if time.time() - self.asked < SWAP_IDLE or time.time() - self.swap_failed < SWAP_RETRY:
            return False
        return self.store.db.execute("SELECT 1 FROM docs WHERE status = 'done' AND enriched = 0 LIMIT 1").fetchone() is not None

    def _swap_check(self):
        """With a level that swaps: the pictures turn while documents wait to be described and nobody asks, else the answers turn."""
        if self.mode is None or self.chat is None or self.waiting:
            return
        if self.mode == "answers" and self._pictures_due():
            self._switch("pictures")
        elif self.mode == "pictures" and not self.store.db.execute("SELECT 1 FROM docs WHERE status = 'done' AND enriched = 0 LIMIT 1").fetchone():
            self._switch("answers")

    def _switch(self, mode):
        """Stop the language model and start it again for the other turn. Background work lets go of it first, as for a change of settings."""
        self.waiting += 1
        try:
            with self.asking:
                if self.mode in (None, mode):
                    return
                self.mode = mode
                old, self.chat = self.chat, None
                if old:
                    old.close()
        finally:
            self.waiting -= 1
        self.try_again()

    def _enrich_one(self):
        """Describe one more document when there is nothing else to do, books marked read first. A level that swaps describes only in its
        pictures turn: without the part that reads pictures, a document would be marked described without its pictures."""
        row = self.store.db.execute("SELECT id, title FROM docs WHERE status = 'done' AND enriched = 0 ORDER BY read DESC, id LIMIT 1").fetchone()
        if not row or self.waiting or self.chat is None or self.mode == "answers":
            return
        (doc, title), chat = row, self.chat
        try:
            self.working = {"file": title, "what": "describing", "done": 0, "total": 0, "later": True}  # it can be searched already
            enrich(self.store, self.embedder, _Polite(self), doc, self._progress, self.pack)
        except Exception as e:
            if not self.stopping.is_set() and self.chat is chat and not self._chat_stopped(chat) and shutil.disk_usage(self.home).free > ROOM:
                self.note(f"{title}: could not be described ({type(e).__name__}: {e})")
                with self.store.writing() as db:
                    db.execute("UPDATE docs SET enriched = -1 WHERE id = ?", (doc,))
        self.working = {}

    # --- library

    def note(self, text, good=""):
        """good: what the window says in a message of its own: that a problem is over ("answers", "disk") or that a file was there already ("same")."""
        self.log.append({"at": time.time(), "text": text, "good": good})

    def setting(self, name, default=""):
        row = self.store.db.execute("SELECT value FROM settings WHERE name = ?", (name,)).fetchone()
        return row[0] if row else default

    def set(self, name, value):
        with self.store.writing() as db:
            db.execute("INSERT INTO settings VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value", (name, str(value)))

    def unfinished(self):
        """Files that were being indexed or waiting when the app was closed."""
        paths = dict.fromkeys(p for (p,) in self.store.db.execute("SELECT path FROM docs WHERE status = 'working' UNION ALL SELECT * FROM (SELECT path FROM queue ORDER BY rowid)"))
        for p in paths:
            if not pathlib.Path(p).exists():
                self._failed(p, "the file was moved or deleted before it was read. Add it again.")
        return [p for p in paths if pathlib.Path(p).exists()]

    def _queue(self, paths, unread=False):
        with self.store.writing() as db:
            db.executemany("INSERT INTO queue VALUES (?, ?) ON CONFLICT(path) DO UPDATE SET unread = max(unread, excluded.unread)", [(str(p), int(unread)) for p in paths])
        for p in paths:
            self.jobs.put(p)

    def _unqueue(self, path):
        with self.store.writing() as db:
            db.execute("DELETE FROM queue WHERE path = ?", (str(path),))

    def cancel(self, path):
        """Take a file out of the queue, or stop adding it. In a watched folder it stays out until the user adds it again."""
        if self.adding and path == self.adding:
            self.adding = None  # noticed at the next page
            return
        with self.jobs.mutex:
            if path in self.jobs.queue:
                self.jobs.queue.remove(path)
        self._unqueue(path)
        self._seen(path, removed=1)

    def add(self, paths):
        """Queue PDF files and every PDF in folders. Returns how many were queued."""
        n = 0
        for p in map(pathlib.Path, paths):
            files = pdfs(p) if p.is_dir() else [str(p)] if p.is_file() else []
            with self.store.writing() as db:
                db.executemany("DELETE FROM files WHERE path = ?", [(f,) for f in files])  # the user wants them back
            self._queue(files)
            n += len(files)
        return n

    def watch(self, folder):
        folders = set(json.loads(self.setting("folders", "[]"))) | {str(folder)}
        self.set("folders", json.dumps(sorted(folders)))
        return self.add([folder])

    def _seen(self, path, removed=0):
        with contextlib.suppress(OSError), self.store.writing() as db:
            db.execute("INSERT OR REPLACE INTO files VALUES (?, ?, ?)", (str(path), os.path.getmtime(path), removed))

    def _watch(self, every=60):
        """Look for new and changed files in the watched folders, at most once a minute."""
        if time.time() - getattr(self, "_looked", 0) < every:
            return
        self._looked = time.time()
        known = {p for (p,) in self.store.db.execute("SELECT path FROM docs")}
        seen = {p: (changed, removed) for p, changed, removed in self.store.db.execute("SELECT * FROM files")}
        for folder in json.loads(self.setting("folders", "[]")):
            for f in pdfs(folder) if pathlib.Path(folder).is_dir() else []:
                changed, removed = seen.get(f, (None, 0))
                try:
                    if removed or changed == os.path.getmtime(f):
                        continue
                except OSError:
                    continue
                if changed is None and f in known:  # indexed before the app kept these dates
                    self._seen(f)
                else:
                    self._queue([f])

    def set_read(self, ids, read):
        with self.store.writing() as db:
            db.executemany("UPDATE docs SET read = ? WHERE id = ?", [(int(bool(read)), int(i)) for i in ids])

    def library(self):
        rows = self.store.db.execute(
            "SELECT d.id, d.title, d.author, d.dated, d.pages, d.read, d.status, d.note, d.card, d.path, d.enriched,"
            " (SELECT group_concat(status || ':' || n) FROM (SELECT status, count(*) n FROM pages WHERE doc = d.id GROUP BY status)) FROM docs d ORDER BY d.title COLLATE NOCASE")
        out, old = [], outdated(self.store)
        for i, title, author, dated, pages, read, status, note, card, path, enriched, counts in rows:
            card = json.loads(card) if card else {}
            year = re.search(r"(?<!\d)(1[5-9]\d\d|20\d\d)(?!\d)", pathlib.Path(path).stem)  # undated: the year in the file's name, if it has one
            out.append({"id": i, "title": document.shown_title(title, path), "author": author, "date": dated or (year[1] if year else None), "pages": pages, "read": bool(read), "status": status, "note": note,
                        "newer": old.get(i), "kind": card.get("kind", ""), "about": card.get("about", ""), "file": pathlib.Path(path).name, "folder": str(pathlib.Path(path).parent),
                        "described": enriched == 1, "again": self.again.get(path) if status == "working" else None, "page_status": dict((k, int(n)) for k, n in (x.split(":") for x in (counts or "").split(",") if x))})
        return out

    def state(self):
        docs = self.library()
        for d in docs:
            if d["status"] != "working":
                self.again.pop(str(pathlib.Path(d["folder"]) / d["file"]), None)
        have = {(d["folder"], d["file"]) for d in docs}
        with self.jobs.mutex:
            jobs = [pathlib.Path(p) for p in ([self.working["path"]] if self.working.get("path") else []) + list(self.jobs.queue)]  # a file that is just being opened has no row yet
        unread = {p for (p,) in self.store.db.execute("SELECT path FROM queue WHERE unread = 1")}
        return {"docs": docs, "drive": self.home.drive, "storage": sys.platform in ("win32", "darwin"), "waiting": [{"file": p.name, "path": str(p), "read": str(p) not in unread, "again": self.again.get(str(p))} for p in jobs if (str(p.parent), p.name) not in have][:500], "disk": self.disk and {"free": self.disk, "need": ROOM},
                "tries": self.tries[-9:], "queue": self.jobs.qsize(), "working": self.working, "problem": self.problem, "trouble": self.trouble if self.problem else {}, "missing": self.missing() if self.problem else [],
                "ready": {"search": self.embedder is not None, "answers": self.chat is not None}, "mode": self.mode, "loading": self.loading.locked(), "search_only": self.setting("answers", "1") == "0", "log": list(self.log)[-8:], "platform": sys.platform,
                "folders": json.loads(self.setting("folders", "[]")), "models": str(self.models), "home": str(self.home),
                "download": self.fetching and self.fetching.state(), "ctx": self.setting("ctx", "16384"),
                "chat_model": self.model("chat"), "lighter": self.chat is not None and getattr(self, "level", None) is not None
                and self.level["name"] != (profiles.of("chat", self.model("chat")).get("levels") or [self.level])[0]["name"],
                "smaller_file": self.chat is not None and bool((getattr(self, "level", None) or {}).get("model")),
                "level": (getattr(self, "level", None) or {}).get("name") if self.chat is not None else None, "chat_models": {m: {"name": p["name"], "measured": p["measured"]} for m, p in profiles.PROFILES["chat"].items()},
                "size": sum(f["size"] for m in self.fetched() for f in manifest()[m]["files"]) if self.problem == "models" else 0}

    # --- questions

    def find(self, q, read_only=True, k=12, pictures=False):
        """words: the search model is being exchanged, so only the words were looked up, and the same search finds more in a moment."""
        model = self.embedder if self.embedder.free(0.2) else None
        hits = search(self.store, model, q, k=k, read_only=read_only, pictures=pictures)
        elsewhere = []
        if read_only and self.store.db.execute("SELECT EXISTS(SELECT 1 FROM docs WHERE read = 0)").fetchone()[0]:
            top = search(self.store, model, q, k=3, read_only=False)
            unread = {i for (i,) in self.store.db.execute("SELECT id FROM docs WHERE read = 0")}
            elsewhere = sorted({h["title"] for h in top if h["doc"] in unread})
        return {"hits": hits, "unread": elsewhere, "words": model is None}

    def ask(self, q, history=(), read_only=True):
        """Questions go before describing: with a level that swaps, in its pictures turn the model is started again for answers first."""
        self.waiting += 1
        try:
            self.asked = time.time()
            end = time.time() + SWAP_WAIT
            while True:  # a switch to pictures that began just before the question is undone too; it holds the model once it has the answers turn
                if self.mode == "pictures":
                    self._switch("answers")
                self.asking.acquire()
                if self.mode is None or self.mode == "answers" and (self.chat is not None or self.problem == "answers") or time.time() > end or self.stopping.is_set():
                    break
                self.asking.release()
                self.stopping.wait(0.2)
            with contextlib.ExitStack() as held:
                held.callback(self.asking.release)
                chat = self.chat if self.mode != "pictures" else None
                if chat is None:
                    raise RuntimeError("the language model is not running")
                try:
                    yield from plain.answer(self.store, self.embedder, chat, q, history, read_only, pack=self.pack, crop=self.picture)
                except (OSError, http.client.HTTPException, ValueError):
                    if self._chat_stopped(chat):
                        raise RuntimeError("the language model stopped. It starts again by itself: ask again in a minute") from None
                    raise
        finally:
            self.waiting -= 1
            self.asked = time.time()

    def picture(self, doc, page, box=None, most=1000):
        """PNG of a page or a part of it."""
        row = self.store.db.execute("SELECT d.path, p.width, p.height FROM docs d JOIN pages p ON p.doc = d.id WHERE d.id = ? AND p.page = ?",
                                    (doc, page)).fetchone()
        if row is None:
            raise KeyError("no such page")
        return self.readers.use(row[0], lambda reader: reader.crop(page - 1, box or (0, 0, row[1] or 612, row[2] or 792), False, most)[0])

    def place(self, doc, page, parts, keys=()):
        """Where these parts of a page stand: {"width", "height", "boxes", "strong"}, a few boxes to draw; strong: the lines among them that hold
        the claim's amounts, dates or codes (keys), to be marked more strongly and scrolled to."""
        db = self.store.db
        row = db.execute("SELECT d.path, p.width, p.height, l.runs FROM docs d JOIN pages p ON p.doc = d.id LEFT JOIN lines l ON l.doc = p.doc AND l.page = p.page"
                         " WHERE d.id = ? AND p.page = ?", (doc, page)).fetchone()
        if row is None:
            raise KeyError("no such page")
        out, strong = [], []
        if parts and row[3]:  # a scan: its lines were kept, since finding them again takes seconds
            runs = [(r[:4], r[4]) for r in json.loads(row[3])]
        elif parts:
            try:
                runs = self.readers.use(row[0], lambda reader: reader.runs(page - 1))
            except ReaderError:
                runs = []
        for part in parts:
            found = places.find(part, runs)
            out += places.merged(found, row=part.lstrip().startswith("|"))
            strong += places.merged(places.holding(runs, found, keys), row=True)
        return {"width": row[1], "height": row[2], "boxes": out, "strong": strong}

    def cover(self, doc):
        """A small JPEG of the first page, kept on disk."""
        from PIL import Image
        row = self.store.db.execute("SELECT sha256 FROM docs WHERE id = ? AND status = 'done'", (doc,)).fetchone()
        if row is None:
            raise KeyError("no such document")
        kept = self.home / "covers" / f"{row[0]}.jpg"
        if not kept.exists():
            image = Image.open(io.BytesIO(self.picture(doc, 1))).convert("RGB")
            image.thumbnail((360, 460))
            out = io.BytesIO()
            image.save(out, "JPEG", quality=82)
            with contextlib.suppress(OSError):  # a full disk must not hide the cover
                kept.parent.mkdir(exist_ok=True)
                kept.write_bytes(out.getvalue())
            return out.getvalue()
        return kept.read_bytes()

    def storage(self):
        """Show where the computer lists what takes up room on its disks."""
        if sys.platform == "win32":
            os.startfile("ms-settings:storagesense")
        elif sys.platform == "darwin":
            subprocess.run(["open", "x-apple.systempreferences:com.apple.settings.Storage"], check=True, timeout=20)

    def open_file(self, doc):
        """Show the PDF in the program that the computer uses for PDFs."""
        path = self.store.db.execute("SELECT path FROM docs WHERE id = ?", (doc,)).fetchone()[0]
        if not pathlib.Path(path).exists():
            raise ValueError("The file is no longer at " + path)
        if sys.platform == "win32":
            os.startfile(path)
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path])

    def index_again(self, ids):
        for i in ids:
            path, read, title = self.store.db.execute("SELECT path, read, title FROM docs WHERE id = ?", (int(i),)).fetchone()
            if pathlib.Path(path).exists():
                self.again[path] = document.shown_title(title, path)
                self.remove([i], forget=False)
                self._queue([path], unread=not read)

    def problems(self, doc):
        """Pages that were not read normally, with the reason."""
        rows = self.store.db.execute("SELECT page, status, note FROM pages WHERE doc = ? AND (status IN ('failed', 'image-only') OR note != '') ORDER BY page", (doc,))
        return [{"page": p, "status": s, "note": n} for p, s, n in rows]

    def remove(self, ids, forget=True):
        """Take documents out of the library. forget: also the app's own copy of a dropped file, and don't add it again from a watched folder."""
        for i in map(int, ids):
            row = self.store.db.execute("SELECT path, sha256 FROM docs WHERE id = ?", (i,)).fetchone()
            if row:
                self.readers.let_go(row[0])
            self.store.drop_doc(i)
            if row and forget:
                self._seen(row[0], removed=1)
                mine = [self.home / "covers" / f"{row[1]}.jpg"] + [pathlib.Path(row[0])] * (pathlib.Path(row[0]).parent == self.home / "files")
                for f in mine:
                    with contextlib.suppress(OSError):
                        f.unlink(missing_ok=True)

    def close(self):
        self.stopping.set()
        if self.worker:
            self.worker.join(10)  # it stops after the page in hand
        for x in (self.chat, self.embedder, self.readers):
            if x is not None:
                x.close()
        guard.release()


class _Polite:
    """The chat model for background work: lets a waiting question go first."""

    def __init__(self, app):
        self.app, self.chat, self.sees = app, app.chat, app.chat.sees

    def ask(self, *args, **kw):
        while True:
            while self.app.waiting:
                time.sleep(0.1)
            try:
                with self.app.asking:
                    if getattr(self.app, "mode", None) is not None and self.app.chat is not self.chat:  # it has swapped turns: the document waits for the next pictures turn
                        raise RuntimeError("the language model was started again for answers")
                    return self.app.chat.ask(*args, **kw, stop=lambda: self.app.waiting or self.app.stopping.is_set())
            except qa.Interrupted:
                if self.app.stopping.is_set():
                    raise
