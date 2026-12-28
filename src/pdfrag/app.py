"""The running app: one library, the local model servers, and a background worker that indexes and enriches."""
import collections
import contextlib
import hashlib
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
import types

import psutil

from . import answer as qa
from . import document, fetch, gpu, guard, once, packs, places, plain, profiles
from .editions import outdated
from .engine import Finder, Ocr, OcrInterrupted, card_memory, free_memory, mac_available, memory_users
from .enrich import enrich, ocr_pictures, ocr_scans, realign, rescan
from .ingest import ingest
from .reader import KEYS, Changed, Locked, Reader, ReaderError, Readers
from .evidence import words
from .search import STOP, follows, listed, meant, rarity, search, stem
from .store import Store, pdfs

CHAT = profiles.default("chat")      # the defaults; the settings may name another model that has a profile
EMBED = profiles.default("search")
ROOM = 500e6  # bytes that must stay free on the disk
# Leave room for macOS and other programs. kern.memorystatus_level counts compressible pages as
# available: with 3 GiB reserved, a 16 GB Mac reporting 13.3 GB available (9.3 GB used) started
# the full 12B QAT light level and swapped 528 MB on the first question; 4 GiB selects q3 instead.
MAC_KEEP_MIB = 4096
SWITCH = 0.0001
SWAP_IDLE = 90  # seconds without a question before a level that swaps (profiles.swapping) runs with the part that reads pictures
SWAP_WAIT = 300  # seconds that a question waits for the server to be started again without that part
SWAP_RETRY = 1800  # seconds before the pictures turn is tried again after it could not start
GONE = "it was moved or deleted before it was read, or its drive is not connected. When it is there again, select it here and press “Refresh from file”."
SCAN_RETRY = 300  # seconds before the part that reads scans is started again after it failed; twice as long after each further failure, up to a day


PORTABLE = "portable.txt"  # beside the program: a portable copy, which keeps everything in the folder "data" next to it


def portable(exe=None):
    """The data folder of a portable copy, or None. Only a built program can be one; deleting its folder removes everything."""
    if exe is None and not getattr(sys, "frozen", False):
        return None
    here = pathlib.Path(exe or sys.executable).parent
    return here / "data" if (here / PORTABLE).exists() else None


POINTER = "location.json"  # in the usual data folder, after the library and models were moved elsewhere (for a library kept on another drive)


STAYS = (POINTER, once.LOCK, once.ADDRESS, once.ADDRESS + ".new")


def base_dir():
    """Where the app keeps its data unless it was moved: PDFRAG_HOME, a portable copy's folder, or the system's place for app data."""
    if os.environ.get("PDFRAG_HOME"):
        return pathlib.Path(os.environ["PDFRAG_HOME"])
    if portable():
        return portable()
    if sys.platform == "win32":
        return pathlib.Path(os.environ["LOCALAPPDATA"]) / "pdfrag"
    if sys.platform == "darwin":
        return pathlib.Path.home() / "Library/Application Support/pdfrag"
    return pathlib.Path(os.environ.get("XDG_DATA_HOME") or pathlib.Path.home() / ".local/share") / "pdfrag"


def data_dir():
    """The data folder: the usual one, or where the user moved it. A moved folder that is not there (a drive not plugged in) is not
    replaced by an empty new library: the app says so."""
    base = base_dir()
    try:
        moved = json.loads((base / POINTER).read_text(encoding="utf-8"))["home"]
    except (OSError, ValueError, KeyError, TypeError):
        return base
    if not (pathlib.Path(moved) / "library.db").exists():  # a drive that is not connected: no empty library in its place, and the window says so
        LOST.append(moved)
        return base
    return pathlib.Path(moved)


LOST = []  # a moved data folder that was not found at start


def folder_size(folder, skip=()):
    total = 0
    for root, _, files in os.walk(folder):
        for f in files:
            if not (pathlib.Path(root) == pathlib.Path(folder) and f in skip):
                with contextlib.suppress(OSError):
                    total += (pathlib.Path(root) / f).stat().st_size
    return total


def free_up(short):
    """What the user is asked when written answers wait for memory: how much to free, in half gigabytes, rounded up."""
    gb = max(0.5, math.ceil(short / 2**30 * 2) / 2)
    return f"Close programs that use about {gb:g} GB of memory, and written answers start by themselves."


def find_server(home):
    """llama-server: shipped with the app, or in the data folder. When both CUDA and Vulkan builds are bundled (Linux),
    prefer CUDA if a compatible NVIDIA driver and card are present, else Vulkan if a hardware Vulkan GPU is present;
    never fall back to the processor."""
    name = "llama-server.exe" if sys.platform == "win32" else "llama-server"
    if os.environ.get("PDFRAG_LLAMA"):
        return pathlib.Path(os.environ["PDFRAG_LLAMA"])
    for root in (pathlib.Path(getattr(sys, "_MEIPASS", home)) / "llama", home / "llama"):
        cuda, vulkan = root / "cuda" / name, root / "vulkan" / name
        if cuda.is_file() or vulkan.is_file():
            cuda_bad = gpu.check(cuda) if cuda.is_file() else {"kind": "none"}
            if cuda.is_file() and cuda_bad is None and free_memory(cuda):
                return cuda
            if vulkan.is_file() and gpu.vulkan_ready(vulkan):
                return vulkan
            if cuda.is_file() and cuda_bad and cuda_bad.get("kind") in ("driver", "card"):
                return cuda
            return vulkan if vulkan.is_file() else cuda
        if found := sorted(root.rglob(name)):
            return found[-1]
    return None


def manifest():
    return json.loads(pathlib.Path(__file__).with_name("models.json").read_text(encoding="utf-8"))


def told(result, again=False):
    """What became of a file, in plain words. result: {page status: number of pages}, or None; again: it was in the library and was read once more."""
    if result is None:
        return "already in the library"
    n = sum(result.values())
    if result == {"failed": 1}:
        return "could not be read. The library says why."
    extra = [f"{k} {w}" for s, w in (("ocr", "scanned"), ("image-only", "without text"), ("failed", "could not be read")) if (k := result.get(s))]
    return f"{'the file was read again, ' * again}{n} page{'s' * (n != 1)}{'' if again else ' added'}" + (f" ({', '.join(extra)})" if extra else "")


class Stopping(Exception):
    """The app is being closed: what was begun is begun anew at the next start."""


class Cancelled(Exception):
    """The user doesn't want the file that is being added."""


class App:
    def __init__(self, home=None):
        self.home = pathlib.Path(home or data_dir())
        self.home.mkdir(parents=True, exist_ok=True)
        self.store = Store(self.home / "library.db")
        self.again = self.store.again()  # path: the title of a document that is read again, so that its row keeps its name meanwhile (ux-2: student)
        self.pack = packs.load(self.setting("pack", "generic"))
        self.models = pathlib.Path(os.environ.get("PDFRAG_MODELS") or self.home / "models")
        self.server = find_server(self.home)
        self.embedder = self.chat = self.fetching = None
        self.problem, self.trouble = "", {}  # problem: models, server, search or answers; trouble: why, what to do, and the memory in bytes that is needed and free
        self.working, self.log = {}, collections.deque(maxlen=200)
        self.adding = None  # the file that is being added; None stops it
        self.disk, self.tries = None, []  # disk: free bytes while it is nearly full; tries: when the language model failed to start
        self.short = None
        self.jobs, self.stopping = queue.Queue(), threading.Event()
        self.asking = threading.Lock()  # the chat model serves one request at a time; questions go before enrichment
        self.waiting = 0
        self.loading, self.stops = threading.Lock(), []  # stops: when the language model stopped by itself
        self.worker = None
        self.readers = Readers()
        self.mode = None  # with a level that swaps: "pictures" while documents are described, "answers" otherwise; None for other levels
        self.unaligned = set()  # scans whose file is out of reach: see _realign_one
        self.away = False  # the language model has left the card to the one that reads scans, and comes back by itself
        self.asked = 0.0  # when the last question was asked or answered
        self.swap_failed = 0.0  # when the pictures turn last could not start
        self.moving = getattr(self, "moving", None)  # {what, done, total, to, error}: the library and models being moved to another folder

    # --- models

    def needed(self, chat=None):
        """chat: as if this language model were chosen."""
        if self.setting("answers", "1") == "0":
            return [self.model("search")]
        chat = chat or self.model("chat")
        desc = profiles.describer(profiles.of("chat", chat))
        return list(dict.fromkeys([self.model("search"), self.model("ocr"), *([desc] if desc else []), chat]))

    def fetched(self, chat=None):
        """What the download step fetches: the models needed, and on a Mac with 16 GB or less also the smallest file of the chat model, since
        the computer's memory is the card's there and with other programs open only that one usually fits. It is not needed to start."""
        more = []
        if self.setting("answers", "1") == "0":
            return list(dict.fromkeys([*self.needed(chat), self.model("ocr")]))
        levels = profiles.of("chat", chat or self.model("chat")).get("levels", [])
        smallest = [x["model"] for x in levels if x.get("model")][-1:]
        if sys.platform == "darwin" and self.setting("answers", "1") != "0" and psutil.virtual_memory().total <= 16 * 2**30:
            more = smallest
        elif self.setting("answers", "1") != "0" and smallest:  # a card smaller than every level of the model's own file runs only a smaller one (Linux T1000, 8 GB:
            card = self._card_mib()                               # the q3 file was never fetched and had to be placed by hand, 0.2.1 release check)
            own = [x.get("need_mib") or 0 for x in levels if not x.get("model")]
            if card is not None and own and card < min(own):
                more = smallest
        return list(dict.fromkeys(self.needed(chat) + more))

    def _card_mib(self):
        """MiB on the largest graphics card, asked once; None without a card or a server to ask."""
        if not hasattr(self, "_card"):
            self._card = card_memory(self.server) if getattr(self, "server", None) else None
        return self._card

    def _download_size(self, chat=None):
        return sum(f["size"] for m in self.fetched(chat) for f in manifest()[m]["files"])

    def _have_model(self, model_id, want=None):
        want = want or manifest()
        if model_id not in want:
            return False
        return all((self.models / model_id / f["name"]).exists() and (self.models / model_id / f["name"]).stat().st_size == f["size"]
                   for f in want[model_id]["files"])

    def _to_fetch(self, model, profile):
        """Bytes that choosing this chat model would download."""
        want = manifest()
        return sum(f["size"] for m in {model, profiles.describer(profile) or model} if m in want and not self._have_model(m, want) for f in want[m]["files"])

    def _installed_chat(self):
        """A chat model whose files (and any describer's files) are complete on disk, preferring the highest recommended tier."""
        want = manifest()
        have = []
        for m, p in profiles.PROFILES["chat"].items():
            desc = profiles.describer(p)
            if self._have_model(m, want) and (not desc or self._have_model(desc, want)):
                have.append((bool(p.get("recommended", p.get("default"))), p.get("tier", 0), m))
        return max(have)[2] if have else None

    def _fit_room_mib(self):
        """Total memory available for tier sizing (card MiB on Windows/Linux, or usable Mac RAM MiB), or None if unknown."""
        if sys.platform == "darwin":
            return psutil.virtual_memory().total / 2**20 - MAC_KEEP_MIB
        if getattr(self, "card", None) is None and self.server and not getattr(self, "_card_probed", False):
            self._card_probed = True
            self.card = card_memory(self.server)
        return getattr(self, "card", None)

    def model(self, kind):
        """The model of that kind in use: an explicit setting wins; else for chat, any complete model already on disk stays in use so updates
        never break a working setup or start a large download unasked; only when none is installed is the best fit for this machine chosen."""
        picked = self.setting(f"{kind} model")
        if picked and picked in profiles.PROFILES[kind]:
            return picked
        if kind == "chat":
            return self._installed_chat() or profiles.best_fit("chat", self._fit_room_mib())
        return profiles.default(kind)

    def sizes(self):
        """The context sizes that the chat model offers, for cards with so many GB."""
        return {str(v) for v in profiles.of("chat", self.model("chat"))["ctx"].values()}

    def download(self, stop=False, now=False):
        if self.fetching and self.fetching.thread.is_alive():
            if stop:
                self.fetching.stopping.set()
            elif now:  # not after the pause between two attempts
                self.fetching.now.set()
        elif not stop:
            if self.setting("answers", "1") != "0" and not self.setting("chat model"):
                self.set("chat model", self.model("chat"))
            later = self.setting("next model")
            self.fetching = fetch.Download(self.models, manifest(), self.fetched(later or None))
            if later:
                threading.Thread(target=self._take_over, args=(self.fetching, later), daemon=True).start()

    def _lacks(self, chat):
        """Whether files are missing that answers with this language model need."""
        return not all(self._have_model(m) for m in (chat, profiles.describer(profiles.of("chat", chat)) or chat, self.model("ocr")))

    def _take_over(self, download, later):
        """The language model that was chosen for later takes over when its files are there."""
        download.thread.join()
        if self.fetching is download and self.setting("next model") == later and not self._lacks(later) and not self.stopping.is_set():
            self.choose("chat model", later)

    def _stop_fetching(self):
        """What has arrived stays."""
        if self.fetching:
            self.fetching.stopping.set()
            self.fetching.now.set()
            self.fetching.thread.join(15)
            if self.fetching.thread.is_alive():
                raise ValueError("The download is still stopping. Try again in a moment.")
            self.fetching = None

    def missing(self):
        """Model files that are not there yet, with their sizes."""
        want = manifest()
        return [f"{m}/{f['name']}" for m in self.needed() for f in want[m]["files"]
                if not (self.models / m / f["name"]).exists() or (self.models / m / f["name"]).stat().st_size != f["size"]]

    def start(self):
        sys.setswitchinterval(SWITCH)
        later = self.setting("next model")
        if later and (not self._lacks(later) or self.missing()):
            self.set("chat model", later)
            self.set("next model", "")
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
            if self._disk_full() or self._held():
                continue
            path = self._take()
            if path is None:
                try:
                    self._size(False)
                except OSError as e:
                    self.note(str(e))
                    continue
                self._swap_check()
                self._realign_one()
                if self.jobs.empty():
                    gone = self.store.removals()
                    self._enrich_one()
                    if self.store.removals() == gone and not self.waiting:
                        self.store.settle_words()
                self._watch()
                continue
            if self._disk_full(path):  # it filled up while nothing was waiting
                continue
            try:
                changed = self._changed(path)
                self.working = {"file": pathlib.Path(path).name, "path": path, "what": "opening", "done": 0, "total": 0}
                try:
                    self._size(True)
                    self.short = None
                except OSError as e:
                    self._hold(path, e)
                    continue
                if self.adding is None:
                    raise Cancelled
                again = path in self.again
                result = ingest(self.store, self.embedder, path, self._progress, self.pack)
                with self.store.writing() as db:
                    db.execute("UPDATE docs SET read = 0 WHERE path = :path AND EXISTS (SELECT 1 FROM queue WHERE path = :path AND unread = 1)", {"path": path})
                self._seen(path, changed=changed)
                self._unqueue(path)
                self.note(f"{pathlib.Path(path).name}: " + (told(result, again) if result is not None else self._same(path)), good="" if result else "same")
                threading.Thread(target=self._warm, args=(path,), daemon=True).start()  # its pages are the next ones to be looked at
                self.adding = None
            except Stopping:
                return
            except Cancelled:
                self._called_off(path)
            except (OSError, sqlite3.OperationalError) as e:  # the search model is slow or gone, or the file is out of reach: try again later, then give up
                full = shutil.disk_usage(self.home).free < ROOM
                tries[path] = tries.get(path, 0) + (not full)
                if tries[path] < 3:
                    self._back(path, last=True)
                    self.stopping.wait(2)
                else:
                    del tries[path]
                    self._give_up(path, f"indexing was interrupted ({e})" if os.path.exists(path) else GONE)
            except Exception as e:  # a bad file must not stop the others
                traceback.print_exc()
                self._give_up(path, f"{type(e).__name__}: {e}")
            self.working = {}

    def _take(self):
        """The next file, or None after a second without one. From the same moment on it is the one being added, so that it can always be cancelled."""
        with self.jobs.not_empty:
            if not self.jobs.queue:
                self.jobs.not_empty.wait(1)
            self.adding = self.jobs.queue.popleft() if self.jobs.queue else None
            return self.adding

    def _back(self, path, last=False):
        """The file goes back to the others, unless it was cancelled meanwhile."""
        with self.jobs.mutex:
            wanted, self.adding = self.adding is not None, None
            if wanted:
                self.jobs.queue.append(path) if last else self.jobs.queue.appendleft(path)
        if not wanted:
            self._called_off(path)

    def _give_up(self, path, why):
        with self.jobs.mutex:
            wanted, self.adding = self.adding is not None, None
        self._failed(path, why) if wanted else self._called_off(path)

    def _called_off(self, path):
        again = path in self.again
        self.remove([i for (i,) in self.store.db.execute("SELECT id FROM docs WHERE path = ? AND status = 'working'", (path,))], forget=not again)
        self._unqueue(path)
        if not again:
            self._seen(path, removed=1)
        self.note(f"{pathlib.Path(path).name} was not {'read again' if again else 'added'}.")

    def _warm(self, path):
        """The first pages that someone looks at needn't wait for the start of a process."""
        with contextlib.suppress(ReaderError, OSError):
            self.readers.use(path, lambda reader: None)

    def choose(self, name, value, fetch=False):
        """Change a setting that the window may change; the language model starts again when it has to. fetch: download a language model that is
        not there yet, and go on with the present one until it is."""
        if name == "pack" and value in packs.names():  # what the app looks for beyond pages; it holds from the next document that is read and the next question
            self.set(name, value)
            self.pack = packs.load(value)
            return
        if not (name == "answers" and value in ("0", "1") or name == "ctx" and value in self.sizes() or name == "chat model" and value in profiles.PROFILES["chat"]):
            raise ValueError("no such setting")
        current = self.model("chat") if name == "chat model" else self.setting(name, {"answers": "1", "ctx": "16384"}[name])
        later = self.setting("next model")
        if name == "chat model" and (later or fetch and current != value and self.problem != "models" and self._lacks(value)):
            self._stop_fetching()
            self.set("next model", value if fetch and current != value and self._lacks(value) else "")
            if self.setting("next model"):
                self.set("chat model", current)
                return self.download()
        if current == value and (name != "chat model" or self.setting("chat model")):
            return
        going = False
        if name == "chat model" and self.fetching:  # a download of the former choice: what has arrived stays, and the files of the new one come instead
            going = self.fetching.thread.is_alive()
            self._stop_fetching()
        self.set(name, value)
        self.set("took", "[]")  # another model or another length: the times so far say nothing about it
        self._close_chat()
        if going and self.missing():
            self.download()
        self.try_again()

    def _close_chat(self):
        self.waiting += 1  # background work lets go of the model
        try:
            with self.asking:
                old, self.chat = self.chat, None
                if old:
                    old.close()
        finally:
            self.waiting -= 1

    def restart_chat(self):
        """Start the language model again, now that more memory may be free."""
        if self.setting("answers", "1") == "0":
            return
        self._close_chat()
        self.try_again()

    def try_again(self):
        """Start the language model, if it should run and doesn't."""
        if self.embedder and not self.missing():
            threading.Thread(target=self._start_chat, daemon=True).start()

    def _read_index(self):
        """One search that nobody asked for: it brings the index from the disk, so that the first question needn't wait for it (ux-5: 9 s in the large library)."""
        with contextlib.suppress(Exception):  # the app may be closing, or the library is busy: then the first question does it
            self.find("contents", k=1)
        with contextlib.suppress(Exception):
            self.readers.warm(self.home, self.stopping.is_set)

    def _start_search(self):
        try:
            before = free_memory(self.server)
            self.card = card_memory(self.server)
            self.embedder = Finder(self.server, self.models / self.model("search"), "-ngl", 99, log=self.home / "embedder.log")
            after = free_memory(self.server)
            self.search_mib = max(0, (before - after) / 2**20) if before is not None and after is not None else 0
            threading.Thread(target=self._read_index, daemon=True).start()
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
                profile = profiles.of("chat", want[2])
                free = free_memory(self.server)  # what the app has on the card: free now and what its small search model holds
                room = None if free is None else free / 2**20 + getattr(self, "search_mib", 0)
                mac = mac_available()  # on a Mac the card's memory is the computer's: what macOS can give without swapping, less some for the rest
                if mac is not None:
                    room = min(x for x in (room, mac / 2**20 - MAC_KEEP_MIB + getattr(self, "search_mib", 0)) if x is not None)
                there = lambda x: (mac is None or "--no-mmproj-offload" not in x.get("picture_args", ())) and all(f.exists() for f in files_of(x.get("model", want[2])))  # a level that runs a smaller file needs it downloaded; on a Mac everything stays on Metal
                level = profiles.level(profile, int(want[1]), room, there, strict=mac is not None)
                if os.environ.get("PDFRAG_LEVEL"):  # for measuring one level by itself, whatever fits
                    name = os.environ["PDFRAG_LEVEL"]
                    try:
                        level = profiles.named(profile, name, int(want[1]))
                    except KeyError:
                        level = None
                    missing = [f for f in files_of(level.get("model", want[2]))] if level else []
                    missing = [f for f in missing if not f.exists()]
                    if level is None or missing:  # the thread used to end on the error and answers never came, with no word (0.2.1 release check on Linux)
                        why = (f"The level {name!r} chosen by PDFRAG_LEVEL needs {', '.join(f.name for f in missing)}, which is not downloaded." if level else
                               f"There is no level {name!r} (PDFRAG_LEVEL) for this model; it has {', '.join(x['name'] for x in profile.get('levels') or [])}.")
                        self._fail("answers", why, "Download that file into the models folder, or start without PDFRAG_LEVEL to let the app choose.")
                        return
                elif level and room is not None and (level.get("need_mib") or 0) + profile.get("spare_mib", 0) > room and self.fetching and self.fetching.thread.is_alive() and not self.setting("next model"):
                    self.stopping.wait(2)
                    continue
                if level is None:  # nothing fits now; it starts by itself when other programs give memory back
                    least = min((x.get("need_mib") or 0 for x in profile.get("levels", []) if not profiles.swapping(x) and there(x)), default=0) + profile.get("spare_mib", 0)
                    need = (least + MAC_KEEP_MIB - getattr(self, "search_mib", 0)) * 2**20  # what macOS must count as available
                    self._fail("answers", "", free_up(need - (mac or 0)), need=need, free=mac)
                    self.stopping.wait(3)
                    continue
                self.problem, self.level = "", level
                describer = profiles.describer(profile)
                swap = profiles.swapping(level) or ({"describer": describer} if describer else None)
                if not swap:
                    self.mode = None
                elif self.mode is None:
                    self.mode = "pictures" if self._pictures_due() else "answers"
                if swap and self.mode == "pictures" and describer:
                    desc_prof = profiles.of("chat", describer)
                    desc_there = lambda x: (mac is None or "--no-mmproj-offload" not in x.get("picture_args", ())) and all(f.exists() for f in files_of(x.get("model", describer)))
                    desc_level = profiles.level(desc_prof, int(want[1]), room, desc_there, strict=mac is not None)
                    if desc_level is None:
                        self.swap_failed, self.mode = time.time(), "answers"
                        continue
                    files = files_of(desc_level.get("model", describer))
                    mmproj = next((f for f in files if "mmproj" in f.name), None)
                    ctx, pic_args, extra_args = desc_level["ctx"], desc_level["picture_args"], desc_level.get("args", ())
                else:
                    files = files_of(level.get("model", want[2]))
                    mmproj, ctx, pic_args, extra_args = next((f for f in files if "mmproj" in f.name), None), self.level["ctx"], self.level["picture_args"], self.level.get("args", ())
                    if swap and self.mode == "answers":
                        mmproj = None  # answers send no pictures (plain.LOOK = 0)
                    elif swap:
                        ctx = min(ctx, swap["ctx"])
                need = sum(f.stat().st_size for f in files) + 1.5e9
                mode, want = self.mode, wanted()
                try:
                    chat = qa.Chat(self.server, files[0], mmproj, ctx,
                                   think=self.setting("think", "0") == "1", pictures=pic_args, *extra_args, log=self.home / "chat.log")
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
                self.chat, self.away = chat, False
                if self.tries:
                    self.note("Written answers are available again.", good="answers")
                self.tries = []

    def _wait_for_memory(self, tries):
        """Start the language model as soon as the graphics card has room for it. Ends when somebody else has tried."""
        self.trouble = {**self.trouble, "users": memory_users()}
        coming = [m for m in self.fetched() if not self._have_model(m)]
        while not self.stopping.wait(15) and len(self.tries) == tries and self.problem == "answers" and self.chat is None:
            free = free_memory(self.server)
            if free is not None and len(self.tries) == tries and self.problem == "answers":
                self.trouble = {**self.trouble, "free": free, "users": memory_users()}
                if free >= self.trouble["need"] or coming and all(self._have_model(m) for m in coming):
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
                self._back(path)
            self.disk = free
            self.stopping.wait(2)
            return True
        if self.disk is not None:
            self.disk = None
            waits = list(self.jobs.queue)
            self.note("There is enough disk space again." + (f" Adding {pathlib.Path(waits[0]).name} now." if waits else ""), good="disk")
        return False

    def _hold(self, path, error):
        """The file goes back to the others, and all of them wait: it is not their fault that the search model doesn't start."""
        self._back(path)
        tries = self.short["tries"] + 1 if self.short else 1
        why, do = self._reason("embedder.log", error)
        self.working = {}
        self.short = {"why": why, "do": do, "memory": "memory" in why, "tries": tries, "again": time.time() + min(30, 2 ** tries)}

    def _held(self):
        """True while files wait for the search model. Between two attempts questions have it in its small size."""
        if self.short and not self.jobs.qsize():
            self.short = None
        if self.short is None or time.time() >= self.short["again"]:
            return False
        self.stopping.wait(0.5)
        return True

    def _progress(self, done, total, what):
        if self.stopping.is_set():
            raise Stopping
        if what == "aligning scans" and self.jobs.qsize():  # a file that the user adds goes first; this document comes again afterwards
            raise Stopping
        if what in ("reading", "indexing", "pictures") and self.adding is None:
            raise Cancelled
        self.working = {**self.working, "what": what, "done": done, "total": total, **({"pages": total} if what == "reading" else {})}

    def _failed(self, path, why):
        self.note(f"{pathlib.Path(path).name}: {why}")
        try:
            again = path in self.again
            self._unqueue(path)
            if again:
                for (i,) in self.store.db.execute("SELECT id FROM docs WHERE path = :path AND status = 'working' AND EXISTS(SELECT 1 FROM docs WHERE path = :path AND status = 'done')", {"path": path}).fetchall():
                    self.store.drop_doc(i)
            with self.store.writing() as db:
                db.execute("UPDATE docs SET status = 'failed', note = ? WHERE path = ? AND status = 'working'", (why, str(path)))
            if os.path.exists(path) or not self._deleted(path):
                self.store.add_unread(path, why)
        except sqlite3.Error:  # it stays "working" and is tried again at the next start
            traceback.print_exc()

    def _deleted(self, path):
        """Whether the file is gone from a watched folder that is there: whoever deletes one there doesn't miss it here."""
        return any(pathlib.Path(f).is_dir() and pathlib.Path(f) in pathlib.Path(path).parents for f in json.loads(self.setting("folders", "[]")))

    def _pictures_due(self):
        """With a level that swaps: are there documents to describe, and has nobody asked anything for a while?"""
        if not self.resumed:
            self._resume_scans()
        if time.time() - self.asked < SWAP_IDLE or time.time() - self.swap_failed < SWAP_RETRY:
            return False
        return self._next_doc() is not None

    def _swap_check(self):
        """With a level that swaps: the pictures turn while documents wait to be described and nobody asks, else the answers turn."""
        if self.mode is None or self.chat is None or self.waiting:
            return
        if self.mode == "answers" and self._pictures_due():
            self._switch("pictures")
        elif self.mode == "pictures" and not self._next_doc():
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

    scans_off = (0, 0.0)  # (how often in a row the part that reads scans failed, until when it is left alone)
    scans_missed = 0  # pages given up since the last one that was read
    put_off = {}  # {document: its file as it was when it could not be opened}
    resumed = False
    all_read = None  # the state of the library in which no scan was left to read: see _scans_for_search

    def _next_doc(self, scans=False):
        """The document to describe next, books marked read first: (id, title). Those that can't be read now are left out. scans: only one with scans to read."""
        closed, off = self.closed(), time.time() < self.scans_off[1]
        for doc, title, sha, path in self.store.db.execute("SELECT id, title, sha256, path FROM docs WHERE status = 'done' AND enriched = 0 ORDER BY read DESC, id").fetchall():
            if scans and not self.store.db.execute("SELECT 1 FROM pages WHERE doc = ? AND close = 1 LIMIT 1", (doc,)).fetchone():
                continue
            if sha not in closed and not (doc in self.put_off and self.put_off[doc] == self._file_as_it_is(path)) and not (off and self._unread(doc)[0]):
                return doc, title
        return None

    def _file_as_it_is(self, path):
        try:
            return str(path), os.path.getmtime(path)
        except OSError:
            return str(path), None

    def _put_off(self, doc):
        """Leave a document alone until its file changes or is back. False if it was taken out of the library meanwhile."""
        row = self.store.db.execute("SELECT path FROM docs WHERE id = ?", (doc,)).fetchone()
        if row:
            self.put_off = {**self.put_off, doc: self._file_as_it_is(row[0])}
        return row is not None

    def _resume_scans(self):
        """Once after the start: pages on which the reading failed are due again, also in documents that were given up for it."""
        self.resumed = True
        with self.store.writing() as db:
            for doc, enriched in db.execute("SELECT id, enriched FROM docs WHERE status = 'done' AND EXISTS (SELECT 1 FROM pages WHERE doc = docs.id AND (close = 2 OR close = 1 AND docs.enriched = -1))").fetchall():
                db.execute("DELETE FROM work WHERE doc = ? AND (what = 'step' AND item = 'scans' OR what = 'ocr' AND text = '')", (doc,))
                if enriched == 1:  # only the scans are left to do
                    db.executemany("INSERT OR REPLACE INTO work VALUES (?, 'step', ?, '')", [(doc, "card"), (doc, "pictures")])
                db.execute("UPDATE pages SET close = 1 WHERE doc = ? AND close = 2", (doc,))
                db.execute("UPDATE docs SET enriched = 0 WHERE id = ?", (doc,))

    def _unread(self, doc):
        """The scanned pages and the pictures of a document that the part that reads scans has not read yet."""
        todo = [pg for (pg,) in self.store.db.execute("SELECT page FROM pages WHERE doc = ? AND close = 1 ORDER BY page", (doc,))]
        done = set(self.store.finished(doc, "ocr")) | set(self.store.finished(doc, "scan"))
        need_scans = [pg for pg in todo if str(pg) not in done]
        need_pics = []
        if "pictures" not in self.store.finished(doc, "step") and self.setting("answers", "1") != "0":
            pic_done = set(self.store.finished(doc, "pic_ocr")) | set(self.store.finished(doc, "picture"))
            need_pics = [
                (pg, box) for pg, box in self.store.db.execute("SELECT page, box FROM passages WHERE doc = ? AND kind = 'picture' ORDER BY id", (doc,))
                if f"{pg} {box}" not in pic_done
            ]
        return need_scans, need_pics

    def _ocr_doc(self, doc, title):
        """Run GPU OCR on any unfinished scanned pages and clean bitmap pictures of doc, swapping self.chat off the card first when VRAM is tight.
        Returns True if enrichment can continue now, False if it yielded to a question, failed, or needs self.chat to restart first."""
        need_scans, need_pics = self._unread(doc)
        if not need_scans and (not need_pics or time.time() < self.scans_off[1]):
            return True
        ocr_model = self.model("ocr")
        ocr_dir = self.models / ocr_model
        if not self.server or not ocr_dir.exists():
            return True
        need = ((profiles.of("ocr", ocr_model).get("need_mib") or 3800) + 1024) * 2**20
        free = free_memory(self.server)
        mac = mac_available()
        # On a capped-level test (PDFRAG_LEVEL, e.g. 10 GB light on a 24 GB card) or tight card, swap chat off so peak stays within the level budget.
        fits_beside = not os.environ.get("PDFRAG_LEVEL") and (free is None or free >= need) and (mac is None or mac - MAC_KEEP_MIB * 2**20 >= need)
        swapped = False
        if not fits_beside:
            if time.time() - self.asked < SWAP_IDLE:  # not in the middle of a conversation: the next question would wait for the model
                return False
            with self.asking:
                if self.waiting or self.stopping.is_set():
                    return False
                old, self.chat, self.away = self.chat, None, self.chat is not None
                if old:
                    old.close()
                    swapped = True
        try:
            return self._read_scans(doc, title, ocr_dir) and not swapped
        finally:
            if swapped:
                self.try_again()

    def _read_scans(self, doc, title, folder):
        """A page on which it fails twice is left out until the next start. When it doesn't start, or fails on one page after the other, the fault is not the
        document's: it is left alone for a while. Without that, a card that holds one model at a time went back and forth between them for good."""
        stop = lambda: self.waiting > 0 or self.stopping.is_set()
        failed = collections.Counter()
        while True:
            need_scans, need_pics = self._unread(doc)
            first, started = (need_scans + need_pics + [None])[0], False
            try:
                with Ocr(self.server, folder, log=self.home / "ocr.log") as ocr:
                    started = True
                    if need_scans:
                        self.working = {"file": title, "what": "reading scans", "done": 0, "total": len(need_scans), "later": True}
                        ocr_scans(self.store, ocr, doc, self._progress, stop=stop)
                    if need_pics and not stop():
                        self.working = {"file": title, "what": "reading picture labels", "done": 0, "total": len(need_pics), "later": True}
                        ocr_pictures(self.store, ocr, doc, self._progress, stop=stop)
                self.scans_off, self.scans_missed = (0, 0.0), 0
                return True
            except OcrInterrupted:
                return False
            except Exception as e:
                if stop() or shutil.disk_usage(self.home).free < ROOM:
                    return False
                if isinstance(e, ReaderError):
                    if self._put_off(doc):
                        self.note(f"{title}: its scanned pages and pictures can't be read, because {e if isinstance(e, Changed) else f"the file can't be opened ({e})"}")
                    return False
                need_scans, need_pics = self._unread(doc)
                item = (need_scans + need_pics + [None])[0]
                if item is None:  # the document was taken out of the library meanwhile
                    return False
                if item != first:
                    self.scans_off, self.scans_missed = (0, 0.0), 0
                failed[item] += started
                if started and failed[item] < 2:
                    continue
                if not started or self.scans_missed:
                    tries = self.scans_off[0] + 1
                    wait = min(SCAN_RETRY * 2 ** (tries - 1), 86400)
                    self.scans_off, self.scans_missed = (tries, time.time() + wait), 0
                    why, do = self._reason("ocr.log", e)
                    self.note(f"Scans can't be read at the moment. {why} {do} It is tried again in {wait // 60} minutes.")
                    return False
                self.scans_missed = 1
                self.store.finish(doc, "ocr" if need_scans else "pic_ocr", item if need_scans else f"{item[0]} {item[1]}")
                self.note(f"{title}: {f'page {item}' if need_scans else f'the words in a picture on page {item[0]}'} could not be read ({type(e).__name__}: {e})."
                          + (" It is tried again at the next start." if need_scans else ""))

    def returning(self):
        """The language model is off the card for a moment, to let a scan be read: a question waits for it."""
        return self.away and self.chat is None and self.problem != "answers" and self.setting("answers", "1") != "0"

    def _realign_one(self):
        """Libraries read before 0.3 have the lines of their scans in the wrong places (a quarter stood on the right line). Once after the update, one document at
        a time and only when nothing else waits, the places are worked out again from the stored text and the page's picture; no model is needed, and no text
        changes. A document whose file is out of reach now is tried again at the next start."""
        if self.waiting:
            return
        left = self.setting("realign")
        if not left:  # a library from before, or a new one: then the list is empty for good
            left = json.dumps([d for (d,) in self.store.db.execute("SELECT DISTINCT doc FROM pages JOIN docs ON docs.id = pages.doc WHERE pages.status = 'ocr' AND pages.note = 'read closely' AND docs.status = 'done' ORDER BY doc")])
            self.set("realign", left)
        left = json.loads(left)
        row = None
        for doc in [d for d in left if d not in self.unaligned]:
            row = self.store.db.execute("SELECT title, path, sha256 FROM docs WHERE id = ?", (doc,)).fetchone()
            if row and (not pathlib.Path(row[1]).exists() or row[2] in self.closed() or self.store.replaced(row[1], row[2])):
                self.unaligned.add(doc)
                row = None
                continue
            break
        else:
            return
        try:
            if row:
                scans = self.store.db.execute("SELECT COUNT(DISTINCT doc) FROM pages JOIN docs ON docs.id = pages.doc WHERE pages.status = 'ocr' AND pages.note = 'read closely' AND docs.status = 'done'").fetchone()[0]
                self.working = {"file": row[0], "what": "aligning scans", "done": 0, "total": 0, "later": True, "docs_total": max(scans, len(left)), "docs_done": max(0, max(scans, len(left)) - len(left))}
                realign(self.store, doc, self._progress)
        except Stopping:  # the app is closing, or files wait: this document again later
            self.working = {}
            return
        except Exception as e:  # its places stay as they were, marked as approximate
            self.note(f"{row[0]}: the places of its lines could not be worked out again ({type(e).__name__}: {e})")
        self.working = {}
        self.set("realign", json.dumps([d for d in left if d != doc]))

    def _enrich_one(self):
        """Describe one more document when there is nothing else to do, books marked read first. A level that swaps describes only in its
        pictures turn: without the part that reads pictures, a document would be marked described without its pictures."""
        if self.setting("answers", "1") == "0":
            return self._scans_for_search()
        if self.waiting or self.chat is None or self.mode == "answers":
            return
        if not self.resumed:
            self._resume_scans()
        row = self._next_doc()
        if not row:
            return
        (doc, title), chat = row, self.chat
        try:
            if not self._ocr_doc(doc, title):
                self.working = {}
                return
            self.working = {"file": title, "what": "describing", "done": 0, "total": 0, "later": True}  # it can be searched already
            enrich(self.store, self.embedder, _Polite(self), doc, self._progress, self.pack)
        except Exception as e:
            if not self.stopping.is_set() and self.chat is chat and not self._chat_stopped(chat) and shutil.disk_usage(self.home).free > ROOM:
                self.note(f"{title}: could not be described ({type(e).__name__}: {e})")
                if isinstance(e, Changed):
                    self._put_off(doc)
                    self.working = {}
                    return
                with self.store.writing() as db:
                    db.execute("UPDATE docs SET enriched = -1 WHERE id = ?", (doc,))
        self.working = {}

    def _scans_for_search(self):
        """Without a language model the scans are read all the same, or a search would not find them. The rest of the description waits for a language model."""
        if back := {doc for doc, was in self.put_off.items() if self._file_as_it_is(was[0]) != was}:
            self.put_off, self.all_read = {doc: was for doc, was in self.put_off.items() if doc not in back}, None
        if self.waiting or time.time() < self.scans_off[1] or self.store.db.total_changes == self.all_read or not self._have_model(self.model("ocr")):
            return
        if not self.resumed:
            self._resume_scans()
        row = self._next_doc(scans=True)
        if not row:
            self.all_read = self.store.db.total_changes
            return
        doc, title = row
        try:
            if self._ocr_doc(doc, title):
                rescan(self.store, self.embedder, types.SimpleNamespace(sees=False), doc, self._progress, self.pack)
        except Exception as e:
            if not self.stopping.is_set() and shutil.disk_usage(self.home).free > ROOM:
                if self._put_off(doc):
                    self.note(f"{title}: its scanned pages could not be read ({type(e).__name__}: {e})")
        self.working = {}

    # --- library

    def note(self, text, good=""):
        """good: what the window says in a message of its own: that a problem is over ("answers", "disk") or that a file was there already ("same")."""
        self.log.append({"at": time.time(), "text": text, "good": good})

    def _same(self, path):
        """A file that is in the library already: which document it is. A dropped copy of it is not kept (ux-3: student)."""
        path = pathlib.Path(path)
        try:
            with open(path, "rb") as f:
                sha = hashlib.file_digest(f, "sha256").hexdigest()
            row = self.store.db.execute("SELECT title, path FROM docs WHERE sha256 = ? AND path != ?", (sha, str(path))).fetchone()
        except OSError:
            row = None
        if path.parent == self.home / "files" and row:
            with contextlib.suppress(OSError):
                path.unlink()
        return f"already in the library as “{document.shown_title(*row)}”" if row else told(None)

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
                self._failed(p, GONE)
        return [p for p in paths if pathlib.Path(p).exists()]

    def _queue(self, paths, unread=False):
        with self.store.writing() as db:
            db.executemany("INSERT INTO queue VALUES (?, ?) ON CONFLICT(path) DO UPDATE SET unread = max(unread, excluded.unread)", [(str(p), int(unread)) for p in paths])
            db.executemany("UPDATE files SET removed = 0 WHERE path = ?", [(str(p),) for p in paths])
        for p in paths:
            self.jobs.put(p)

    def _unqueue(self, path):
        with self.store.writing() as db:
            db.execute("DELETE FROM queue WHERE path = ?", (str(path),))
        if self.again.pop(str(path), None) is not None:
            self.set("again", json.dumps(self.again))

    def cancel(self, path):
        """Take a file out of the queue, or stop adding it. In a watched folder it stays out until the user adds it again."""
        with self.jobs.mutex:
            while path in self.jobs.queue:
                self.jobs.queue.remove(path)
            if self.adding and path == self.adding:
                self.adding = None  # noticed at the next page
                return
        again = path in self.again
        self._unqueue(path)
        if not again:
            self._seen(path, removed=1)

    def add(self, paths):
        """Queue PDF files and every PDF in folders. Returns how many were queued."""
        n = 0
        for p in map(pathlib.Path, paths):
            files = pdfs(p) if p.is_dir() else [str(p)] if p.is_file() else []
            with self.store.writing() as db:
                db.executemany("DELETE FROM files WHERE path = ?", [(f,) for f in files])  # the user wants them back
            if p.is_file() and files and self._known(p):
                continue
            self._queue(files)
            n += len(files)
        return n

    def _known(self, path):
        """Says at once that a file is in the library already. In the queue it would wait until a picture has been described (ux-9: student, 12 s)."""
        try:
            changed = self._changed(path)
            if path.stat().st_size > 300e6:  # reading it whole takes a while: the queue does it
                return False
            with open(path, "rb") as f:
                sha = hashlib.file_digest(f, "sha256").hexdigest()
        except OSError:
            return False
        row = self.store.db.execute("SELECT path FROM docs WHERE sha256 = ? AND status = 'done'", (sha,)).fetchone()
        if not row or not self.store.holds(row[0], sha):  # the file was moved: adding it again tells the library where it is
            return False
        self._seen(path, changed=changed)
        self.note(f"{path.name}: {self._same(path)}", good="same")
        return True

    def watch(self, folder):
        folders = set(json.loads(self.setting("folders", "[]"))) | {str(folder)}
        self.set("folders", json.dumps(sorted(folders)))
        return self.add([folder])

    def _changed(self, path):
        with contextlib.suppress(OSError):
            return os.path.getmtime(path)

    def _seen(self, path, removed=0, changed=None):
        """changed: the file's date from before it was read, so that a save during the reading counts as a change. A file that was removed stays so until
        it is queued again."""
        with contextlib.suppress(OSError), self.store.writing() as db:
            db.execute("INSERT INTO files VALUES (?, ?, ?) ON CONFLICT(path) DO UPDATE SET changed = excluded.changed, removed = max(removed, excluded.removed)", (str(path), changed or os.path.getmtime(path), removed))

    def _watch(self, every=60):
        """Look for new and changed files in the watched folders, at most once a minute."""
        if time.time() - getattr(self, "_looked", 0) < every:
            return
        self._looked = time.time()
        known = {p for (p,) in self.store.db.execute("SELECT path FROM docs WHERE sha256 NOT LIKE 'unread %'")}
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

    def set_read_waiting(self, path, read):
        """Use or leave out a file that waits to be added, or is being added: it is set so when it is done (ux-3: student)."""
        with self.store.writing() as db:
            db.execute("UPDATE queue SET unread = ? WHERE path = ?", (int(not read), str(path)))
            earlier = db.execute("UPDATE docs SET read = ? WHERE path = ? AND status = 'done'", (int(bool(read)), str(path))).rowcount
            db.execute("UPDATE docs SET read = ? WHERE path = ? AND status = 'working'", (int(bool(read) and not earlier), str(path)))

    def set_read(self, ids, read):
        """Use documents in answers or leave them out. For one that is being read again it holds afterwards too."""
        with self.store.writing() as db:
            ids = [self.store.now(int(i)) for i in ids]
            db.executemany("UPDATE docs SET read = ? WHERE id = ?", [(int(bool(read)), i) for i in ids])
            db.executemany("UPDATE queue SET unread = ? WHERE path = (SELECT path FROM docs WHERE id = ?)", [(int(not read), i) for i in ids])

    def library(self):
        rows = self.store.db.execute(
            "SELECT d.id, d.title, d.author, d.dated, d.pages, d.read, d.status, d.note, d.card, d.path, d.enriched, d.sha256,"
            " d.enriched = 0 AND EXISTS (SELECT 1 FROM passages WHERE doc = d.id AND kind = 'picture'),"
            " (SELECT group_concat(status || ':' || n) FROM (SELECT status, count(*) n FROM pages WHERE doc = d.id GROUP BY status)) FROM docs d ORDER BY d.title COLLATE NOCASE").fetchall()
        out, old, closed = [], outdated(self.store), self.closed()
        marks = {r[9]: r[5] for r in rows if r[6] == "done"}
        for i, title, author, dated, pages, read, status, note, card, path, enriched, sha, unseen, counts in rows:
            card = json.loads(card) if card else {}
            year = re.search(r"(?<!\d)(1[5-9]\d\d|20\d\d)(?!\d)", pathlib.Path(path).stem)  # undated: the year in the file's name, if it has one
            out.append({"id": i, "sum": sha[:16], "title": document.shown_title(title, path), "author": author, "date": dated or (year[1] if year else None), "pages": pages, "read": bool(marks.get(path, read)), "status": status, "note": note,
                        "newer": old.get(i), "kind": card.get("kind", ""), "about": card.get("about", ""), "topics": card.get("topics") or [], "file": pathlib.Path(path).name, "folder": str(pathlib.Path(path).parent),
                        "described": enriched != 0 or sha in closed, "pictures_wait": bool(unseen) and sha not in closed, "closed": status == "done" and sha in closed, "again": self.again.get(path) if status == "working" else None, "page_status": dict((k, int(n)) for k, n in (x.split(":") for x in (counts or "").split(",") if x))})
        return out

    def state(self):
        if self.moving and self.moving["what"] not in ("done", "failed"):
            return {"moving": self.moving}  # the library is closed meanwhile
        docs = self.library()
        again = {(str(p.parent), p.name) for p in map(pathlib.Path, list(self.again))}
        done = {(d["folder"], d["file"]) for d in docs if d["status"] == "done"}
        docs = [d for d in docs if d["status"] != "working" or (d["folder"], d["file"]) not in again & done]
        have = {(d["folder"], d["file"]) for d in docs if d["status"] == "working"} | {(d["folder"], d["file"]) for d in docs} - again
        with self.jobs.mutex:
            jobs = [pathlib.Path(p) for p in ([self.working["path"]] if self.working.get("path") else []) + list(self.jobs.queue)]  # a file that is just being opened has no row yet
        unread = {p for (p,) in self.store.db.execute("SELECT path FROM queue WHERE unread = 1")}
        return {"docs": docs, "drive": self.home.drive, "storage": sys.platform in ("win32", "darwin"), "waiting": [{"file": p.name, "path": str(p), "read": str(p) not in unread, "again": self.again.get(str(p))} for p in jobs if (str(p.parent), p.name) not in have][:500], "disk": self.disk and {"free": self.disk, "need": ROOM}, "short": self.short if self.short and self.short["tries"] > 1 else None,
                "tries": self.tries[-9:], "queue": self.jobs.qsize(), "working": self.working, "problem": self.problem, "trouble": self.trouble if self.problem else {}, "missing": self.missing() if self.problem else [],
                "ready": {"search": self.embedder is not None, "answers": self.chat is not None or self.returning()}, "mode": self.mode, "loading": self.loading.locked(), "search_only": self.setting("answers", "1") == "0", "log": list(self.log)[-8:], "platform": sys.platform,
                "folders": json.loads(self.setting("folders", "[]")), "models": str(self.models.resolve()), "home": str(self.home.resolve()), "moving": self.moving, "where": self.where(), "lost": LOST[-1] if LOST and self.home.resolve() == base_dir().resolve() else "",
                "download": self.fetching and self.fetching.state(), "ctx": self.setting("ctx", "16384"), "pack": self.pack.name, "card": getattr(self, "card", None), "speed": sorted(took)[int(0.9 * len(took))] if len(took := json.loads(self.setting("took", "[]"))) > 2 else None,
                "chat_model": self.model("chat"), "next_model": self.setting("next model"), "lighter": self.chat is not None and getattr(self, "level", None) is not None
                and self.level["name"] != (profiles.of("chat", self.model("chat")).get("levels") or [self.level])[0]["name"],
                "smaller_file": self.chat is not None and bool((getattr(self, "level", None) or {}).get("model")),
                "level": (getattr(self, "level", None) or {}).get("name") if self.chat is not None else None,
                "best_chat_model": profiles.best_fit("chat", self._fit_room_mib()),
                "chat_models": {m: {"name": p["name"], "label": p.get("label", ""), "plain": p["plain"], "fetch": self._to_fetch(m, p), "all": self._download_size(m) if self.problem == "models" else 0, "card_gb": p.get("card_gb"), "mac_gb": p.get("mac_gb"),
                                    "recommended": bool(p.get("recommended", p.get("default"))), "tier": p.get("tier", 0),
                                    "describer": p.get("describer"), "fits": self._fit_room_mib() is None or profiles.fits(p, self._fit_room_mib(), turns=sys.platform != "darwin")}
                                for m, p in profiles.PROFILES["chat"].items()},
                "size": self._download_size() if self.problem == "models" else 0}

    # --- questions

    def find(self, q, read_only=True, k=12, pictures=False, before=""):
        """before: the question asked before it in the same conversation. words: the search model is being exchanged, so only the words were looked up, and the same search finds more in a moment."""
        model = self.embedder if self.embedder.free(0.2) else None
        guess = meant(self.store, q)
        typed, q = q, re.sub(r"[^\W_]+", lambda m: guess.get(m[0], m[0]), q)
        queries = follows(self.store, q, before) + [typed] * bool(guess)
        hits = listed(self.store, model, queries, k=k, read_only=read_only, pictures=pictures, photo=bool(plain.OF_PICTURE.search(typed)), typed=typed)
        elsewhere = []
        if read_only and self.store.db.execute("SELECT EXISTS(SELECT 1 FROM docs WHERE read = 0 AND status = 'done')").fetchone()[0]:
            top = search(self.store, model, queries, k=3, read_only=False)
            unread = {i for (i,) in self.store.db.execute("SELECT id FROM docs WHERE read = 0 AND status = 'done'")}
            elsewhere = sorted({h["title"] for h in top if h["doc"] in unread})
        for h in hits:
            h["told"] = self.told_on(h["doc"], h["page"], q)
        return {"hits": hits, "unread": elsewhere, "words": model is None, "meant": guess, "rarity": rarity(self.store, q)}

    def told_on(self, doc, page, q):
        """The text of a page that says most about the question, for the excerpt in the list, or None: the search hands on only some of a page's
        passages (ux-11, technician: the bulletin was found by its heading, and the paragraph with the new torque was not among them)."""
        asked = {stem(w) for w in words(q) if w not in STOP}
        rows = self.store.db.execute("SELECT kind, section, text, box FROM passages WHERE doc = ? AND page = ? AND kind IN ('text', 'table') AND length(text) > 60", (doc, page)).fetchall()
        said = [(len(asked & {stem(w) for w in words(text)}), bool(re.search(r"\d", text))) for _, _, text, _ in rows]
        if not said or max(said)[0] < 2:
            return None
        kind, section, text, box = rows[said.index(max(said))]
        return {"kind": kind, "section": section, "text": text, "box": json.loads(box)}

    def ask(self, q, history=(), read_only=True, again=False):
        """Questions go before describing: with a level that swaps, in its pictures turn the model is started again for answers first."""
        self.waiting += 1
        try:
            self.asked = time.time()
            end = time.time() + SWAP_WAIT
            if self.returning():
                yield {"returning": True}
            while True:  # a switch to pictures that began just before the question is undone too; it holds the model once it has the answers turn
                if self.mode == "pictures":
                    self._switch("answers")
                self.asking.acquire()
                if self.mode is None and not self.returning() or self.mode == "answers" and (self.chat is not None or self.problem == "answers") or time.time() > end or self.stopping.is_set():
                    break
                self.asking.release()
                self.stopping.wait(0.2)
            with contextlib.ExitStack() as held:
                held.callback(self.asking.release)
                chat, began = self.chat if self.mode != "pictures" else None, time.time()
                if chat is None:
                    raise RuntimeError("the language model is not running")
                try:
                    for event in self.store.unchanged(plain.answer(self.store, self.embedder, chat, q, history, read_only, pack=self.pack, crop=self.picture, again=again)):
                        for c in event["done"].get("closest", ()) if isinstance(event, dict) and isinstance(event.get("done"), dict) else ():  # a text box offered as a picture to look at was a strip of print (ux-6: collector)
                            c["picture"] = c["box"] in self.figures(c["doc"], c["page"])
                            c["shows"] = self.described(c["doc"], c["page"]) if c["picture"] else ""  # names the picture for someone who can't see it (ux-8: collector, cook)
                        for c in event["done"].get("citations", {}).values() if isinstance(event, dict) and isinstance(event.get("done"), dict) else ():
                            c["scan"] = self.store.db.execute("SELECT 1 FROM pages WHERE doc = ? AND page = ? AND status = 'ocr'", (c["doc"], c["page"])).fetchone() is not None
                        yield event
                    self.set("took", json.dumps([*json.loads(self.setting("took", "[]")), round(time.time() - began, 1)][-20:]))  # what Settings says about the speed here
                except (OSError, http.client.HTTPException, ValueError):
                    if self._chat_stopped(chat):
                        raise RuntimeError("the language model stopped. It starts again by itself: ask again in a minute") from None
                    raise
        finally:
            self.waiting -= 1
            self.asked = time.time()

    def from_file(self, path, sha, do):
        """do(reader) with the document's own file: an error when another one has taken its place, also when that happens meanwhile."""
        if self.store.replaced(path, sha):
            raise Changed(path)
        out = self.readers.use(path, do)
        if self.store.replaced(path, sha):
            raise Changed(path)
        return out

    def picture(self, doc, page, box=None, most=1000, width=0):
        """PNG of a page or a part of it. most: pixels on its longer side; width: how wide a whole page has to be instead, within reason."""
        row = self.store.db.execute("SELECT d.path, p.width, p.height, d.sha256 FROM docs d JOIN pages p ON p.doc = d.id WHERE d.id = ? AND p.page = ?",
                                    (doc, page)).fetchone()
        if row is None:
            raise KeyError("no such page")
        if box and not (box[2] > box[0] and box[3] > box[1]):
            box = None  # text read from a drawing has no place of its own: the whole page, not an error (ux-6: a broken picture in the collector's answer)
        if width and not box:
            most = min(3000, max(300, round(width * max(1, (row[2] or 792) / (row[1] or 612)))))
        return self.from_file(row[0], row[3], lambda reader: reader.crop(page - 1, box or (0, 0, row[1] or 612, row[2] or 792), False, most)[0])

    def described(self, doc, page):
        """The app's own descriptions of the pictures on a page."""
        return "\n".join(t for (t,) in self.store.db.execute("SELECT text FROM passages WHERE doc = ? AND page = ? AND kind = 'figure' AND text != '' ORDER BY id", (doc, page)))

    def heading(self, docs):
        """The first of these documents that has a heading worth asking about, as (its id, the heading), else None. It is for an example question on the
        start screen: a narrow question about one part is answered well, one about a whole document much less so (g50k: 7.7 against 5.5 of 10)."""
        dull = re.compile(r"^(?:what|how|which|why|when|where|who|if|from|of|in|your|something)\b|\b(?:description|background|summary|overview|general|claims?|field|preface|foreword|discussion|interpretation|methods?|results|conclusions?|abstract|title|letter|fictional|contents|index|introduction|welcome|recitals|definitions|about|notes?|appendix|page|insert|january|february|march|april|may|june|july|august|september|october|november|december)\b", re.I)
        for doc in docs:
            for (section,) in self.store.db.execute("SELECT section FROM passages WHERE doc = ? AND kind = 'text' GROUP BY section HAVING count(*) > 1 ORDER BY sum(length(text)) DESC LIMIT 8", (doc,)):
                path = section.split(" > ")
                name = re.sub(r"^(?:(?:section|article|chapter|part|rule)\s+)?(?:\d+(?:\.\d+)*|[ivx]+)\b[.:)]?\s*[–—-]?\s*", "", path[-1].strip(), flags=re.I)
                if len(path) > 1 and 8 <= len(name) <= 45 and not re.search(r"\d|[?!:“”\"]", name) and not dull.search(name):
                    return doc, name.capitalize() if name.isupper() else name
        return None

    def figures(self, doc, page):
        """Where the pictures of a page stand, as far as that is known."""
        rows = self.store.db.execute("SELECT box FROM passages WHERE doc = ? AND page = ? AND kind IN ('figure', 'picture')", (doc, page))
        return [b for b in (json.loads(b) for (b,) in rows) if b and b[2] > b[0] and b[3] > b[1]]

    def place(self, doc, page, parts, keys=()):
        """Where these parts of a page stand: {"width", "height", "boxes", "strong", "about", "unsure", "heads", "figures"}, a few boxes to draw; strong: the
        lines among them that hold the claim's amounts, dates or codes (keys), to be marked more strongly and scrolled to; about: areas instead of
        lines, for a scan whose lines have estimated places (ux-6, historian: the wage row above the cited one was marked as if it were exact);
        near: the most lines that one of them may stand off; unsure: the page is such a scan; heads: the column names of marked table rows, to be kept in view; figures: where its pictures stand. A page with its own text layer is always exact."""
        db = self.store.db
        row = db.execute("SELECT d.path, p.width, p.height, l.runs, p.text, p.note, d.sha256 FROM docs d JOIN pages p ON p.doc = d.id LEFT JOIN lines l ON l.doc = p.doc AND l.page = p.page"
                         " WHERE d.id = ? AND p.page = ?", (doc, page)).fetchone()
        if row is None:
            raise KeyError("no such page")
        out, strong, about = [], [], []
        stored = json.loads(row[3]) if row[3] else []
        off = {tuple(r[:4]): m for r in stored if (m := places.margin(r))}  # the lines whose place is not exact, and by how many lines
        if row[5] != "read closely":  # each line still has the box that was measured when it was read
            off = {}
        if parts and stored:  # a scan: its lines were kept, since finding them again takes seconds
            runs = [(r[:4], r[4]) for r in stored]
        elif parts:
            try:
                runs = self.from_file(row[0], row[6], lambda reader: reader.runs(page - 1))
            except ReaderError:
                runs = []
        heads, near = [], 0
        for part in parts:
            found = places.find(part, runs)
            if found and all(off.get(tuple(b), 0) <= 1 for b in found) and (head := places.head_of(part, row[4] or "")):
                heads += [b for b in places.merged(places.find(head, runs), row=True) if b[1] < min(f[1] for f in found)]
            firm = [b for b in found if tuple(b) not in off]
            out += places.merged(firm, row=part.lstrip().startswith("|"))
            strong += places.merged(places.holding(runs, firm, keys), row=True)
            for lines in sorted({off[tuple(b)] for b in found if tuple(b) in off}):
                near = max(near, lines)
                if lines <= 3:  # an area in the wrong place says less than none
                    about += [places.around(b, runs, row[2], lines) for b in places.merged([b for b in found if off.get(tuple(b)) == lines], row=True)]
        return {"width": row[1], "height": row[2], "boxes": out, "strong": strong, "about": about, "near": near, "unsure": bool(off), "heads": heads, "figures": self.figures(doc, page)}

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

    def open_folder(self, which):
        """Show one of the app's own two folders in the computer's file manager."""
        path = {"home": self.home, "models": self.models}[which].resolve()
        if not path.is_dir():
            raise ValueError("This folder is not there yet. It is made when the models are downloaded." if which == "models" else f"The folder is no longer at {path}")
        self._show(path)

    @staticmethod
    def _show(path):
        if sys.platform == "win32":
            os.startfile(path)
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path])

    def open_file(self, doc):
        """Show the PDF in the program that the computer uses for PDFs."""
        path = self.store.db.execute("SELECT path FROM docs WHERE id = ?", (doc,)).fetchone()[0]
        if not pathlib.Path(path).exists():
            raise ValueError("The file is no longer at " + path)
        self._show(path)

    def index_again(self, ids):
        """Read these documents again, unless they were removed meanwhile. Returns the paths of those whose file is gone."""
        gone = []
        for i in ids:
            with self.store.writing() as db:
                row = db.execute("SELECT path, read, title FROM docs WHERE id = ?", (self.store.now(int(i)),)).fetchone()
                if row is None:
                    continue
                path, read, title = row
                if not pathlib.Path(path).exists():
                    gone.append(path)
                elif path not in self.again:
                    self.again[path] = document.shown_title(title, path)
                    self.set("again", json.dumps(self.again))
                    self._queue([path], unread=not read)
        return gone

    def closed(self):
        return self.store.locked().difference(*KEYS.values())

    def unlock(self, doc, password, others=False):
        closed = self.closed()
        rows = [r for r in self.store.db.execute("SELECT id, path, read, sha256, status FROM docs WHERE status IN ('failed', 'done') AND (status = 'done' OR note LIKE '%needs a password%') ORDER BY id != ?", (int(doc),))
                if r[4] == "failed" or r[3] in closed]
        if not password or not rows or rows[0][0] != int(doc):
            return 0
        opened = 0
        for i, path, read, sha, status in rows if others else rows[:1]:
            try:
                Reader(path, password=password).close()
            except Locked:
                if not opened:
                    return 0
                continue
            except ReaderError:
                continue
            KEYS.setdefault(password, set()).add(sha)
            self.all_read = None
            if status == "failed":
                self.remove([i], forget=False)
                self._queue([path], unread=not read)
            opened += 1
        return opened

    def problems(self, doc):
        """Pages that were not read normally, with the reason; every scanned one (ux-6, bookkeeper: "Every page was read" under "1 scanned page")."""
        rows = self.store.db.execute("SELECT page, status, note FROM pages WHERE doc = ? AND (status IN ('failed', 'image-only', 'ocr') OR note != '') ORDER BY page", (doc,))
        return [{"page": p, "status": s, "note": n} for p, s, n in rows]

    def remove(self, ids, forget=True):
        """Take documents out of the library. forget: also the app's own copy of a dropped file, and don't add it again from a watched folder."""
        for i in map(int, ids):
            with self.store.writing() as db:
                i = self.store.now(i)
                row = db.execute("SELECT path, sha256 FROM docs WHERE id = ?", (i,)).fetchone()
                if row and forget and (row[0] in self.again or row[0] == self.adding):
                    self.cancel(row[0])
                self.store.drop_doc(i)
            if row:
                self.readers.let_go(row[0])
            if row and forget:
                self._seen(row[0], removed=1)
                if row[1] in self.store.locked():
                    self.store.mark_locked(row[1], False)
                for password in [p for p, opens in list(KEYS.items()) if row[1] in opens]:
                    KEYS[password].discard(row[1])
                    if not KEYS[password]:
                        del KEYS[password]
                mine = [self.home / "covers" / f"{row[1]}.jpg"] + [pathlib.Path(row[0])] * (pathlib.Path(row[0]).parent == self.home / "files")
                for f in mine:
                    with contextlib.suppress(OSError):
                        f.unlink(missing_ok=True)

    # --- where the data is kept

    def where(self):
        """Where the library and models are, and whether the user may move them."""
        env_models = bool(os.environ.get("PDFRAG_MODELS"))
        why_not = "A portable copy keeps everything in its own folder." if portable() else "The folder for the models was chosen outside the app, when it was set up on this computer, so the data can't be moved from here." if env_models else ""
        there = next(p for p in (self.models, *self.models.parents) if p.exists())  # the folder itself is made with the first download
        return {"models_free": shutil.disk_usage(there).free, "home": str(self.home.resolve()), "models": str(self.models.resolve()), "can_move": not why_not, "why_not": why_not,
                "free": shutil.disk_usage(self.home).free}

    def move_target(self, dest):
        """The folder that the data goes to: the chosen one if it is empty, otherwise a new folder in it."""
        dest = pathlib.Path(dest).expanduser()
        if not dest.is_absolute():
            raise ValueError("Give the full path of a folder, for example D:\\PDF Library or /Volumes/Data/PDF Library.")
        if dest.exists() and not dest.is_dir():
            raise ValueError(f"{dest} is a file, not a folder.")
        used = lambda: dest.exists() and any(f.name != once.LOCK for f in dest.iterdir())
        if used() and dest.resolve() != base_dir().resolve():
            dest = dest / "PDF Library data"
            if used():
                raise ValueError(f"{dest} is already there and not empty. Choose an empty folder.")
        return dest

    def move(self, dest):
        """Move the library and the models to another folder, for example on another drive. The app pauses meanwhile, then goes on from
        there; the old folder is emptied once the copy has been checked. Returns at once; state()["moving"] tells how it goes."""
        why_not = self.where()["why_not"]
        if why_not:
            raise ValueError(why_not)
        if self.moving and self.moving["what"] not in ("done", "failed"):
            raise ValueError("The library is being moved already.")
        if self.fetching and self.fetching.thread.is_alive():
            raise ValueError("Wait until the model download is done, or pause it, and move the library then.")
        old, new = self.home.resolve(), self.move_target(dest)
        new_r = new.resolve()
        if new_r == old:
            raise ValueError("The library is in that folder already.")
        if old in new_r.parents or new_r in old.parents and new_r != base_dir().resolve():
            raise ValueError("Choose a folder that is not inside the library's folder, nor around it.")
        need = folder_size(old, skip=STAYS)
        probe = next((p for p in [new, *new.parents] if p.exists()), None)
        if probe is None:
            raise ValueError(f"{new.anchor or new} does not exist. Is the drive connected?")
        if shutil.disk_usage(probe).free < need + 500e6:
            raise ValueError(f"There is not enough room there: the library and models need {need / 1e9:.1f} GB, and {shutil.disk_usage(probe).free / 1e9:.1f} GB is free.")
        try:
            new.mkdir(parents=True, exist_ok=True)
            test = new / ".pdfrag-write-test"
            test.write_bytes(b"x")
            test.unlink()
        except OSError as e:
            raise ValueError(f"The app can't write to {new}: {e.strerror or e}.") from None
        if not once.take(new):
            raise ValueError(f"Another copy of PDF Library is using {new}. Close it first, or choose another folder.")
        self.moving = {"what": "stopping", "done": 0, "total": need, "to": str(new), "from": str(old), "error": ""}
        threading.Thread(target=self._move, args=(old, new), daemon=True).start()

    def _stop_all(self):
        self.stopping.set()
        if self.fetching:
            self.fetching.stopping.set()
            self.fetching.thread.join(30)
        if self.worker:
            self.worker.join(60)
        with self.loading:  # a language model that is being started has given up by now
            pass
        self.waiting += 1
        with self.asking:  # a question being answered finishes first
            for x in (self.chat, self.embedder, self.readers):
                if x is not None:
                    with contextlib.suppress(Exception):
                        x.close()
            self.chat = self.embedder = None
        self.waiting -= 1
        self.store.close()

    def _move(self, old, new):
        m, made = self.moving, []
        log = list(self.log)
        try:
            self._stop_all()
            m["what"] = "copying"
            for root, dirs, files in os.walk(old):
                rel = pathlib.Path(root).relative_to(old)
                (new / rel).mkdir(parents=True, exist_ok=True)
                for f in files:
                    if rel == pathlib.Path(".") and f in STAYS:
                        continue
                    src, dst = pathlib.Path(root) / f, new / rel / f
                    shutil.copy2(src, dst)
                    made.append(dst)
                    m["done"] += src.stat().st_size
            m["what"] = "checking"
            for dst in made:
                src = old / dst.relative_to(new)
                if src.stat().st_size != dst.stat().st_size:
                    raise OSError(f"{dst.name} was not copied in full")
            db = sqlite3.connect(new / "library.db")
            try:
                if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise OSError("the copy of the library does not check out")
                o, n = str(old / "files") + os.sep, str(new / "files") + os.sep  # dropped files live in the data folder: their paths change too
                with db:
                    for table in ("docs", "files", "queue", "sums"):
                        db.execute(f"UPDATE {table} SET path = ? || substr(path, ?) WHERE substr(path, 1, ?) = ?", (n, len(o) + 1, len(o), o))
                    db.execute("UPDATE settings SET value = ? WHERE name = 'again'", (json.dumps({n + p.removeprefix(o) if p.startswith(o) else p: t for p, t in self.again.items()}),))
            finally:
                db.close()
            base = base_dir().resolve()
            if new.resolve() == base:
                (base / POINTER).unlink(missing_ok=True)
            else:
                base.mkdir(parents=True, exist_ok=True)
                tmp = base / (POINTER + ".new")
                tmp.write_text(json.dumps({"home": str(new.resolve())}), encoding="utf-8")
                os.replace(tmp, base / POINTER)
        except Exception as e:
            m.update(error=f"{e}. Nothing was changed: the library stays in {old}.")
            for f in reversed(made):
                with contextlib.suppress(OSError):
                    f.unlink()
            with contextlib.suppress(OSError):
                for root, dirs, _ in sorted(os.walk(new), key=lambda x: -len(x[0])):
                    pathlib.Path(root).rmdir() if pathlib.Path(root) != new else None
            if new.resolve() != base_dir().resolve():
                once.give_up(new)
            self._reopen(old, log, "failed")
            return
        m["what"] = "cleaning"
        left = []
        for item in old.iterdir():  # the old copy goes; the pointer stays where the app looks first
            if item.name in STAYS:
                continue
            try:
                shutil.rmtree(item) if item.is_dir() and not item.is_symlink() else item.unlink()
            except OSError:
                left.append(str(item))
        if old != base_dir().resolve():
            once.give_up(old)
        m["left"] = left
        self._reopen(new, log, "done")

    def _reopen(self, home, log, end):
        """Start again from that folder: the same object, so that the window's server keeps it. The move ends ("done" or "failed") only
        when the library is open again, so that nobody asks a closed one."""
        moving = self.moving
        self.__init__(home)
        self.moving = moving
        self.log.extend(log)
        if end == "done":
            self.note(f"The library and the models are now in {home}." + (f" Some old files could not be deleted: {', '.join(moving['left'][:3])}." if moving.get("left") else ""), good="moved")
        self.start()
        moving["what"] = end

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
