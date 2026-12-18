"""Score the fast path on one or more query batches: is a page that holds the answer among the first k results?

  uv run python tools/eval_search.py --home DIR --db FILE --server PATH [--ingest] DOMAIN[:BATCH] ...

Every fact that an answer needs counts by itself. "all@10" is the share of questions with all their facts in the first 10.
"""
import argparse
import collections
import json
import pathlib
import statistics
import sys
import time

ROOT = pathlib.Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "src"))
from pdfrag.engine import Embedder  # noqa: E402
from pdfrag.ingest import ingest  # noqa: E402
from pdfrag.search import search  # noqa: E402
from pdfrag.store import Store  # noqa: E402


def line(name, r):
    hit = lambda k: sum(x is not None and x <= k for x in r) / len(r)
    print(f"{name:14} n={len(r):3}  r@1 {hit(1):.2f}  r@5 {hit(5):.2f}  r@10 {hit(10):.2f}  mrr {sum(1 / x for x in r if x) / len(r):.2f}")


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--home", required=True, type=pathlib.Path)
    a.add_argument("--db", required=True)
    a.add_argument("--server", required=True)
    a.add_argument("--corpus", default="corpus8", help="folder under --home with DOMAIN/*.pdf and DOMAIN/truth.json")
    a.add_argument("--ingest", action="store_true")
    a.add_argument("--show", action="store_true", help="print the misses")
    a.add_argument("domains", nargs="+")
    a = a.parse_args()
    store = Store(a.db)
    with Embedder(a.server, a.home / "models/embeddinggemma-2", "-ngl", 99) as emb:
        if a.ingest:
            for d in a.domains:
                for pdf in sorted((a.home / a.corpus / d.split(":")[0]).glob("*.pdf")):
                    t, spent = time.time(), collections.Counter()

                    def progress(done, total, what):
                        nonlocal t
                        spent[what] += time.time() - t
                        t = time.time()
                    r = ingest(store, emb, pdf, progress)
                    print(f"{pdf.stem:18} {r}  " + "  ".join(f"{k} {v:.1f} s" for k, v in spent.items()), flush=True)
        emb.query("warm up")
        ranks, by_kind, by_domain, whole, times, misses = [], collections.defaultdict(list), collections.defaultdict(list), [], [], []
        for item in a.domains:
            domain, _, batch = item.partition(":")
            truth = json.loads((a.home / a.corpus / domain / "truth.json").read_text(encoding="utf-8"))
            for q in json.loads((ROOT / "eval/queries" / domain / f"{batch or 'tune-1'}.json").read_text(encoding="utf-8"))["queries"]:
                t = time.perf_counter()
                hits = search(store, emb, " ".join(q["before"][-1:] + [q["query"]]), k=20)
                times.append((time.perf_counter() - t) * 1000)
                places, mine = [(pathlib.Path(h["path"]).stem, h["page"]) for h in hits], []
                for f in q["facts"]:
                    want = {(truth[f]["doc"], p) for p in truth[f]["pages"]}
                    rank = next((i for i, p in enumerate(places, 1) if p in want), None)
                    mine.append(rank)
                    if rank is None or rank > 5:
                        misses.append((q["query"], f, sorted(want), rank, places[:3]))
                ranks += mine
                by_kind[q["type"]] += mine
                by_domain[domain] += mine
                if mine:
                    whole.append(all(r and r <= 10 for r in mine))
    line("ALL", ranks)
    for group in ([by_domain] if len(by_domain) > 1 else []) + [by_kind]:
        print()
        for kind, r in sorted(group.items()):
            if r:
                line(kind, r)
    times.sort()
    print(f"\nall@10 {sum(whole) / len(whole):.2f} of {len(whole)} questions   "
          f"query ms: p50 {statistics.median(times):.0f}  p95 {times[int(len(times) * .95)]:.0f}  max {times[-1]:.0f}")
    if a.show:
        for m in misses:
            print("miss", *m, sep=" | ")


if __name__ == "__main__":
    main()
