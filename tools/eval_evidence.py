"""Does the evidence that an answer is written from hold the facts? Runs the app's own path up to the writing step, so it needs no grader.

For every tuning question: do the numbers and names of its facts stand in the prompt?
  python tools/eval_evidence.py --home DIR --server PATH [--tries FILE.py] [--show NAME] domain=DB ...
A file of tries holds TRIES = {name: {"plain.PASSAGES": 30, ...}}.
No chat model is started. --vectors FILE keeps the questions' vectors, so that later runs need no model at all."""
import argparse
import json
import pathlib
import re
import statistics
import sys
import time
import types

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from pdfrag import answer as qa, evidence, packs, plain, search  # noqa: E402
from pdfrag.engine import Embedder  # noqa: E402
from pdfrag.store import Store  # noqa: E402
from ask_batch import ROOT  # noqa: E402

MODULES = {"answer": qa, "evidence": evidence, "search": search, "plain": plain}


def marks(text):
    """What a fact can be recognised by: its numbers, codes and names."""
    return {m.casefold().strip(".,:/") for m in re.findall(r"\d[\d.,/:]*|\b[A-Z][a-z]{2,}", text)}


class Remembered:
    """The embedding model, started only for a question whose vector isn't in the file yet."""

    def __init__(self, path, start):
        self.path, self.start, self.model, self.known = path, start, None, {}
        if path and path.exists():
            with np.load(path) as f:
                self.known = dict(zip(f["texts"].tolist(), f["vectors"]))

    def query(self, q):
        if q not in self.known:
            self.model = self.model or self.start()
            self.known[q] = self.model.query(q)
        return self.known[q]

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self.model:
            self.model.close()
            if self.path:
                np.savez(self.path, texts=np.array(list(self.known)), vectors=np.array(list(self.known.values()), np.float32))


def flat(text):
    return f" {' '.join(re.findall(r'[^\W_]+(?:[.,][0-9]+)*', text.casefold()))} "


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--home", required=True, type=pathlib.Path)
    a.add_argument("--server", required=True)
    a.add_argument("--ctx", type=int, default=16384)
    a.add_argument("--tries", type=pathlib.Path)
    a.add_argument("--vectors", type=pathlib.Path)
    a.add_argument("--pack", default="generic", help="domain pack name (default: generic)")
    a.add_argument("--show", default="", help="print the misses of this try")
    a.add_argument("domains", nargs="+", help="domain=database")
    a.add_argument("--type", help="only questions of this type")
    a = a.parse_args()
    pack = packs.load(a.pack)
    tries = {"as it is": {}}
    if a.tries:
        space = {}
        exec(a.tries.read_text(encoding="utf-8"), space)
        tries = space["TRIES"]
    chat = types.SimpleNamespace(ctx=a.ctx, ask=lambda *_, **__: "none")  # asked only which whole documents are meant
    with Remembered(a.vectors, lambda: Embedder(a.server, a.home / "models/embeddinggemma-2", "-ngl", 99)) as emb:
        for name, change in tries.items():
            before = {k: getattr(MODULES[k.split(".")[0]], k.split(".")[1]) for k in change}
            for k, v in change.items():
                setattr(MODULES[k.split(".")[0]], k.split(".")[1], v)
            scores, size = {"text": [], "figure": [], "picture": [], "proof": []}, []
            times = []
            for item in a.domains:
                spec, db = item.split("=")
                domain, _, batch = spec.partition(":")
                store = Store(a.home / db)
                paths = dict(store.db.execute("SELECT id, path FROM docs"))
                names = {i: pathlib.Path(p.replace("\\", "/")).stem for i, p in paths.items()}
                truth = json.loads((a.home / "corpus8" / domain / "truth.json").read_text(encoding="utf-8"))
                qs = json.loads((ROOT / f"eval/queries/{domain}/{batch or 'tune-1'}.json").read_text(encoding="utf-8"))["queries"]
                said = {q["query"]: q["answer"] for q in qs}
                qs = [q for q in qs if a.type in (None, q["type"])]
                for q in qs:
                    t, prompt = time.perf_counter(), None
                    events = plain.answer(store, emb, chat, q["query"], [(b, said.get(b, "")) for b in q["before"]], trace=True, pack=pack)
                    for e in events:
                        if "prompt" in e:
                            prompt = e["prompt"]
                            break
                    events.close()
                    times.append(time.perf_counter() - t)
                    given = prompt[-1]["content"]
                    given = given if isinstance(given, str) else " ".join(x.get("text", "") for x in given)
                    have, plain_text = marks(given), flat(given)
                    size.append(len(given))
                    for quote in q.get("proof", []):
                        there = flat(quote).split()
                        runs = [" ".join(there[k:k + 5]) for k in range(max(1, len(there) - 4))]  # five words in a row, since a page may break it
                        scores["proof"].append(statistics.mean(f" {r} " in plain_text for r in runs))
                        if name == a.show and scores["proof"][-1] < 0.7:
                            print("   ", q["id"], "proof", f"{scores['proof'][-1]:.2f}", "|", q["query"][:60], "|", quote[:110], flush=True)
                    if q["type"] == "unanswerable":
                        continue
                    for f in (truth[f] for f in q["facts"]):
                        ids = {i for i, n in names.items() if n == f["doc"]}
                        page = set().union(set(), *(marks(x) for i in ids for p in f["pages"] for x, in store.db.execute("SELECT text FROM passages WHERE doc = ? AND page = ?", (i, p))))
                        want = marks(f["statement"]) & page
                        shown = [t for i in ids for p in f["pages"] for t, in store.db.execute("SELECT text FROM passages WHERE doc = ? AND page = ? AND kind = 'figure'", (i, p))]
                        if f["where"] == "figure" and shown:  # is the description of one of the page's pictures there
                            scores["picture"].append(max(f"[picture: {t[:60]}" in given for t in shown))
                            if name == a.show and not scores["picture"][-1]:
                                print("   ", q["id"], "picture", f["doc"], f["pages"], "|", q["query"][:60], flush=True)
                        if not want:
                            continue
                        share = len(want & have) / len(want)
                        scores["figure" if f["where"] == "figure" else "text"].append(share)
                        if name == a.show and share < 0.99:
                            print("   ", q["id"], f"{share:.2f}", f["doc"], f["pages"], sorted(want - have)[:6], "|", q["query"][:60], flush=True)
            for k, v in before.items():
                setattr(MODULES[k.split(".")[0]], k.split(".")[1], v)
            mean = lambda x: statistics.mean(x) if x else 0
            part = "  ".join(f"{k} {mean(v):.2f}, in full {mean([s >= (0.7 if k == "proof" else 0.99) for s in v]):.2f} ({len(v)})" for k, v in scores.items() if v)
            times.sort()
            print(f"{name:20} facts: {part}"
                  f"  characters p50 {statistics.median(size):.0f}  p50 {times[len(times) // 2]:.2f} s p95 {times[int(len(times) * .95)]:.2f} s", flush=True)


if __name__ == "__main__":
    main()
