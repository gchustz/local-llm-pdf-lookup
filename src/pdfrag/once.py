"""One copy of the app for one data folder. The first holds a lock as long as it runs; the next hands its files to it and ends. When the library was moved,
both folders are held: the usual one, where every start looks first, and the one with the library."""
import contextlib
import errno
import hashlib
import http.client
import io
import json
import os
import pathlib
import sys
import time
import urllib.request

LOCK, ADDRESS = "running.lock", "running.json"
WAIT = 60
HELD = {}
SAID = {}


def lock(base):
    """The open file that holds the lock, or None while another copy has it. A drive that knows no locks can't tell: then the app runs without."""
    try:
        base.mkdir(parents=True, exist_ok=True)
        f = open(base / LOCK, "a+b")
    except OSError:
        return io.BytesIO()
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.lockf(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        if e.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            f.close()
            return None
    return f


def own():
    """On Windows, a folder that only this user can read, wherever the library is and whatever TEMP says; made when it is needed and gone when it is
    empty. None on other systems: there a file says itself who may read it."""
    if sys.platform != "win32":
        return None
    folder = pathlib.Path(os.environ["LOCALAPPDATA"]) / "pdfrag-open"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def drop(path):
    with contextlib.suppress(OSError):
        path.unlink()
    if sys.platform == "win32":
        with contextlib.suppress(OSError):
            own().rmdir()


def told(base):
    """The file that tells the next copy about the one that holds this folder."""
    if folder := own():
        return folder / (hashlib.sha256(str(base.resolve()).lower().encode()).hexdigest()[:16] + ".json")
    return base / ADDRESS


def announce(base, server):
    """Where the next copy finds this one."""
    say(base, address=server.url.split("?")[0], token=server.token)


def say(*folders, **what):
    """What the next copy is told, in every folder that this one holds: an address and its token, or what this copy is doing."""
    SAID.update(what)
    for folder in {f.resolve() for f in folders} | set(HELD):
        _write(folder)


def _write(base):
    """Only the user who runs the app may read that."""
    with contextlib.suppress(OSError):
        there = told(base)
        part = there.with_name(there.name + ".new")
        part.unlink(missing_ok=True)
        with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            json.dump(SAID, f)
        os.replace(part, there)


def leave(*folders):
    for folder in folders:
        with contextlib.suppress(OSError):
            drop(told(folder))


def take(folder):
    """Hold one more folder, before the library goes there. False while another copy has it."""
    folder = folder.resolve()
    if folder not in HELD:
        held = lock(folder)
        if not held:
            return False
        HELD[folder] = held
        if SAID:
            _write(folder)
    return True


def give_up(folder):
    """The library is not in that folder any more. The lock file stays: another copy may hold it by now, and a third would lock a new one beside it."""
    held = HELD.pop(folder.resolve(), None)
    if held:
        leave(folder)
        held.close()


def hand_over(base, request):
    """What the running copy answers, or None if it can't be reached."""
    try:
        there = json.loads(told(base).read_text())
        if there.get("doing"):
            return there
        r = urllib.request.Request(there["address"] + "api/show", json.dumps(request).encode(), {"Content-Type": "application/json", "X-Pdfrag": there["token"]})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(r, timeout=WAIT) as answer:
            return {**there, **json.load(answer)}
    except (OSError, ValueError, KeyError, http.client.HTTPException):
        return None


def claim(base, request):
    """(the lock, None) for the only copy, otherwise (None, what the running one answers). One that is being closed or has just been started is
    waited for."""
    end = time.monotonic() + WAIT
    while True:
        held = lock(base)
        if held:
            leave(base)
            HELD[base.resolve()] = held
            return held, None
        answer = hand_over(base, request)
        if answer or time.monotonic() > end:
            return None, answer
        time.sleep(0.2)
