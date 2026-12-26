"""How high the matching-pages list (App.find) puts a page that holds the answer, before and after the list's own rerank (search.listed).

  python tools/find_rank.py --home DIR --db FILE --server PATH [--set NAME=VALUE,...] ...           the tuning questions of every domain
  python tools/find_rank.py --home DIR --db FILE --server PATH --ask "BEFORE|QUESTION|TITLE|PAGE" ... [--set ...]  the first pages of each list
"""
import argparse
import json
import os
import pathlib
import re
import statistics
import sys
import time

ROOT = pathlib.Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "src"))
from pdfrag import plain, search as S  # noqa: E402
from pdfrag.engine import Embedder  # noqa: E402
from pdfrag.store import Store  # noqa: E402


class Kept:
    def __init__(self, make, file):
        self.make, self.file, self.emb, self.ctx = make, file, None, None
        self.have = json.loads(file.read_text()) if file.exists() else {}

    def query(self, q):
        if q not in self.have:
            if self.emb is None:
                self.ctx = self.make()
                self.emb = self.ctx.__enter__()
            t = time.perf_counter()
            self.have[q] = [float(x) for x in self.emb.query(q)]
            self.have.setdefault("@ms", []).append((time.perf_counter() - t) * 1000)
            self.file.write_text(json.dumps(self.have))
        import numpy as np
        return np.array(self.have[q], np.float32)

    def close(self):
        if self.ctx:
            self.ctx.__exit__(None, None, None)


def asked(store, q, before):
    guess = S.meant(store, q)
    typed, q = q, re.sub(r"[^\W_]+", lambda m: guess.get(m[0], m[0]), q)
    return typed, S.follows(store, q, before) + [typed] * bool(guess)


def variants(sets):
    keep = {n: getattr(S, n) for n in ("LIST_POOL", "LIST_RRF", "LIST_MEANING", "LIST_PICTURES")}
    out = [("search", None)]
    for s in sets:
        out.append((s, {n: type(keep[n])(v) for n, v in (x.split("=") for x in s.split(",") if x)}))
    return keep, out


def listing(store, emb, typed, queries, setting, keep):
    for n, v in {**keep, **(setting or {})}.items():
        setattr(S, n, v)
    t = time.perf_counter()
    if setting is None:
        hits = S.search(store, emb, queries, k=12)
    else:
        hits = S.listed(store, emb, queries, k=12, photo=bool(plain.OF_PICTURE.search(typed)), typed=typed)
    return hits, (time.perf_counter() - t) * 1000


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--home", required=True, type=pathlib.Path)
    a.add_argument("--db", required=True)
    a.add_argument("--server", required=True)
    a.add_argument("--corpus", default="corpus")
    a.add_argument("--cache", type=pathlib.Path, default=pathlib.Path("find-vectors.json"))
    a.add_argument("--set", action="append", default=[])
    a.add_argument("--ask", action="append", default=[])
    a = a.parse_args()
    store = Store(a.db)
    emb = Kept(lambda: Embedder(a.server, a.home / "models/embeddinggemma-2", "-ngl", 99), a.cache)
    keep, vs = variants(a.set or [""])
    stems = {i: pathlib.PureWindowsPath(p).stem for i, p in store.db.execute("SELECT id, path FROM docs")}
    try:
        if a.ask:
            for item in a.ask:
                before, q, title, page = (item.split("|") + ["", ""])[:4]
                typed, queries = asked(store, q, before)
                for q2 in queries:
                    emb.query(q2)
                print(f"== {q}  (before: {before or '-'})")
                for name, setting in vs:
                    hits, ms = listing(store, emb, typed, queries, setting, keep)
                    rank = next((i for i, h in enumerate(hits, 1) if title and h["title"].startswith(title) and str(h["page"]) == page), None)
                    print(f"  {name or 'listed'}  {ms:.0f} ms  right page {title} p{page}: rank {rank}")
                    for h in hits[:5]:
                        text = " ".join(h["passages"][0]["text"].split())[:70] if h["passages"] else ""
                        print(f"    {h['title'][:34]:34} p{h['page']:<3} {text}")
            return
        items = []
        for f in sorted((ROOT / "eval/queries").glob("*/*.json")):
            if f.name.startswith("held") or "held" in f.name:
                continue
            d = f.parent.name
            truth_file = a.home / a.corpus / d / "truth.json"
            if not truth_file.exists():
                continue
            truth = json.loads(truth_file.read_text(encoding="utf-8"))
            for q in json.loads(f.read_text(encoding="utf-8"))["queries"]:
                facts = [x for x in q.get("facts") or [] if x in truth]
                if facts:
                    want = {(truth[x]["doc"], p) for x in facts for p in truth[x]["pages"]}
                    items.append((d, q["query"], (q.get("before") or [""])[-1], want))
        prepared = []
        for d, q, before, want in items:
            typed, queries = asked(store, q, before)
            for q2 in queries:
                emb.query(q2)
            prepared.append((d, typed, queries, want))
        base = ref = None
        for name, setting in vs:
            r1 = r3 = 0
            ranks = []
            times, moved = [], []
            for d, typed, queries, want in prepared:
                hits, ms = listing(store, emb, typed, queries, setting, keep)
                times.append(ms)
                places = [(stems[h["doc"]], h["page"]) for h in hits]
                rank = next((i for i, p in enumerate(places, 1) if p in want), None)
                ranks.append(rank or 99)
                r1 += rank == 1
                r3 += bool(rank and rank <= 3)
            n = len(prepared)
            if base is not None and ref is None:
                ref = ranks
            elif ref is not None and os.environ.get("FIND_MOVES"):
                for (d, typed, _, _), r, b in zip(prepared, ranks, ref):
                    if r != b and min(r, b) <= 3:
                        print(f"  {name}: {d} {b} to {r}  {typed[:60]}")
            if base is None:
                base = ranks
                bins = [(1, 1), (2, 3), (4, 6), (7, 12), (13, 98), (99, 99)]
                print("search ranks: " + "  ".join(f"{lo}-{hi}: {sum(lo <= r <= hi for r in ranks)}" for lo, hi in bins))
            up = sum(r < b for r, b in zip(ranks, base))
            down = sum(r > b for r, b in zip(ranks, base))
            name = f"{name or 'listed'} (up {up}, down {down})"
            print(f"{name or 'listed':40} n={n}  top1 {r1 / n:.3f} ({r1})  top3 {r3 / n:.3f} ({r3})  ms p50 {statistics.median(times):.0f} p95 {sorted(times)[int(.95 * n)]:.0f}", flush=True)
        ms = emb.have.get("@ms")
        if ms:
            print(f"question vector ms p50 {statistics.median(ms):.0f}")
    finally:
        emb.close()


if __name__ == "__main__":
    main()
