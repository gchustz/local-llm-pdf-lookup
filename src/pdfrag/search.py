"""The fast path: full-text, typo-tolerant and vector search, fused. No chat model."""
import json
import re
import sqlite3

import numpy as np

POOL = 60   # candidates taken from each list
RRF = 30    # larger values flatten the difference between ranks
WEIGHT = {"words": 1.0, "grams": 0.5, "text": 1.0, "picture": 0.7}
ANCHOR = 0    # 10 tried (g15full): off, as it moved no answers (-0.01 +- 0.14 against g14full) though it raised the own share offline. A question term that at most this many documents hold is an anchor: it names the thing asked about (a drug, a box number, a bank)
SPARE = 0.3   # passages of documents that hold none of the anchors, when a found document holds one, count this much (g13full: of the answers that fell
              # in the library of 300 books, most cited an unrelated public book beside the right one, as a second source or as "conflicting")
STOP = set("a an and are can did do does for from had has have how i in is it me my of on or that the their they thing this to "
           "was what when where which who why with you your w".split())


CLITIC = re.compile(r"(?<=[^\W_])['\u2019](?:s|t|d|ll|re|ve|m)\b", re.I)  # "where's" was the terms "where" and "s"
STOP |= {"don", "doesn", "didn", "isn", "aren", "wasn", "weren", "won", "can't"}


def terms(q):
    return [t for t in re.findall(r"[^\W_]+(?:[-./][^\W_]+)*", CLITIC.sub("", q)) if t.casefold() not in STOP]


ENDING = 1  # 1: a word's ending is taken off before the prefix match, so that "assays" finds "assayed", "printed" "PRINTERS'" (g23 offline:
#  the passages that held the answer rose from rank 34 to 8, 4 to 1 and 26 to 0 in the words list)


def stem(t):
    """The word without a plural, -ed, -ing or -ers ending, when at least four letters stay."""
    low = t.casefold()
    for end in ("ies", "ing", "ers", "ed", "es", "s"):
        if low.endswith(end) and len(low) - len(end) >= 4 and not low.endswith("ss"):
            return t[:-len(end)]
    return t


UNIT = re.compile(r"(\d+(?:\.\d+)?)([a-z]{1,3})", re.I)  # 24h, 5mg, 10ml: a table may write them apart (24 h), which is two words to the index (ux-3 nurse)
COVER = 1  # 1: passages that hold every term of the question come first in the words list, then the rest by BM25 (ux-3: tenant, nurse: one rare word
#  such as "landlord" ranked a passage with few of the question's words as high as the clause that has them all)


def _match(t, quoted):
    """One term as an FTS5 query: a prefix for words, and a number with its unit also when they are written apart."""
    m = UNIT.fullmatch(t)
    if m:
        return f'({quoted(t)} OR ({quoted(m[1])} {quoted(m[2])}))'
    if len(t) > 3 and t.isalpha():
        return quoted(stem(t) if ENDING else t) + "*"
    return quoted(t)


def _fts(store, table, query, docs):
    if not query:
        return []
    only = "" if docs is None else f" AND (SELECT doc FROM passages WHERE id = {table}.rowid) IN ({','.join(map(str, docs)) or 'NULL'})"
    return [r[0] for r in store.db.execute(f"SELECT rowid FROM {table} WHERE {table} MATCH ?{only} ORDER BY bm25({table}) LIMIT ?", (query, POOL))]


def unknown(store, ts):
    """The terms that stand nowhere in the library: most likely typed wrong. Only they are looked for by their parts of three letters, which in a
    library of 50,000 pages costs some 200 ms for a whole question and nothing for these few."""
    try:
        store.db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.words_vocab USING fts5vocab(main, words, 'row')")
        parts = {t: [w for w in re.split(r"[^\w]+", t.casefold()) if w] for t in ts}
        every = sorted({w for ws in parts.values() for w in ws})
        known = {r[0] for r in store.db.execute(f"SELECT term FROM temp.words_vocab WHERE term IN ({','.join('?' * len(every))})", every)} if every else set()
    except sqlite3.OperationalError:  # sqlite without fts5vocab: all of them, as before
        return list(ts)
    return [t for t, ws in parts.items() if not set(ws) <= known]


def ranked(store, embedder, q, docs=None):
    """{passage id: fused score} for one query. docs limits it to these document ids, before the best are picked. Without embedder only the words count.
    A word also finds the longer words that begin with it (exudate: exudates)."""
    ts = terms(q) or [q]
    quoted = lambda s: '"' + s.replace('"', '""') + '"'
    grams = {t[i:i + 3].casefold() for t in unknown(store, ts) for i in range(len(t) - 2)}
    words = _fts(store, "words", " OR ".join(_match(t, quoted) for t in ts), docs)
    if COVER and len(ts) > 1:
        every = _fts(store, "words", " AND ".join(_match(t, quoted) for t in ts), docs)
        words = list(dict.fromkeys(every + words))[:POOL]
    lists = {"words": words, "grams": _fts(store, "grams", " OR ".join(map(quoted, sorted(grams))), docs)}
    ids, owner, is_pic, vecs = store.matrix() if embedder else ((), None, None, None)
    if len(ids):
        sims = vecs @ embedder.query(q)
        if docs is not None:
            here = np.isin(owner, list(docs))
            is_pic, text = is_pic & here, ~is_pic & here
        else:
            text = ~is_pic
        for name, mask in (("text", text), ("picture", is_pic)):
            order = np.argsort(-np.where(mask, sims, -2))[:min(POOL, int(mask.sum()))]
            lists[name] = ids[order].tolist()
    score = {}
    for name, hits in lists.items():
        for rank, pid in enumerate(hits):
            score[pid] = score.get(pid, 0) + WEIGHT[name] / (RRF + rank)
    return anchored(store, ts, score) if ANCHOR and score else score


def anchored(store, ts, score):
    """Passages of documents that hold none of the question's anchors weigh SPARE, if any found document holds one. Offline on the large library
    (eval/rank_lab.py, 308 tuning questions): the proof reached as often (0.890), and the share of passages from the question's own documents 0.469 -> 0.530;
    on the small libraries no change."""
    holders = set()
    for t in ts:
        if len(t) < 3:
            continue
        m = '"' + t.replace('"', '""') + '"' + ("*" if len(t) > 3 and t.isalpha() else "")
        try:
            ds = {d for (d,) in store.db.execute("SELECT DISTINCT p.doc FROM words w JOIN passages p ON p.id = w.rowid WHERE words MATCH ? LIMIT ?", (m, ANCHOR + 1))}
        except sqlite3.OperationalError:
            continue
        if len(ds) <= ANCHOR:
            holders |= ds
    if not holders:
        return score
    doc = dict(store.db.execute(f"SELECT id, doc FROM passages WHERE id IN ({','.join('?' * len(score))})", list(score)))
    if not holders & set(doc.values()):
        return score
    return {pid: s if doc.get(pid) in holders else s * SPARE for pid, s in score.items()}


def search(store, embedder, queries, k=10, read_only=True, doc=None, pictures=False):
    """Returns the best pages, best first: [{doc, title, page, path, score, passages: [{id, kind, section, text, box, score}]}].

    With several queries a page scores by its best showing in each, the first query counting double. pictures: only pages whose pictures match."""
    queries = [queries] if isinstance(queries, str) else queries
    if doc:
        docs = [doc]
    elif read_only and store.db.execute("SELECT EXISTS(SELECT 1 FROM docs WHERE read = 0)").fetchone()[0]:
        docs = [r[0] for r in store.db.execute("SELECT id FROM docs WHERE read = 1")]
    else:
        docs = None
    pages = {}
    for n, q in enumerate(queries):
        score = ranked(store, embedder, q, docs)
        if not score:
            continue
        rows = store.db.execute(
            f"SELECT p.id, p.doc, d.title, p.page, p.kind, p.section, p.text, p.box, d.path, d.dated FROM passages p JOIN docs d ON d.id = p.doc "
            f"WHERE p.id IN ({','.join('?' * len(score))})", list(score)).fetchall()
        best = {}
        for pid, did, title, page, kind, section, text, box, path, dated in rows:
            if pictures and kind not in ("picture", "figure"):
                continue
            hit = pages.setdefault((did, page), {"doc": did, "title": title, "page": page, "path": path, "dated": dated, "score": 0.0, "found": {}})
            part = hit["found"].setdefault(pid, {"id": pid, "kind": kind, "section": section, "text": text, "box": json.loads(box), "score": 0.0})
            part["score"] = max(part["score"], score[pid])
            best[did, page] = max(best.get((did, page), 0), score[pid])
        for key, s in best.items():
            pages[key]["score"] += s * (1 if n else 2)
    out = sorted(pages.values(), key=lambda h: -h["score"])[:k]
    for h in out:
        h["passages"] = sorted(h.pop("found").values(), key=lambda p: -p["score"])
    return out
