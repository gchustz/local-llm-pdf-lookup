"""Start llama-server for one model, on this machine only, and talk to it."""
import base64
import contextlib
import json
import os
import pathlib
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import numpy as np
import psutil

from . import guard, profiles

HOST = "127.0.0.1"
MANIFEST = json.loads((pathlib.Path(__file__).with_name("models.json")).read_text(encoding="utf-8"))


QUIET = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}  # or every helper opens a black window of its own

USERS = r"""$use = @{}
Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_GPUProcessMemory | ForEach-Object { if ($_.Name -match 'pid_(\d+)') { $use[[int]$Matches[1]] += [int64]$_.DedicatedUsage } }
$use.GetEnumerator() | Sort-Object Value -Descending | Select-Object -First 12 | ForEach-Object { $p = Get-Process -Id $_.Key -ErrorAction SilentlyContinue; "$($_.Value)`t$($p.ProcessName)`t$($p.Description)" }"""


def memory_users(most=3, least=250e6):
    """The other programs that hold the most graphics memory: [(name, bytes)]. Only Windows tells; it takes some seconds."""
    if os.name != "nt":
        return []
    try:
        said = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", "[Console]::OutputEncoding = [Text.Encoding]::UTF8\n" + USERS],
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=40, **QUIET).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return []
    return listed(said, most, least)


def listed(said, most, least):
    sums = {}
    for line in said.splitlines():
        size, name, about = (line.split("\t") + ["", ""])[:3]
        if size.isdigit() and name and name.lower() not in ("llama-server", "dwm", "explorer", "csrss", "system"):  # the app's own, and what nobody can close
            sums[about.strip() or name] = sums.get(about.strip() or name, 0) + int(size)
    return sorted(((n, b) for n, b in sums.items() if b >= least), key=lambda x: -x[1])[:most]


def mac_available():
    """Bytes of memory a Mac can give a program without swapping, as macOS itself judges it: kern.memorystatus_level is the share of memory that
    is available (free, file cache, purgeable and speculative pages, what can be compressed), the figure memory_pressure prints as "free
    percentage". Free plus inactive pages alone is much stricter: model files are mapped, and their cache counts as used there. None elsewhere."""
    if sys.platform != "darwin":
        return None
    try:
        import ctypes
        libc = ctypes.CDLL(None)

        def number(name, kind):
            value, size = kind(0), ctypes.c_size_t(ctypes.sizeof(kind))
            if libc.sysctlbyname(name.encode(), ctypes.byref(value), ctypes.byref(size), None, ctypes.c_size_t(0)):
                raise OSError(name)
            return value.value
        return number("hw.memsize", ctypes.c_uint64) * number("kern.memorystatus_level", ctypes.c_int) // 100
    except (OSError, AttributeError):
        return None


def free_memory(server):
    """Free bytes on the graphics card with the most of them, None if there is no card or it can't be asked."""
    try:
        said = subprocess.run([str(server), "--list-devices"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20, **QUIET).stdout
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return None
    return max((int(mib) * 2**20 for mib in re.findall(r"(\d+) MiB free", said)), default=None)


def card_memory(server):
    """MiB of memory on the largest graphics card, free or not; None if there is no card or it can't be asked."""
    try:
        said = subprocess.run([str(server), "--list-devices"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20, **QUIET).stdout
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return None
    return max((int(mib) for mib in re.findall(r"\((\d+) MiB, \d+ MiB free\)", said)), default=None)


class Engine:
    def __init__(self, server, model, *args, mmproj=None, log=None, start_timeout=180):
        with socket.socket() as s:
            s.bind((HOST, 0))
            self.port = s.getsockname()[1]
        self.key = secrets.token_hex(16)
        # The key goes through the environment, so other users can't read it from the process list.
        env = {**os.environ, "LLAMA_API_KEY": self.key}
        cmd = [str(server), "--host", HOST, "--port", str(self.port), "--offline", "--no-ui", "-m", str(model)]
        cmd += (["--mmproj", str(mmproj)] if mmproj else []) + [str(a) for a in args]
        if log and pathlib.Path(log).exists():  # the one before is kept: what went wrong, or took long, before a restart
            with contextlib.suppress(OSError):
                os.replace(log, pathlib.Path(log).with_suffix(".old.log"))
        out = open(log, "w") if log else subprocess.DEVNULL
        self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=out, env=env, **QUIET)
        try:
            guard.protect(self.proc.pid)
            self._wait(model, start_timeout)
        except BaseException:  # nobody else knows the server yet, so nobody else would end it
            self.close()
            raise

    def _wait(self, model, start_timeout):
        deadline = last = time.time()
        deadline += start_timeout
        while True:
            now = time.time()
            if now - last > 5:  # we were paused (a CI job on the Mac, a sleeping laptop): that time doesn't count
                deadline += now - last
            last = now
            if self.proc.poll() is not None:
                raise RuntimeError(f"llama-server stopped with code {self.proc.returncode} while loading {pathlib.Path(model).name}")
            try:
                urllib.request.urlopen(f"http://{HOST}:{self.port}/health", timeout=2)
                return
            except (urllib.error.URLError, OSError):
                if now > deadline:
                    raise RuntimeError("llama-server did not start in time") from None
                time.sleep(0.1)

    def call(self, path, body=None, timeout=120):
        req = urllib.request.Request(f"http://{HOST}:{self.port}{path}", None if body is None else json.dumps(body).encode(),
                                     {"Content-Type": "application/json", "Authorization": f"Bearer {self.key}"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)

    def close(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    __enter__ = lambda self: self

    def __exit__(self, *_):
        self.close()


class Embedder(Engine):
    """The search model: text and pictures in one space. folder: the model's folder, named by its id in models.json, which also finds its profile.
    small: without the part that reads pictures, for questions and short texts; it gives the same vectors."""

    profile = profiles.of("search", "")

    def __init__(self, server, folder, *args, small=False, **kw):
        folder = pathlib.Path(folder)
        self.profile = profiles.of("search", folder.name)
        model, pictures = profiles.files(MANIFEST, folder.name if folder.name in MANIFEST else profiles.default("search"))
        size = ("-c", 1024, "-b", 1024, "-ub", 1024, "-np", 1) if small else ("-c", 4096, "-b", 1024, "-ub", 1024, "-np", 4)
        super().__init__(server, folder / model, "--embeddings", *size, *args,
                         mmproj=None if small or not pictures else folder / pictures, **kw)
        self.marker = None if small else self.call("/props").get("media_marker", "<__media__>")

    @staticmethod
    def _unit(vectors):
        v = np.asarray(vectors, np.float32)
        return v / np.linalg.norm(v, axis=1, keepdims=True)

    def _vectors(self, start, texts, most=6000):
        """The model takes 1,024 tokens here. How many characters that is depends on the text, so one that is too long is tried again shorter."""
        try:
            data = self.call("/v1/embeddings", {"input": [s + t[:most] for s, t in zip(start, texts)]})["data"]
        except urllib.error.HTTPError:
            if most < 400:
                raise
            return self._vectors(start, texts, int(0.7 * min(most, max(map(len, texts)))))
        return self._unit([d["embedding"] for d in sorted(data, key=lambda d: d["index"])])

    def texts(self, items):
        """items: (title, text)"""
        return self._vectors([self.profile["document"].format(title=(t or "none")[:300]) for t, _ in items], [b for _, b in items])

    def query(self, q):
        return self._vectors([self.profile["query"]], [q])[0]

    def image(self, data):
        body = {"content": [{"prompt_string": self.marker, "multimodal_data": [base64.b64encode(data).decode()]}]}
        e = self.call("/embeddings", body)[0]["embedding"]
        return self._unit([e[0] if isinstance(e[0], list) else e])[0]


class OcrInterrupted(Exception):
    """Background OCR gave way to a question or shutdown."""


class Ocr(Engine):
    """Dedicated GPU vision-OCR model (e.g. GLM-OCR) run through llama-server on the GPU."""

    profile = profiles.of("ocr", "")

    def __init__(self, server, folder, *args, **kw):
        folder = pathlib.Path(folder)
        self.profile = profiles.of("ocr", folder.name)
        model, mmproj = profiles.files(MANIFEST, folder.name if folder.name in MANIFEST else profiles.default("ocr"))
        base = tuple(self.profile.get("args") or ("-c", 8192, "-np", 1, "-ngl", 99, "-b", 2048, "-ub", 2048, "--jinja"))
        super().__init__(server, folder / model, *base, *args, mmproj=folder / mmproj if mmproj else None, **kw)

    def read(self, image_bytes, prompt="Text Recognition:", max_tokens=2400, mime="image/jpeg", stop=None, check=None):
        """Transcribe one page image on the GPU. Raises OcrInterrupted as soon as stop() is true."""
        body = {
            "messages": [{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64," + base64.b64encode(image_bytes).decode()}},
                {"type": "text", "text": prompt},
            ]}],
            "max_tokens": max_tokens,
            "temperature": 0.0,
        }
        if stop is None and check is None:
            return self.call("/v1/chat/completions", body, timeout=300)["choices"][0]["message"]["content"] or ""
        req = urllib.request.Request(
            f"http://{HOST}:{self.port}/v1/chat/completions",
            json.dumps({**body, "stream": True}).encode(),
            {"Content-Type": "application/json", "Authorization": f"Bearer {self.key}"},
        )
        parts, text = [], None
        with urllib.request.urlopen(req, timeout=300) as r:
            for raw in r:
                if not (raw.startswith(b"data: ") and raw.strip() != b"data: [DONE]"):
                    continue
                if stop and stop():
                    raise OcrInterrupted
                delta = ((json.loads(raw[6:]).get("choices") or [{}])[0]).get("delta") or {}
                parts.append(delta.get("content") or "")
                if check and len(parts) % 40 == 0 and (text := check("".join(parts), len(parts))) is not None:
                    break
        if text is None:
            text = "".join(parts)
            text = (check(text, len(parts)) if check else None) or text
        return text


class Finder:
    """The search model in the size that is needed: whole while documents are added, small at all other times.

    The whole one needs about 900 MiB more. Beside the chat model that is too much to hold all the time on a card with 10 GB, where the screen and
    other programs want room as well. Where there is room for both for a moment, the next one starts before the other ends and no question has to wait.
    Where there isn't, there is none for a second or two: see free()."""

    BOTH = 3 * 2**30  # bytes that must be free to start the next one beside the other: what it needs, and room to spare

    def __init__(self, server, folder, *args, log=None):
        self.start = lambda small: Embedder(server, folder, *args, small=small, log=log)
        self.server = server
        self.lock = threading.Lock()
        self.whole, self.model = False, self.start(True)

    def be(self, whole):
        """Only the thread that adds documents calls this, and it alone uses texts() and image(), so only questions have to wait."""
        if whole == self.whole:
            return
        card = free_memory(self.server)
        if (psutil.virtual_memory().available if card is None else card) > self.BOTH:
            new = self.start(not whole)
            with self.lock:
                old, self.model, self.whole = self.model, new, whole
            old.close()
            return
        with self.lock:
            self.model.close()
            self.model, self.whole = self.start(not whole), whole

    def free(self, wait):
        """Can a question be answered within that many seconds?"""
        if got := self.lock.acquire(timeout=wait):
            self.lock.release()
        return got

    def alive(self):
        return self.model.proc.poll() is None

    def query(self, q):
        with self.lock:
            return self.model.query(q)

    def texts(self, items):
        return self.model.texts(items)

    def image(self, data):
        return self.model.image(data)

    def close(self):
        self.model.close()
