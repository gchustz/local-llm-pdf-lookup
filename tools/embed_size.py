"""Memory and speed of the search model for different batch sizes:  python tools/embed_size.py --home DIR --server PATH --db FILE CONTEXT/BATCH/SLOTS ..."""
import argparse
import pathlib
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from pdfrag.engine import Embedder  # noqa: E402
from pdfrag.store import Store  # noqa: E402


def used():
    return int(subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"], capture_output=True, text=True).stdout.split()[0])


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--home", type=pathlib.Path, required=True)
    a.add_argument("--server", required=True)
    a.add_argument("--db", required=True)
    a.add_argument("sizes", nargs="+")
    a = a.parse_args()
    items = [("", f"{s}\n{t}") for s, t in Store(a.home / a.db).db.execute("SELECT section, text FROM passages WHERE text != '' ORDER BY id LIMIT 640")]
    print(len(items), "passages, the longest has", max(len(t) for _, t in items), "characters")
    for size in a.sizes:
        idle = used()
        more = () if size == "small" else [x for k, v in zip(("-c", "-b", "-np"), size.split("/")) for x in ((k, v, "-ub", v) if k == "-b" else (k, v))]
        with Embedder(a.server, a.home / "models/embeddinggemma-2", "-ngl", 99, *more, small=size == "small") as e:
            time.sleep(1)
            start, most = used() - idle, 0
            t = time.time()
            if size != "small":
                for k in range(0, len(items), 16):
                    e.texts(items[k:k + 16])
                    most = max(most, used() - idle) if k % 160 == 0 else most
            print(f"{size:12} {start} MiB at start, {most} MiB at work, {len(items) / max(0.01, time.time() - t):.0f} passages a second", flush=True)
        time.sleep(2)


if __name__ == "__main__":
    main()
