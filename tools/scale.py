"""Index a large library and report how fast and how big it gets. Can be stopped and started again.

  python tools/scale.py --home DIR --server PATH --db FILE [--workers N] [--minutes M] FOLDER ...
"""
import argparse
import collections
import concurrent.futures as cf
import json
import pathlib
import sys
import threading
import time

import psutil

ROOT = pathlib.Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "src"))
from pdfrag.engine import Embedder  # noqa: E402
from pdfrag.ingest import ingest  # noqa: E402
from pdfrag.store import Store  # noqa: E402


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--home", required=True, type=pathlib.Path)
    a.add_argument("--server", required=True)
    a.add_argument("--db", required=True)
    a.add_argument("--workers", type=int, default=1, help="documents read at the same time")
    a.add_argument("--minutes", type=float, default=1e9, help="start no new document after this time")
    a.add_argument("--max-memory", type=float, default=12, help="GB for all processes of this run; stops above it")
    a.add_argument("folders", nargs="+")
    a = a.parse_args()
    store, start, lock = Store(a.db), time.time(), threading.Lock()
    files = [f for d in a.folders for f in sorted((a.home / d).rglob("*.pdf"))]
    total, spent, most = collections.Counter(), collections.Counter(), [0.0]
    me, stop = psutil.Process(), threading.Event()

    def watch():
        while not stop.wait(5):
            used = 0
            for p in [me, *me.children(recursive=True)]:
                try:
                    used += p.memory_info().rss
                except psutil.Error:
                    pass
            most[0] = max(most[0], used / 1e9)
            if used / 1e9 > a.max_memory:
                print(f"stopping: {used / 1e9:.1f} GB in use", flush=True)
                stop.set()
    threading.Thread(target=watch, daemon=True).start()
    log = open(pathlib.Path(a.db).with_suffix(".jsonl"), "a", encoding="utf-8")
    with Embedder(a.server, a.home / "models/embeddinggemma-2", "-ngl", 99) as emb:
        def one(pdf):
            if stop.is_set() or time.time() - start > a.minutes * 60:
                return
            mine, t0 = collections.Counter(), time.time()
            t = [t0]

            def progress(done, n, what):
                now = time.time()
                mine[what] += now - t[0]
                t[0] = now
            try:
                r = ingest(store, emb, pdf, progress)
            except Exception as e:  # noted, and the others go on
                r = {"error": f"{type(e).__name__}: {e}"}
            with lock:
                if r and "error" not in r:
                    total.update(r)
                    spent.update(mine)
                row = {"file": str(pdf.relative_to(a.home)), "result": r, "seconds": round(time.time() - t0, 1), "spent": {k: round(v, 1) for k, v in mine.items()}}
                log.write(json.dumps(row, ensure_ascii=False) + "\n")
                log.flush()
                n = sum(total.values())
                print(f"{n:6} pages  {n / (time.time() - start) * 60:6.0f} a minute  {most[0]:.1f} GB  {row['file'][:60]} {r} {row['seconds']} s", flush=True)
        with cf.ThreadPoolExecutor(a.workers) as pool:
            list(pool.map(one, files))
    stop.set()
    db = store.db
    print(json.dumps({"files": len(files), "pages": dict(total), "minutes": round((time.time() - start) / 60, 1), "spent_seconds": {k: round(v) for k, v in spent.items()},
                      "peak_gb": round(most[0], 1), "library_mb": round(pathlib.Path(a.db).stat().st_size / 1e6),
                      "documents": dict(db.execute("SELECT status, count(*) FROM docs GROUP BY status").fetchall()),
                      "page_status": dict(db.execute("SELECT status, count(*) FROM pages GROUP BY status").fetchall()),
                      "close_reading_wanted": db.execute("SELECT count(*) FROM pages WHERE close = 1").fetchone()[0],
                      "passages": dict(db.execute("SELECT kind, count(*) FROM passages GROUP BY kind").fetchall())}, indent=1))


if __name__ == "__main__":
    main()
