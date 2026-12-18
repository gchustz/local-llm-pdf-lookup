"""Ends the model servers when the app dies, however it dies: they would keep gigabytes of memory otherwise."""
import atexit
import multiprocessing.util  # registers its own exit handler first, so that ours runs before it
import threading

import psutil

_lock, _pipe = threading.Lock(), None


def _watch(conn):
    mine = {}
    while True:
        try:
            pid, started = conn.recv()
            mine[pid] = started
        except (EOFError, OSError, KeyboardInterrupt):
            break
    for pid, started in mine.items():
        try:
            p = psutil.Process(pid)
            if p.create_time() == started:  # the number may belong to another program by now
                p.kill()
        except psutil.Error:
            pass


def protect(pid):
    global _pipe
    with _lock:
        if _pipe is None:
            ctx = multiprocessing.get_context("spawn")
            there, _pipe = ctx.Pipe(duplex=False)
            ctx.Process(target=_watch, args=(there,), daemon=False, name="pdfrag-guard").start()
            there.close()
        try:
            _pipe.send((pid, psutil.Process(pid).create_time()))
        except (OSError, psutil.Error):
            pass


def release():
    """Let the guard end; whatever still runs goes with it."""
    global _pipe
    with _lock:
        if _pipe is not None:
            _pipe.close()
            _pipe = None


atexit.register(release)  # runs before multiprocessing waits for its children
