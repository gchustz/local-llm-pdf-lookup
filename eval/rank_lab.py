"""Offline ranking lab for the large library: the candidates of every tuning question are gathered once (each list's raw scores, and which documents
hold each question term), then ranking variants are scored in seconds by the measures of given.py (proof, own, top8).

  python eval/rank_lab.py gather --server S --models M --libs LIBS --truth CORPUS --full full.db --out cand-full.pkl
  python eval/rank_lab.py gather ... (without --full: each domain's own library) --out cand-small.pkl
  python eval/rank_lab.py score cand-full.pkl [VARIANT ...]    (VARIANT: name=value,name=value; see Params)
"""
import argparse
import json
import math
import pathlib
import pickle
import re
import sys

import numpy as np

ROOT = pathlib.Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "eval"))
from pdfrag import plain, search as S  # noqa: E402

BIG = 300


def gather_one(store, emb, queries):
    """Per query: the lists with raw scores, deeper than search.POOL."""
    out = []
    ids, owner, is_pic, vecs = store.matrix()
    for q in queries:
        ts = S.terms(q) or [q]
        quoted = lambda s: '"' + s.replace('"', '""') + '"'
        grams = {t[i:i + 3].casefold() for t in S.unknown(store, ts) for i in range(len(t) - 2)}
        lists = {}
        for name, table, query in (("words", "words", " OR ".join(quoted(t) + ("*" if len(t) > 3 and t.isalpha() else "") for t in ts)),
                                   ("grams", "grams", " OR ".join(map(quoted, sorted(grams))))):
            lists[name] = [] if not query else store.db.execute(
                f"SELECT rowid, bm25({table}) FROM {table} WHERE {table} MATCH ? ORDER BY bm25({table}) LIMIT ?", (query, BIG)).fetchall()
        sims = vecs @ emb.query(q)
        for name, mask in (("text", ~is_pic), ("picture", is_pic)):
            order = np.argsort(-np.where(mask, sims, -2))[:min(BIG, int(mask.sum()))]
            lists[name] = [(int(ids[i]), float(sims[i])) for i in order]
        # which documents hold each term (anywhere), for coverage
        holds = {}
        for t in ts:
            m = quoted(t) + ("*" if len(t) > 3 and t.isalpha() else "")
            holds[t] = {d for (d,) in store.db.execute("SELECT DISTINCT p.doc FROM words w JOIN passages p ON p.id = w.rowid WHERE words MATCH ?", (m,))}
        out.append({"q": q, "terms": ts, "lists": lists, "holds": holds})
    return out


def gather(a):
    from given import Cached
    from pdfrag.engine import Embedder
    from pdfrag.store import Store
    domains = sorted(p.name.removesuffix("-v12.db") for p in a.libs.glob("*-v12.db"))
    stems = {d: {pathlib.PureWindowsPath(p).stem for (p,) in Store(a.libs / f"{d}-v12.db").db.execute("SELECT path FROM docs")} for d in domains}
    data = {"questions": []}
    stores = {}
    with Embedder(a.server, a.models / "embeddinggemma-2", "-t", 8) as e:
        emb = Cached(e, a.cache)
        for d in domains:
            key = "full" if a.full else d
            if key not in stores:
                st = Store(a.full) if a.full else Store(a.libs / f"{d}-v12.db")
                meta = {pid: (doc, page, kind, len(text), text) for pid, doc, page, kind, text in st.db.execute("SELECT id, doc, page, kind, text FROM passages")}
                name = {i: pathlib.PureWindowsPath(p).stem for i, p in st.db.execute("SELECT id, path FROM docs")}
                ndocs = st.db.execute("SELECT count(*) FROM docs").fetchone()[0]
                stores[key] = (st, {"meta": meta, "name": name, "ndocs": ndocs})
            st, info = stores[key]
            truth = json.loads((a.truth / d / "truth.json").read_text())
            for q in json.loads((ROOT / "eval/queries" / d / "tune-1.json").read_text())["queries"]:
                if not q["facts"]:
                    continue
                qs = [q["query"]] + [f"{b} {q['query']}" for b in q["before"][-1:]]
                need = [sorted({(truth[i]["doc"], p) for p in truth[i]["pages"]}) for i in q["facts"]]
                data["questions"].append({"domain": d, "lib": key, "id": q.get("id"), "key": f"{key}/{d}/{len(data['questions'])}", "runs": gather_one(st, emb, qs), "need": need, "own": sorted(stems[d])})
            print(d, len(data["questions"]), flush=True)
    for key, (st, info) in stores.items():
        used = {pid for q in data["questions"] if q["lib"] == key for r in q["runs"] for l in r["lists"].values() for pid, _ in l}
        info["meta"] = {pid: m for pid, m in info["meta"].items() if pid in used}
        data.setdefault("libs", {})[key] = info
    a.out.write_bytes(pickle.dumps(data))


DEFAULT = dict(pool=60, rrf=30, words=1.0, grams=0.5, text=1.0, picture=0.7, pages=40, passages=40,
               cover=0.0,      # passage score times (1 + cover * C(doc)), C = idf-weighted share of the question's terms the document holds
               cpow=1.0,       # C ** cpow
               docrrf=0.0,     # add docrrf * document-level fused score (each list's documents ranked by their best passage)
               docmass=0.0,    # add docmass * (doc's summed passage score / the strongest doc's)
               lenb=0.0,       # words list re-ranked by its bm25 with length normalisation b (0: as FTS5 gives it)
               reserve=0,      # passages kept for the best documents by document score
               topdocs=3,
               rrn=0,          # the best rrn candidates (baseline order) put in the reranker's order (scores from rerank_run.py, --rr FILE)
               rrmix=1.0,      # 1: the reranker's order alone; below 1: fused with the baseline rank, rrmix the reranker's weight
               rrmin=-1.0,
               anchor=0,       # terms held by at most this many documents are the question's anchors (0: off)
               afac=0.0,       # a document holding none of the anchors (when some candidate document holds one): its passages' scores times afac
               amin=1,
               rcut=0.0,       # passages scoring under rcut times the best one are left out, keeping at least rkeep
               rkeep=12)         # anchors needed: at least min(amin, anchors held by the best-holding document)     # candidates under this reranker score dropped (after reordering; -1: none)


def candidates(data, Q, p, with_pages=False):
    """The baseline pick before the cut: [(score, (doc, page), passage id)] best first, from the best pages."""
    info = data["libs"][Q["lib"]]
    meta, ndocs = info["meta"], info["ndocs"]
    if True:
        pages, found = {}, {}
        for n, run in enumerate(Q["runs"]):
            lists = {k: v[:p["pool"]] for k, v in run["lists"].items()}
            if p["lenb"]:
                lists["words"] = relen(run, meta, p)[:p["pool"]]
            sc = {}
            for lname, hits in lists.items():
                for rank, (pid, _) in enumerate(hits):
                    sc[pid] = sc.get(pid, 0) + p[lname] / (p["rrf"] + rank)
            if p["cover"] or p["docrrf"] or p["docmass"]:
                holds, ts = run["holds"], run["terms"]
                idf = {t: math.log(1 + ndocs / (1 + len(holds.get(t, ())))) for t in ts}
                total = sum(idf.values()) or 1
                docs = {meta[pid][0] for pid in sc}
                cov = {d: sum(idf[t] for t in ts if d in holds.get(t, ())) / total for d in docs}
                drrf = {}
                for lname, hits in lists.items():
                    seen = []
                    for pid, _ in hits:
                        d = meta[pid][0]
                        if d not in seen:
                            seen.append(d)
                    for r, d in enumerate(seen):
                        drrf[d] = drrf.get(d, 0) + p[lname] / (p["rrf"] + r)
                mass = {}
                for pid, s in sc.items():
                    mass[meta[pid][0]] = mass.get(meta[pid][0], 0) + s
                top = max(mass.values(), default=1)
                for pid in sc:
                    d = meta[pid][0]
                    sc[pid] = sc[pid] * (1 + p["cover"] * cov[d] ** p["cpow"]) + p["docrrf"] * drrf.get(d, 0) + p["docmass"] * mass[d] / top / (p["rrf"])
            if p["anchor"]:
                holds, ts = run["holds"], run["terms"]
                anchors = [t for t in ts if 0 < len(holds.get(t, ())) <= p["anchor"] and len(t) > 2]
                if anchors:
                    n_of = {}
                    for pid in sc:
                        d = meta[pid][0]
                        if d not in n_of:
                            n_of[d] = sum(d in holds[t] for t in anchors)
                    need = min(p["amin"], max(n_of.values(), default=0))
                    if need:
                        for pid in sc:
                            if n_of[meta[pid][0]] < need:
                                sc[pid] *= p["afac"]
            best = {}
            for pid, s in sc.items():
                doc, page, kind, _, _ = meta[pid]
                pages.setdefault((doc, page), 0.0)
                f = found.setdefault((doc, page), {})
                f[pid] = max(f.get(pid, 0), s)
                best[doc, page] = max(best.get((doc, page), 0), s)
            for key, s in best.items():
                pages[key] += s * (1 if n else 2)
        top_pages = sorted(pages, key=lambda k: -pages[k])[:max(20, p["pages"])]
        cands = sorted(((s, key, pid) for key in top_pages for pid, s in found[key].items() if meta[pid][2] != "card"), key=lambda x: -x[0])
    return (cands, top_pages) if with_pages else cands


def score(data, p, rr=None):
    tot = {"q": 0, "proof": 0, "own": 0.0, "top8": 0.0, "n": 0}
    per = {}
    for Q in data["questions"]:
        info = data["libs"][Q["lib"]]
        meta, name = info["meta"], info["name"]
        cands, top_pages = candidates(data, Q, p, with_pages=True)
        if p["rrn"] and rr is not None:
            have = rr.get(Q["key"], {})
            head, tail = cands[:p["rrn"]], cands[p["rrn"]:]
            base = {c[2]: i for i, c in enumerate(head)}
            byrr = sorted(head, key=lambda c: -have.get(str(c[2]), -1))
            rpos = {c[2]: i for i, c in enumerate(byrr)}
            m = p["rrmix"]
            head = sorted(head, key=lambda c: -(m / (10 + rpos[c[2]]) + (1 - m) / (10 + base[c[2]])))
            if p["rrmin"] >= 0:
                head = [c for c in head if have.get(str(c[2]), 1.0) >= p["rrmin"]]
            cands = head + (tail if p["rrmin"] < 0 else [])
        got, seen = [], set()
        if p["reserve"]:
            dscore = {}
            for s, key, pid in cands:
                dscore[key[0]] = dscore.get(key[0], 0) + s
            lead = sorted(dscore, key=lambda d: -dscore[d])[:p["topdocs"]]
            pre = [c for c in cands if c[1][0] in lead][:p["reserve"]]
            cands = pre + [c for c in cands if c not in pre]
        top_s = cands[0][0] if cands else 0
        for s, key, pid in cands:
            doc, page, kind, _, text = meta[pid]
            k = (kind in ("picture", "figure"), text or (doc, page, pid))
            if p["rcut"] and len(got) >= p["rkeep"] and s < p["rcut"] * top_s:
                break
            if k not in seen and len(got) < p["passages"]:
                seen.add(k)
                got.append(key)
        gotn = {(name[d], pg) for d, pg in got}
        own = set(Q["own"])
        npass = len(got)
        r = {"proof": all({tuple(x) for x in need} & gotn for need in Q["need"]),
             "own": sum(name[d] in own for d, _ in got) / max(1, len(got)),
             "top8": sum(name[d] in own for d, _ in top_pages[:8]) / 8, "n": npass}
        for agg in (tot, per.setdefault(Q["domain"], {"q": 0, "proof": 0, "own": 0.0, "top8": 0.0, "n": 0})):
            agg["q"] += 1
            for k in r:
                agg[k] += r[k]
    return tot, per


WORD = re.compile(r"[^\W_]+")


def relen(run, meta, p, k1=1.2):
    """The words list scored again: bm25 with length normalisation b over the candidates FTS5 gave (its own idf kept through df of the candidates)."""
    ts = [t.casefold() for t in run["terms"]]
    hits = run["lists"]["words"]
    if not hits:
        return []
    toks = {pid: WORD.findall(meta[pid][4].casefold()) for pid, _ in hits}
    avg = sum(len(v) for v in toks.values()) / len(toks)
    holds = run["holds"]
    out = []
    for pid, _ in hits:
        w = toks[pid]
        s = 0.0
        for t, T in zip(ts, run["terms"]):
            tf = sum(1 for x in w if x == t or (len(t) > 3 and t.isalpha() and x.startswith(t)))
            if tf:
                idf = math.log(1 + 1000 / (1 + len(holds.get(T, ()))))
                s += idf * tf * (k1 + 1) / (tf + k1 * (1 - p["lenb"] + p["lenb"] * len(w) / avg))
        out.append((pid, s))
    return sorted(out, key=lambda x: -x[1])


def main():
    a = argparse.ArgumentParser()
    sub = a.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("gather")
    g.add_argument("--server", required=True)
    g.add_argument("--models", required=True, type=pathlib.Path)
    g.add_argument("--libs", required=True, type=pathlib.Path)
    g.add_argument("--truth", required=True, type=pathlib.Path)
    g.add_argument("--full", type=pathlib.Path)
    g.add_argument("--cache", type=pathlib.Path, default=pathlib.Path("query-vectors.json"))
    g.add_argument("--out", required=True, type=pathlib.Path)
    j = sub.add_parser("jobs", help="the reranker's work: the best N candidates of each question in the baseline order")
    j.add_argument("data", type=pathlib.Path)
    j.add_argument("out", type=pathlib.Path)
    j.add_argument("--n", type=int, default=100)
    s = sub.add_parser("score")
    s.add_argument("--rr", type=pathlib.Path, action="append", default=[], help="reranker scores (rerank_run.py), one per data file")
    s.add_argument("data", type=pathlib.Path, nargs="+", help="one or more gathered files, then variants")
    s.add_argument("--by-domain", action="store_true")
    a = a.parse_args()
    if a.cmd == "gather":
        return gather(a)
    if a.cmd == "jobs":
        data = pickle.loads(a.data.read_bytes())
        p = dict(DEFAULT, pages=a.n, passages=a.n)
        out = []
        for i, Q in enumerate(data["questions"]):
            Q.setdefault("key", f"{Q['lib']}/{Q['domain']}/{i}")
            meta = data["libs"][Q["lib"]]["meta"]
            pick = candidates(data, Q, p)[:a.n]
            out.append({"key": Q["key"], "query": Q["runs"][0]["q"], "items": [[pid, meta[pid][4]] for _, _, pid in pick]})
        a.out.write_text(json.dumps(out))
        return print(len(out), "questions,", sum(len(x["items"]) for x in out), "pairs")
    files = [x for x in a.data if x.suffix == ".pkl"]
    variants = [str(x) for x in a.data if x.suffix != ".pkl"] or [""]
    datas = [(f.stem, pickle.loads(f.read_bytes())) for f in files]
    for _, data in datas:
        for i, Q in enumerate(data["questions"]):
            Q.setdefault("key", f"{Q['lib']}/{Q['domain']}/{i}")
    rrs = [json.loads(f.read_text()) for f in a.rr] + [None] * len(datas)
    for v in variants:
        p = dict(DEFAULT)
        for kv in filter(None, v.split(",")):
            k, x = kv.split("=")
            p[k] = type(DEFAULT[k])(x)
        line = []
        for (stem, data), rr in zip(datas, rrs):
            tot, per = score(data, p, rr)
            line.append(f"{stem}: proof {tot['proof'] / tot['q']:.3f} own {tot['own'] / tot['q']:.3f} top8 {tot['top8'] / tot['q']:.3f} n {tot['n'] / tot['q']:.1f}")
            if a.by_domain:
                for d, n in sorted(per.items()):
                    print(f"   {stem} {d:11} proof {n['proof'] / n['q']:.3f} own {n['own'] / n['q']:.3f} top8 {n['top8'] / n['q']:.3f}")
        print(f"{v or 'baseline':40} " + " | ".join(line), flush=True)


if __name__ == "__main__":
    main()
