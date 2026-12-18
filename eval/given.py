"""Offline: does the proof reach the model, and how much of what it is given comes from the question's own documents? No chat model, only search.

  python eval/given.py --server LLAMA_SERVER --models MODELS --libs LIBS --truth CORPUS [--full full.db] [--set NAME=VALUE ...] [domains]

For each tuning question the passages are picked as plain.written picks them (search, the best passages by score, at most PASSAGES of them; without the
lookups of a pack and the second document). Counted: "proof" = every fact of the key has one of its pages among them; "own" = share of the passages from the
question's own documents (in a joined library); "top8" = share of the best eight pages from them. With --full the questions are asked of the joined library,
without it of each domain's own (LIBS/DOMAIN-v12.db). --set changes a number in search.py or plain.py, as ask_batch does.
"""
import argparse
import json
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "src"))
from pdfrag import plain, search as S  # noqa: E402
from pdfrag.engine import Embedder  # noqa: E402
from pdfrag.store import Store  # noqa: E402


class Cached:
    """The search model's vectors for queries, kept: the same questions are asked again for every setting."""

    def __init__(self, emb, file):
        self.emb, self.file = emb, file
        self.have = json.loads(file.read_text()) if file.exists() else {}

    def query(self, q):
        if q not in self.have:
            self.have[q] = [float(x) for x in self.emb.query(q)]
            self.file.write_text(json.dumps(self.have))
        import numpy as np
        return np.array(self.have[q], np.float32)


def picked(store, emb, queries):
    hits = S.search(store, emb, queries, k=max(20, plain.PASSAGES), read_only=False)
    passages = plain.kept(sorted(((p["score"], h, p) for h in hits for p in h["passages"] if p["kind"] != "card"), key=lambda x: -x[0]))
    out, seen = [], set()
    for _, h, p in passages:
        key = p["kind"] in ("picture", "figure"), p["text"] or (h["doc"], h["page"], json.dumps(p["box"]))
        if key not in seen and len(out) < plain.PASSAGES:
            seen.add(key)
            out.append((h["doc"], h["page"]))
    return out, [(h["doc"], h["page"]) for h in hits[:8]]


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--server", required=True)
    a.add_argument("--models", required=True, type=pathlib.Path)
    a.add_argument("--libs", required=True, type=pathlib.Path)
    a.add_argument("--truth", required=True, type=pathlib.Path)
    a.add_argument("--full", type=pathlib.Path)
    a.add_argument("--set", action="append", default=[])
    a.add_argument("--only", help="one list of search.WEIGHT alone (words, grams, text, picture): which one brings the other books")
    a.add_argument("--cache", type=pathlib.Path, default=pathlib.Path("query-vectors.json"))
    a.add_argument("domains", nargs="*")
    a = a.parse_args()
    for name, value in (x.split("=") for x in a.set):
        mod = S if hasattr(S, name) else plain
        setattr(mod, name, type(getattr(mod, name))(value))
    if a.only:
        S.WEIGHT = {k: v if k == a.only else 0.0 for k, v in S.WEIGHT.items()}
    domains = a.domains or sorted(p.name.removesuffix("-v12.db") for p in a.libs.glob("*-v12.db"))
    stems = {d: {pathlib.PureWindowsPath(p).stem for (p,) in Store(a.libs / f"{d}-v12.db").db.execute("SELECT path FROM docs")} for d in domains}
    full = Store(a.full) if a.full else None
    tot = {"q": 0, "proof": 0, "own": 0.0, "top8": 0.0}
    with Embedder(a.server, a.models / "embeddinggemma-2", "-t", 8) as e:
        emb = Cached(e, a.cache)
        for d in domains:
            store = full or Store(a.libs / f"{d}-v12.db")
            name = {i: pathlib.PureWindowsPath(p).stem for i, p in store.db.execute("SELECT id, path FROM docs")}
            truth = json.loads((a.truth / d / "truth.json").read_text())
            n = {"q": 0, "proof": 0, "own": 0.0, "top8": 0.0}
            t = time.time()
            for q in json.loads((ROOT / "eval/queries" / d / "tune-1.json").read_text())["queries"]:
                if not q["facts"]:
                    continue
                before = q["before"][-1:]
                got, top = picked(store, emb, [q["query"]] + [f"{b} {q['query']}" for b in before])
                pages = {(name[doc], page) for doc, page in got}
                need = [{(truth[i]["doc"], p) for p in truth[i]["pages"]} for i in q["facts"]]
                n["q"] += 1
                n["proof"] += all(x & pages for x in need)
                n["own"] += sum(name[doc] in stems[d] for doc, _ in got) / max(1, len(got))
                n["top8"] += sum(name[doc] in stems[d] for doc, _ in top) / max(1, len(top))
            for k in tot:
                tot[k] += n[k]
            print(f"{d:11} proof {n['proof'] / n['q']:.3f}  own {n['own'] / n['q']:.3f}  top8 {n['top8'] / n['q']:.3f}  ({n['q']} questions, {time.time() - t:.0f} s)", flush=True)
    print(f"{'all':11} proof {tot['proof'] / tot['q']:.3f}  own {tot['own'] / tot['q']:.3f}  top8 {tot['top8'] / tot['q']:.3f}  ({tot['q']} questions)  {' '.join(a.set)}")


if __name__ == "__main__":
    main()
