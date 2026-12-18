"""Peak graphics memory of the whole app, and how long people wait, while it starts, answers, adds documents and describes them.

  python tools/app_memory.py --home DIR --server PATH [--roomy] [--minutes M] DOMAIN ...

This is the app itself (pdfrag.app.App) in a new library under DIR/try/memory, with the documents of DIR/corpus8/DOMAIN. Questions come from the tuning
batches. It behaves as on a full card, where the two sizes of the search model never run side by side; --roomy lets them, as on a card with much free memory.
"""
import argparse
import itertools
import json
import os
import pathlib
import shutil
import statistics
import sys
import threading
import time

import psutil

ROOT = pathlib.Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "src"))
from ask_batch import Vram  # noqa: E402


def waits(times):
    t = sorted(times)
    return f"n={len(t)} p50 {statistics.median(t):.2f} s, p95 {t[min(len(t) - 1, int(0.95 * len(t)))]:.2f} s, longest {t[-1]:.2f} s" if t else "none"


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--home", required=True, type=pathlib.Path)
    a.add_argument("--server", required=True)
    a.add_argument("--corpus", default="corpus8")
    a.add_argument("--roomy", action="store_true")
    a.add_argument("--model", default="", help="another chat model's folder under models, with the default model's profile: gemma-4-12b-iq4xs")
    a.add_argument("--level", default="", help="run the chat model at this level of its profile, whatever the card has free: light")
    a.add_argument("--minutes", type=float, default=40, help="stop describing after this time")
    a.add_argument("domains", nargs="+")
    a = a.parse_args()
    home = a.home / "try/memory"
    shutil.rmtree(home, ignore_errors=True)
    os.environ.update(PDFRAG_MODELS=str(a.home / "models"), PDFRAG_LLAMA=str(a.server))
    from pdfrag import engine
    from pdfrag.app import App
    if a.level:
        from pdfrag import profiles
        profiles.level = lambda profile, ctx, free: profiles.named(profile, a.level, ctx)
    if a.model:
        App.model = lambda self, kind, _m=App.model: a.model if kind == "chat" else _m(self, kind)
    if not a.roomy:
        engine.Finder.BOTH = float("inf")
    questions = itertools.cycle([q["query"] for d in a.domains for q in json.loads((ROOT / f"eval/queries/{d}/tune-1.json").read_text(encoding="utf-8"))["queries"] if not q["before"]])
    vram, me, t0 = Vram(), psutil.Process(), time.time()
    print(f"in use before: {vram.start_mb} MiB", flush=True)

    def phase(name, **told):
        time.sleep(1.5)
        ram = 0
        for p in [me, *me.children(recursive=True)]:
            try:
                ram += p.memory_info().rss
            except psutil.Error:
                pass
        print(f"{name:34} {time.time() - t0:6.0f} s  peak {vram.peak - vram.start_mb:6} MiB over idle, ours alone {vram.ours_peak:6} MiB, memory {ram / 1e9:.1f} GB  " + "  ".join(f"{k}: {v}" for k, v in told.items()), flush=True)
        vram.peak, vram.ours_peak = vram.read(), 0

    app = App(home)
    app.start()
    try:
        while app.chat is None:
            if time.time() - t0 > 300 or app.problem:
                sys.exit(f"the app did not start: {app.problem} {app.trouble}")
            time.sleep(0.5)
        phase("started")
        first, whole, search, searching, done = [], [], [], threading.Event(), threading.Event()

        def ask():
            t, seen = time.time(), None
            for event in app.ask(next(questions)):
                if seen is None and "text" in event:
                    seen = time.time() - t
            whole.append(time.time() - t)
            first.append(seen or whole[-1])

        def keep_searching():
            while not done.is_set():
                if searching.is_set():
                    t = time.time()
                    app.find(next(questions))
                    search.append(time.time() - t)
                time.sleep(1)
        threading.Thread(target=keep_searching, daemon=True).start()
        files = [str(a.home / a.corpus / d) for d in a.domains]

        def people(busy, every):
            """Somebody asks every so many seconds while the app has other work."""
            last = time.time() - every + 10
            while busy():
                if time.time() - last > every and app.store.db.execute("SELECT EXISTS(SELECT 1 FROM passages)").fetchone()[0]:
                    ask()
                    last = time.time()
                time.sleep(0.3)

        def report(name):
            phase(name, search=waits(search), **{"first words": waits(first), "answer": waits(whole)})
            first.clear(), whole.clear(), search.clear()
        searching.set()
        app.add(files)
        time.sleep(1)
        people(lambda: app.jobs.qsize() or app.working and not app.working.get("later"), 20)
        report("adding, with questions")
        left = lambda: app.store.db.execute("SELECT count(*) FROM docs WHERE status = 'done' AND enriched = 0").fetchone()[0]
        people(lambda: left() and time.time() - t0 < a.minutes * 60, 45)
        report(f"describing ({left()} left)")
        app.waiting += 1  # no background work now
        for _ in range(12):
            ask()
        app.waiting -= 1
        report("only questions")
        print("\n".join(e["text"] if isinstance(e, dict) else str(e) for e in app.log))
    finally:
        done.set()
        app.close()


if __name__ == "__main__":
    main()
