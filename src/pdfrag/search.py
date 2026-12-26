"""The fast path: full-text, typo-tolerant and vector search, fused. No chat model."""
import difflib
import json
import math
import re
import sqlite3

import numpy as np

from .editions import outdated

POOL = 300  # candidates taken from each list (wider pool with argpartition improves recall on large libraries at ~80 ms p50)
DOC_POOL = 40  # soft per-document cap in candidate lists (backfilled if under POOL) so one long book cannot crowd out the rest of a large library
RRF = 30    # larger values flatten the difference between ranks
WEIGHT = {"words": 1.0, "grams": 0.5, "rare": 0.4, "text": 1.0, "picture": 0.7}
PAGE_RRF = 1  # 1: fuse words, grams, rare and text at the (doc, page) level too, so different chunks of one page combine their lexical and vector ranks
DOC_PULL = 0.15  # gentle share of a document's best page score added to its other matched pages
ALIGN_H = 1  # 1: scale each page's passages by h["score"] / max_p so passage ranking reflects multi-query weights, page RRF and DOC_PULL without lifting weak passages
ANCHOR = 0    # 10 tried (g15full): off, as it moved no answers (-0.01 +- 0.14 against g14full) though it raised the own share offline. A question term that at most this many documents hold is an anchor: it names the thing asked about (a drug, a box number, a bank)
CODE = 1  # 1: a question code of letters and digits that the library holds (F-2291) puts down passages and pages that hold another code of the same
#  shape (F-2584) and not the asked one, by SPARE: the vectors barely tell the digits apart (ux-10 bookkeeper: another invoice ranked second)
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


def _fts(store, table, query, docs, limit=None):
    if not query:
        return []
    only = "" if docs is None else f" AND (SELECT doc FROM passages WHERE id = {table}.rowid) IN ({','.join(map(str, docs)) or 'NULL'})"
    return [r[0] for r in store.db.execute(f"SELECT rowid FROM {table} WHERE {table} MATCH ?{only} ORDER BY bm25({table}) LIMIT ?", (query, POOL if limit is None else limit))]


def _cap_by_doc(pids, doc_of, limit, cap):
    """Keep at most `cap` candidates per document first, backfilling from overflow so small libraries still fill `limit`."""
    if not cap or len(pids) <= cap:
        return pids[:limit]
    out, extra, counts = [], [], {}
    for pid in pids:
        d = doc_of.get(pid)
        if d is None:
            continue
        if counts.get(d, 0) < cap:
            counts[d] = counts.get(d, 0) + 1
            out.append(pid)
            if len(out) >= limit:
                return out
        else:
            extra.append(pid)
    return (out + extra)[:limit]


def _term_df(store, t):
    """Passage frequency of one query term from temp.words_vocab, or 0 if absent / vocab unavailable."""
    low = (stem(t) if ENDING and len(t) > 3 and t.isalpha() else t).casefold()
    try:
        if len(t) > 3 and t.isalpha():
            row = store.db.execute(
                "SELECT coalesce(sum(doc), 0) FROM temp.words_vocab WHERE term >= ? AND term < ?",
                (low, low[:-1] + chr(ord(low[-1]) + 1)),
            ).fetchone()
            return row[0] if row else 0
        toks = [w for w in re.split(r"[^\w]+", low) if w]
        if not toks:
            return 0
        row = store.db.execute(f"SELECT min(doc) FROM temp.words_vocab WHERE term IN ({','.join('?' * len(toks))})", toks).fetchone()
        return row[0] if row and row[0] is not None else 0
    except sqlite3.OperationalError:
        return 0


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


def meant(store, q):
    """{word as typed: the word of the library it most likely stands for}, for words that stand nowhere in it: notise, notice. For the list of pages,
    which also says so (ux-6, tenant: two clauses of the wrong lease led the list for "notise ... befor comming in")."""
    out, ts = {}, terms(q)
    odd = unknown(store, [t for t in ts if len(t) >= 5 and t.isalpha()])
    rest = " OR ".join(f'"{stem(t)}"*' for t in ts if t not in odd and len(t) > 3 and t.isalpha())
    for t in odd:
        low = t.casefold()
        try:
            near = [w for w, in store.db.execute("SELECT term FROM temp.words_vocab WHERE term >= ? AND term < ? AND length(term) BETWEEN ? AND ?",
                                                 (low[0], chr(ord(low[0]) + 1), len(low) - 2, len(low) + 2)) if w.isalpha()]
            if any(w.startswith(low) and len(w) > len(low) + 1 for w in near):
                continue  # the beginning of a longer word is found as it is
            like = sorted(((difflib.SequenceMatcher(None, low, w, autojunk=False).ratio(), w) for w in near), reverse=True)[:6]
            # of the words spelt alike, the one that stands beside the question's other words: notice with landlord, not noise
            fits = [(r * math.log(2 + store.db.execute("SELECT count(*) FROM words WHERE words MATCH ?", (f'"{w}"' + (f" AND ({rest})" if rest else ""),)).fetchone()[0]), w)
                    for r, w in like if r >= 0.8]
        except sqlite3.OperationalError:
            return out
        if fits:
            out[t] = max(fits)[1]
    return out


def rarity(store, q):
    total = store.db.execute("SELECT count(*) FROM passages").fetchone()[0]
    held = {w: _term_df(store, w) for w in dict.fromkeys(re.findall(r"[^\W_]+(?:[-/][^\W_]+)*", q.lower()))}
    return {w: round(math.log(1 + total / n), 2) for w, n in held.items() if n}


LEANS = re.compile(r"^\W*(?:and|but|what about|how about|which one)\b", re.I)
BACK = re.compile(r"\b(?:ones|(?:new|old|other|same|first|second|third|last|next) one|it|its|they|them|those|these|this|that|there|same)\b", re.I)


def follows(store, q, before):
    """The queries for a question after another one: with the question before joined to it first, when it points back (the new ones, it) or names nothing
    of its own, that is, no word that fewer than a tenth of the documents hold. Measured on 15 such questions and 12 changes of subject in the library of
    ux-6 (2026-12-18): the right document first in 13 of 15 (a list of opening words: 6), after a change of subject in 11 of 12 as before; a limit of
    5 % or 20 % gives the same."""
    if not before or before == q:
        return [q]
    if LEANS.search(q):
        return [f"{before} {q}", q]
    total, held = store.db.execute("SELECT count(*) FROM docs").fetchone()[0], []
    need = max(2, int(0.1 * total) + 1)  # strictly above both 0.02 * total and max(1, 0.1 * total), so stopping at `need` distinct docs is exact
    for t in terms(q):
        query = f'"{stem(t)}"*' if t.isalpha() and len(t) > 3 else '"' + t.replace('"', '""') + '"'
        held.append(store.db.execute(
            "SELECT count(*) FROM (SELECT DISTINCT p.doc FROM words w JOIN passages p ON p.id = w.rowid WHERE words MATCH ? LIMIT ?)",
            (query, need),
        ).fetchone()[0])
    common = min([n for n in held if n] or [total]) > 0.02 * total  # a word that no document holds ("ones") is no subject when the question points back
    back = (len(q.split()) <= 3 and all(held) or BACK.search(q)) and common or min(held or [total]) > max(1, 0.1 * total)
    return [f"{before} {q}", q] if back else [q]


def _ranked(store, embedder, q, docs=None):
    """({passage id: fused score}, {(doc, page): text-only page RRF score}) for one query."""
    raw_ts = terms(q) or [q]
    seen_t = set()
    ts = [t for t in raw_ts if not (t.casefold() in seen_t or seen_t.add(t.casefold()))]
    quoted = lambda s: '"' + s.replace('"', '""') + '"'
    grams = {t[i:i + 3].casefold() for t in unknown(store, ts) for i in range(len(t) - 2)}
    fts_lim = min(2000, POOL * 3) if DOC_POOL else POOL
    words = _fts(store, "words", " OR ".join(_match(t, quoted) for t in ts), docs, fts_lim)
    every = []
    if COVER and len(ts) > 1:
        every = _fts(store, "words", " AND ".join(_match(t, quoted) for t in ts), docs, POOL)
    rare_raw = []
    if WEIGHT.get("rare") and len(ts) > 1 and len(every) < 10:
        present = [(df, t) for t in ts if (df := _term_df(store, t)) > 0]
        present.sort(key=lambda x: x[0])
        for k_sub in (3, 2):
            if len(present) >= k_sub and len(rare_raw) < 30:
                rare_raw.extend(_fts(store, "words", " AND ".join(_match(t, quoted) for _, t in present[:k_sub]), docs, POOL))
        if present:
            n_pass = store.db.execute("SELECT count(*) FROM passages").fetchone()[0]
            df_cap = min(120, max(12, int(0.004 * n_pass)))
            sel = [t for df, t in present if df <= df_cap][:3]
            if sel:
                rare_raw.extend(_fts(store, "words", " OR ".join(_match(t, quoted) for t in sel), docs, POOL))
        rare_raw = list(dict.fromkeys(rare_raw))
    if DOC_POOL and (words or rare_raw):
        fts_pids = list(dict.fromkeys(words + rare_raw))
        fts_doc = dict(store.db.execute(f"SELECT id, doc FROM passages WHERE id IN ({','.join('?' * len(fts_pids))})", fts_pids))
        if words:
            words = _cap_by_doc(words, fts_doc, POOL, DOC_POOL)
        if rare_raw:
            rare_raw = _cap_by_doc(rare_raw, fts_doc, POOL, DOC_POOL)
    else:
        words, rare_raw = words[:POOL], rare_raw[:POOL]
    if every:
        words = list(dict.fromkeys(every + words))[:POOL]
    lists = {"words": words, "grams": _fts(store, "grams", " OR ".join(map(quoted, sorted(grams))), docs, POOL)}
    if rare_raw:
        lists["rare"] = rare_raw
    ids, owner, is_pic, vecs = store.matrix() if embedder else ((), None, None, None)
    if len(ids):
        sims = vecs @ embedder.query(q)
        if docs is not None:
            here = np.isin(owner, list(docs))
            is_pic, text = is_pic & here, ~is_pic & here
        else:
            text = ~is_pic
        for name, mask in (("text", text), ("picture", is_pic)):
            n_m = int(mask.sum())
            if not n_m:
                lists[name] = []
                continue
            masked = np.where(mask, sims, -2.0)
            want = min(n_m, max(POOL, POOL * 4) if (name == "text" and DOC_POOL) else POOL)
            if n_m > want:
                cand = np.argpartition(-masked, want)[:want]
                order = cand[np.argsort(-masked[cand])]
            else:
                order = np.argsort(-masked)[:want]
            if name == "text" and DOC_POOL:
                pids = ids[order].tolist()
                dmap = dict(zip(pids, owner[order].tolist()))
                lists[name] = _cap_by_doc(pids, dmap, POOL, DOC_POOL)
            else:
                lists[name] = ids[order].tolist()
    score = {}
    for name, hits in lists.items():
        w = WEIGHT.get(name, 0.0)
        if not w:
            continue
        for rank, pid in enumerate(hits):
            score[pid] = score.get(pid, 0.0) + w / (RRF + rank)
    pg_txt = {}
    if PAGE_RRF and score:
        all_pids = list(score)
        pid_dp = {pid: (did, pg) for pid, did, pg in store.db.execute(f"SELECT id, doc, page FROM passages WHERE id IN ({','.join('?' * len(all_pids))})", all_pids)}
        for name, hits in lists.items():
            if name == "picture":
                continue
            w = WEIGHT.get(name, 0.0)
            if not w:
                continue
            seen_pg = set()
            for rank, pid in enumerate(hits):
                dp = pid_dp.get(pid)
                if dp is not None and dp not in seen_pg:
                    seen_pg.add(dp)
                    pg_txt[dp] = pg_txt.get(dp, 0.0) + w / (RRF + rank)
    if ANCHOR and score:
        score = anchored(store, ts, score)
    if CODE and score:
        score, pg_txt = coded(store, ts, score, pg_txt)
    return score, pg_txt


CLOCK = re.compile(r"\d{1,2}h\d{2}", re.I)  # 12h25 is a time of day, not a code


def codes(ts):
    """The question's codes: terms with a letter and at least two digits that are not an amount with its unit (5mg, 24h)."""
    return [t for t in ts if re.search(r"[^\W\d_]", t) and len(re.findall(r"\d", t)) >= 2 and not UNIT.fullmatch(t) and not CLOCK.fullmatch(t)]


def _shape(code, exact):
    """A pattern for the code itself (exact) or for any code of its shape: the same letters, digit runs of the same lengths, any separator."""
    parts = re.findall(r"\d+|[^\W\d_]+", code)
    body = r"[-./ ]?".join((re.escape(p) if exact or not p.isdigit() else r"\d{%d}" % len(p)) for p in parts)
    return re.compile(r"(?<![^\W_])" + body + r"(?![^\W_])", re.I)


def coded(store, ts, score, pg_txt):
    """Passages that hold a code of the asked code's shape and not the asked code count SPARE, and so do the pages where only such passages were
    found; pages that hold neither keep their score (a statement's next page). Only for codes the library holds."""
    held = lambda t: store.db.execute("SELECT 1 FROM words WHERE words MATCH ? LIMIT 1", ('"' + t.replace('"', '""') + '"',)).fetchone()
    asked = [t for t in codes(ts) if held(t)]
    if not asked:
        return score, pg_txt
    pids = list(score)
    rows = store.db.execute(f"SELECT id, doc, page, text FROM passages WHERE id IN ({','.join('?' * len(pids))})", pids).fetchall()
    exact, shape = [_shape(t, True) for t in asked], [_shape(t, False) for t in asked]
    own, other = set(), {}
    for pid, did, pg, text in rows:
        text = text or ""
        if any(e.search(text) for e in exact):
            own.add((did, pg))
        elif any(s.search(text) for s in shape):
            other[pid] = (did, pg)
    if not other:
        return score, pg_txt
    score = {pid: s * SPARE if pid in other else s for pid, s in score.items()}
    down = set(other.values()) - own
    return score, {dp: s * SPARE if dp in down else s for dp, s in pg_txt.items()}


def ranked(store, embedder, q, docs=None):
    """{passage id: fused score} for one query. docs limits it to these document ids, before the best are picked. Without embedder only the words count.
    A word also finds the longer words that begin with it (exudate: exudates)."""
    return _ranked(store, embedder, q, docs)[0]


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


def search(store, embedder, queries, k=10, read_only=True, doc=None, pictures=False, weights=None):
    """Returns the best pages, best first: [{doc, title, page, path, score, passages: [{id, kind, section, text, box, score}]}].

    With several queries a page scores by its best showing in each, the first query counting double unless `weights` is given. pictures: only pages whose pictures match."""
    queries = [queries] if isinstance(queries, str) else queries
    if doc:
        docs = [doc]
    elif read_only and store.db.execute("SELECT EXISTS(SELECT 1 FROM docs WHERE read = 0)").fetchone()[0]:
        docs = [r[0] for r in store.db.execute("SELECT id FROM docs WHERE read = 1")]
    else:
        docs = None
    pages = {}
    for n, q in enumerate(queries):
        score, pg_txt = _ranked(store, embedder, q, docs)
        if not score:
            continue
        rows = store.db.execute(
            f"SELECT p.id, p.doc, d.title, p.page, p.kind, p.section, p.text, p.box, d.path, d.dated FROM passages p JOIN docs d ON d.id = p.doc "
            f"WHERE p.id IN ({','.join('?' * len(score))})", list(score)).fetchall()
        best = {}
        w = weights[n] if (weights and n < len(weights)) else (1 if n else 2)
        for pid, did, title, page, kind, section, text, box, path, dated in rows:
            if pictures and kind not in ("picture", "figure"):
                continue
            hit = pages.setdefault((did, page), {"doc": did, "title": title, "page": page, "path": path, "dated": dated, "score": 0.0, "found": {}})
            part = hit["found"].setdefault(pid, {"id": pid, "kind": kind, "section": section, "text": text, "box": json.loads(box), "score": 0.0})
            part["score"] = max(part["score"], score[pid])
            if PAGE_RRF and not pictures:
                best[did, page] = max(best.get((did, page), 0.0), pg_txt.get((did, page), 0.0), score[pid])
            else:
                best[did, page] = max(best.get((did, page), 0.0), score[pid])
        for key, s in best.items():
            pages[key]["score"] += s * w
    if DOC_PULL and pages:
        doc_best = {}
        for h in pages.values():
            d = h["doc"]
            if h["score"] > doc_best.get(d, 0.0):
                doc_best[d] = h["score"]
        for h in pages.values():
            h["score"] += DOC_PULL * doc_best[h["doc"]]
    out = sorted(pages.values(), key=lambda h: -h["score"])[:k]
    for h in out:
        h["passages"] = sorted(h.pop("found").values(), key=lambda p: -p["score"])
        if ALIGN_H and h["passages"]:
            top_p = max(p["score"] for p in h["passages"])
            if top_p > 0:
                scale = h["score"] / top_p
                for p in h["passages"]:
                    p["score"] *= scale
    return out


LIST_POOL = 30
LIST_RRF = 30
LIST_MEANING = 1.5
LIST_PICTURES = 3
LIST_FORM = 1.0
LIST_ROW = 0.5
PHRASE = re.compile(r"\b([^\W\d_]{3,})\s+([^\W_])\b")


class _Kept:
    def __init__(self, embedder):
        self.embedder, self.have = embedder, {}

    def query(self, q):
        if q not in self.have:
            self.have[q] = self.embedder.query(q)
        return self.have[q]


def phrases(q):
    """A word and a lone letter or digit after it that name one thing: zone b, form 2, Plan A. A lowercase a or i after a word is an article or a pronoun."""
    return {f"{m[1]} {m[2]}".casefold() for m in PHRASE.finditer(q)
            if m[1].casefold() not in STOP and (m[2] not in ("a", "i"))}


def meaning(store, qv, keys):
    """{(doc, page): best cosine of the question with any passage or picture description of that page}."""
    if qv is None or not keys:
        return {}
    ids, _, _, vecs = store.matrix()
    if not len(ids):
        return {}
    where = " OR ".join("(doc = ? AND page = ?)" for _ in keys)
    rows = store.db.execute(f"SELECT id, doc, page FROM passages WHERE kind != 'card' AND ({where})", [x for key in keys for x in key]).fetchall()
    if not rows:
        return {}
    pid = np.array([r[0] for r in rows], np.int64)
    at = np.searchsorted(ids, pid).clip(0, len(ids) - 1)
    have = ids[at] == pid
    sims = vecs[at[have]] @ np.asarray(qv, np.float32)
    best = {}
    for (_, d, p), s in zip((r for r, h in zip(rows, have) if h), sims.tolist()):
        best[d, p] = max(best.get((d, p), -2.0), s)
    return best


def listed(store, embedder, queries, k=12, read_only=True, pictures=False, photo=False, typed=None):
    """The matching pages the window shows first: the fused search, then its rank and the rank by meaning alone (the question's vector against every
    passage and picture description of a page) fused again, so that a page that answers in other words is not left below pages that repeat the
    question's words; a page that holds a word and letter of the question (zone b) comes before one that only shares the word; with photo, the best
    pages by their pictures join the candidates."""
    kept = _Kept(embedder) if embedder else None
    hits = search(store, kept, queries, k=max(k, LIST_POOL), read_only=read_only, pictures=pictures)
    if photo and not pictures and LIST_PICTURES:
        have = {(h["doc"], h["page"]) for h in hits}
        hits += [h for h in search(store, kept, queries, k=LIST_PICTURES, read_only=read_only, pictures=True) if (h["doc"], h["page"]) not in have]
    if len(hits) < 2:
        return hits[:k]
    keys = [(h["doc"], h["page"]) for h in hits]
    fused = {key: 1.0 / (LIST_RRF + n) for n, key in enumerate(keys)}
    if kept and LIST_MEANING:
        near = {}
        for q in queries:
            for key, s in meaning(store, kept.query(q), keys).items():
                near[key] = max(near.get(key, -2.0), s)
        for n, key in enumerate(sorted(near, key=lambda x: -near[x])):
            fused[key] += LIST_MEANING / (LIST_RRF + n)
    asked = phrases(typed or queries[0])
    if asked or LIST_FORM:
        where = " OR ".join("(doc = ? AND page = ?)" for _ in keys)
        text, rowed, ts, old = {}, set(), terms(queries[0]), outdated(store) if LIST_ROW else {}
        for d, p, t in store.db.execute(f"SELECT doc, page, text FROM passages WHERE {where}", [x for key in keys for x in key]):
            text[d, p] = text.get((d, p), "") + " " + t
            if LIST_ROW and d not in old and (d, p) not in rowed and in_one_row(ts, t):
                rowed.add((d, p))
        for key, t in text.items():
            words = " ".join(re.findall(r"[^\W_]+", t.casefold()))
            if any(re.search(rf"\b{re.escape(a)}\b", words) for a in asked):
                fused[key] += (1 + LIST_MEANING) / LIST_RRF
        for key in rowed:
            fused[key] += LIST_ROW / LIST_RRF
        for key in other_forms(queries[0], text) if LIST_FORM else ():
            fused[key] -= LIST_FORM / LIST_RRF
    order = sorted(range(len(hits)), key=lambda n: -fused[keys[n]])
    return [hits[n] for n in order[:k]]


def in_one_row(ts, text):
    rows = [x for x in text.split("\n") if x.startswith("|")]
    if len(ts) < 2 or len(rows) < 2:
        return False
    title = text[:text.find("|")]
    want = [re.compile(rf"\b{m[1]}\s?{m[2]}\b" if (m := UNIT.fullmatch(t)) else rf"\b{re.escape(stem(t))}", re.I) for t in ts if t.casefold() != "per"]
    return any(all(w.search(f"{title} {rows[0]} {row}") for w in want) and any(w.search(row) for w in want) for row in rows[1:])


def other_forms(q, text):
    ts = [t for t in terms(q) if len(t) > 3 and t.isalpha()]
    typed = {t: re.escape(re.sub(r"(?<=[^\W\d_]{3})(?<!s)s$", "", t)) for t in terms(q)}
    as_typed, by_stem = {}, {}
    for key, words in text.items():
        by_stem[key] = {t for t in ts if re.search(rf"\b{re.escape(stem(t))}", words, re.I)}
        as_typed[key] = {t for t, one in typed.items() if re.search(rf"\b{one}(?:e?s)?\b", words, re.I)}
    if len(set().union(*by_stem.values())) < 2:
        return set()
    whole = set().union(*as_typed.values())
    return {key for key in text if not as_typed[key] and by_stem[key] & whole}
