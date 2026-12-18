"""Measure how faithfully the library stores text and picture descriptions compared with the synthetic corpus truth.

  uv run python tools/eval_ingest.py --libraries DIR --corpus CORPUS8 --clean CLEAN [--domain DOM ...] [--failures] [--json OUT.json]

Compares every domain's stored SQLite library against the synthetic truth:
  - Number accuracy (every number in the truth, found exactly or not) — all pages, text pages, and scanned pages.
  - Date accuracy (dates and years in the truth, found exactly or not) — all pages and scanned pages.
  - Word error rate (WER) and word recall/precision on scanned pages (exact pre-scan clean PDF vs stored page text).
  - Picture fidelity: for every figure fact in truth.json (labels, prices, times, numbers, objects) and every
    figure's visible labels (items in corpus/content), whether they appear in the stored figure descriptions.
"""
import argparse
import collections
import difflib
import json
import pathlib
import re
import sqlite3
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import pypdfium2 as pdfium  # noqa: E402
from pdfrag import document, layout  # noqa: E402

DOMAINS = (
    "academic", "education", "finance", "government", "historical",
    "home", "legal", "medical", "technical", "ttrpg", "visual",
)

FRACTIONS = {"¼": " 1/4", "½": " 1/2", "¾": " 3/4", "⅓": " 1/3", "⅔": " 2/3", "⅛": " 1/8", "⅜": " 3/8", "⅝": " 5/8", "⅞": " 7/8"}

MONTHS = (
    "january|february|march|april|may|june|july|august|september|october|november|december|"
    "jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec"
)
DATE_PATTERNS = [
    re.compile(r"\b\d{4}-\d{2}-\d{2}\b"),
    re.compile(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b"),
    re.compile(rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{MONTHS})\.?(?:\s*,?\s*(?:'?\d{{2}}|\d{{4}}))?\b", re.I),
    re.compile(rf"\b(?:{MONTHS})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?(?:\s*,\s*(?:'?\d{{2}}|\d{{4}}))?\b", re.I),
    re.compile(rf"\b(?:{MONTHS})\.?\s+(?:1[89]\d\d|20\d\d)\b", re.I),
    re.compile(r"\b(?:1[89]\d\d|20\d\d)\b"),
]

# Numbers: decimals, comma-grouped numbers, ratios/times/dates/ranges with digits, fractions.
NUM_RE = re.compile(r"\d+(?:,\d{3})*(?:[./:-]\d+(?:,\d{3})*)*")

NUMBER_WORDS = {
    "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
    "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10", "eleven": "11",
    "twelve": "12", "thirteen": "13", "fourteen": "14", "fifteen": "15", "sixteen": "16",
    "seventeen": "17", "eighteen": "18", "nineteen": "19", "twenty": "20",
}

CLOCK_PHRASES = [
    (re.compile(r"\bten past four\b", re.I), ["4:10", "04:10", "ten past four", "four ten"]),
    (re.compile(r"\bquarter past (\w+)\b", re.I), None),
    (re.compile(r"\bhalf past (\w+)\b", re.I), None),
]

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "been", "being", "between", "both", "but", "by",
    "can", "caption", "captions", "clear", "clearly", "contains", "description", "diagram", "doc",
    "document", "drawing", "each", "engraving", "explicitly", "fig", "figure", "for", "from",
    "gives", "has", "have", "her", "here", "his", "illustration", "image", "in", "includes",
    "into", "is", "it", "its", "label", "labelled", "labeled", "labels", "list", "lists", "map",
    "mark", "marked", "marks", "no", "not", "note", "of", "on", "one", "only", "or", "out",
    "page", "panel", "photo", "photograph", "photographed", "picture", "places", "plan", "plots",
    "printed", "read", "reading", "reads", "same", "says", "she", "show", "showing", "shown",
    "shows", "sketch", "some", "text", "that", "the", "their", "them", "there", "these", "they",
    "this", "to", "two", "under", "up", "visible", "was", "were", "what", "when", "where",
    "which", "while", "with", "without", "written", "anywhere", "appears", "appears", "never",
    "otherwise", "instead", "first", "second", "third", "also", "just", "over", "more", "than",
}


def norm_text(text):
    """Normalize typography so fair matches aren't penalized by curly quotes or dashes."""
    if not text:
        return ""
    for k, v in FRACTIONS.items():
        text = text.replace(k, v)
    text = text.replace("\u2013", "-").replace("\u2014", " ").replace("\u2212", "-")
    text = text.replace("\u2018", "'").replace("\u2019", "'").replace("\u201c", '"').replace("\u201d", '"')
    text = text.replace("\u00a0", " ").replace("\u00b7", " ").replace("\u2022", " ")
    return text


def norm_num(token):
    """Normalize thousands commas (18,500 -> 18500) while keeping decimals/slashes/colons exact."""
    return re.sub(r"(?<=\d),(?=\d{3}\b)", "", token)


def extract_numbers(text):
    text = norm_text(text)
    return collections.Counter(norm_num(m.group(0)) for m in NUM_RE.finditer(text))


def extract_dates(text):
    """Extract non-overlapping date expressions and 4-digit years, normalized."""
    text = norm_text(text)
    used = [False] * len(text)
    found = []
    for pat in DATE_PATTERNS:
        for m in pat.finditer(text):
            s, e = m.span()
            if any(used[s:e]):
                continue
            for i in range(s, e):
                used[i] = True
            tok = re.sub(r"\s+", " ", m.group(0).strip().rstrip(".")).casefold()
            # Normalize abbreviated month names gently: keep exact day/month/year
            found.append(tok)
    return collections.Counter(found)


def word_tokens(text):
    return re.findall(r"[^\W_]+", norm_text(text).casefold())


def levenshtein_words(ref, hyp):
    """Exact word-level Levenshtein edit distance (O(min(n,m)) memory)."""
    if not ref:
        return len(hyp)
    if not hyp:
        return len(ref)
    if len(ref) < len(hyp):
        ref, hyp = hyp, ref
    prev = list(range(len(hyp) + 1))
    for i, rw in enumerate(ref, 1):
        curr = [i] + [0] * len(hyp)
        for j, hw in enumerate(hyp, 1):
            cost = 0 if rw == hw else 1
            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
        prev = curr
    return prev[-1]


def counter_recall(want, got):
    total = sum(want.values())
    if total == 0:
        return 0, 0, []
    hit = sum(min(n, got[k]) for k, n in want.items())
    missed = []
    for k, n in want.items():
        short = n - got[k]
        if short > 0:
            missed.extend([k] * short)
    return hit, total, missed


def date_found(date_str, stored_norm_lower, stored_dates):
    if stored_dates[date_str] > 0:
        return True
    if date_str in stored_norm_lower:
        return True
    # Allow "14 feb 1921" <-> "14 february 1921" or comma difference ("may 10, 1926" vs "10 may 1926")
    parts = re.findall(r"[a-z]+|\d+", date_str)
    if len(parts) >= 2:
        # Check same numeric parts + month prefix nearby within 30 chars
        nums = [p for p in parts if p.isdigit()]
        words = [p[:3] for p in parts if p.isalpha()]
        if nums and words:
            for m in re.finditer(re.escape(nums[-1]), stored_norm_lower):
                window = stored_norm_lower[max(0, m.start() - 35):m.end() + 35]
                if all(re.search(rf"\b{re.escape(n)}\b", window) for n in nums) and all(w in window for w in words):
                    return True
    return False


def clean_pdf_pages(pdf_path):
    """Return list of true page texts from a clean pre-scan PDF (furniture stripped via document.layout)."""
    pdf = pdfium.PdfDocument(pdf_path)
    pages = [layout.Page(pdf[i]) for i in range(len(pdf))]
    blocks = document.layout(pages)
    return [document.page_text(b) for b in blocks]


def content_doc_text(content_dir, domain, doc_id):
    """Return (non_figure_text, figure_blocks) from corpus/content/DOMAIN/DOC."""
    doc_dir = content_dir / domain / doc_id
    if not doc_dir.exists():
        return "", []
    parts = []
    figs = []
    for p in sorted(doc_dir.glob("part-??.json")):
        data = json.loads(p.read_text(encoding="utf-8"))
        for b in data.get("blocks", []):
            if b.get("type") == "figure":
                figs.append(b)
            else:
                bits = [b.get("title", ""), b.get("text", ""), *(b.get("items") or [])]
                for row in b.get("rows") or []:
                    bits.extend(row)
                parts.append(" ".join(x for x in bits if x).replace("**", ""))
    return "\n".join(parts), figs


def eval_label_in_text(label, desc_norm_lower, desc_nums, desc_words):
    """Check whether a visible figure label (item) appears in the stored figure description."""
    ln = norm_text(label).casefold().strip()
    if not ln:
        return True
    if ln in desc_norm_lower:
        return True
    # Check exact numbers in the label + content tokens
    l_nums = extract_numbers(ln)
    if l_nums and not all(desc_nums[k] >= v for k, v in l_nums.items()):
        return False
    l_words = [w for w in re.findall(r"[^\W_]+", ln) if len(w) >= 2 and not w.isdigit()]
    if not l_words:
        return bool(l_nums) or (ln in desc_norm_lower)
    hits = sum(1 for w in l_words if w in desc_words or (len(w) >= 4 and w[:4] in desc_norm_lower))
    return hits / len(l_words) >= 0.75


def extract_fact_checks(statement, fig_block=None):
    """From a figure fact statement, extract concrete checks: quoted labels, numbers/prices/times/dates, key visual terms."""
    st = norm_text(statement)
    # 1. Quoted strings ('...' or "..."), ignoring apostrophes inside words (Pieter's, clerk's) or short years ('22)
    qpat = r"(?<!\w)'([^']{2,}(?:'(?:[a-z]+|\d{2})[^']*)*)'(?!\w)|\"([^\"]{2,})\""
    quoted = [(a or b).strip() for a, b in re.findall(qpat, st)]
    # 2. Numbers/dates/prices/times (including explicit clock phrases)
    nums = list(extract_numbers(st).keys())
    clock_alts = []
    st_no_clock = st
    for pat, alts in CLOCK_PHRASES:
        if pat.search(st) and alts:
            clock_alts.append(alts)
            st_no_clock = pat.sub(" ", st_no_clock)
    # 3. Also check spelled-out counts/numbers when the fact specifically states a count or number (e.g. "seven fingers", "thirteen")
    spelled_nums = []
    for w, d in NUMBER_WORDS.items():
        if w in ("one", "two", "zero"):
            continue
        if re.search(rf"\b{w}\b", st_no_clock, re.I):
            spelled_nums.append((w, d))
    # 4. Key visual / object / place content words (outside quoted strings so not double-counted)
    unquoted = re.sub(qpat, " ", st_no_clock)
    words = [w for w in re.findall(r"[a-z]{3,}", unquoted.casefold()) if w not in STOPWORDS and w not in NUMBER_WORDS]
    # Deduplicate preserving order
    seen, key_words = set(), []
    for w in words:
        if w not in seen:
            seen.add(w)
            key_words.append(w)
    # Also note matching items from the content figure block (only if this block has a single fact or item overlaps statement)
    block_items = []
    if fig_block:
        for it in fig_block.get("items") or []:
            it_n = norm_text(it).strip()
            if len(it_n) >= 2:
                block_items.append(it_n)
    return {"quoted": quoted, "nums": nums, "clock_alts": clock_alts, "spelled_nums": spelled_nums, "words": key_words, "block_items": block_items}


def score_figure_fact(statement, desc_text, fig_block=None):
    """Score one ground-truth figure fact against stored figure description(s) on its page(s)."""
    checks = extract_fact_checks(statement, fig_block)
    if not desc_text.strip():
        return {"has_fig": False, "exact_hit": 0, "exact_total": len(checks["quoted"]) + len(checks["nums"]) + len(checks["clock_alts"]) + len(checks["spelled_nums"]),
                "term_recall": 0.0, "passed": False, "missing": ["<no figure passage on page>"]}
    dn = norm_text(desc_text).casefold()
    d_nums = extract_numbers(desc_text)
    d_words = set(re.findall(r"[^\W_]+", dn))

    missing = []
    exact_hit, exact_total = 0, 0
    for q in checks["quoted"]:
        exact_total += 1
        if eval_label_in_text(q, dn, d_nums, d_words):
            exact_hit += 1
        else:
            missing.append(f"label:{q!r}")
    for n in checks["nums"]:
        # Avoid penalizing figure numbers like "Fig. 5-1", "Figure 9-1", "page 6", "panel 4"
        if re.search(rf"\b(?:fig\.?|figure|panel|page|plate)\s*{re.escape(n)}\b", norm_text(statement), re.I):
            continue
        exact_total += 1
        if d_nums[n] > 0 or n in dn:
            exact_hit += 1
        else:
            missing.append(f"num:{n}")
    for alts in checks["clock_alts"]:
        exact_total += 1
        if any(a in dn for a in alts):
            exact_hit += 1
        else:
            missing.append(f"time:{alts[0]}")
    for w, d in checks["spelled_nums"]:
        exact_total += 1
        if w in d_words or d_nums[d] > 0:
            exact_hit += 1
        else:
            missing.append(f"count:{w}/{d}")

    word_hits = 0
    missed_words = []
    for w in checks["words"]:
        stem = w[:5] if len(w) >= 6 else w
        if w in d_words or (len(stem) >= 4 and stem in dn):
            word_hits += 1
        else:
            missed_words.append(w)
    term_recall = word_hits / len(checks["words"]) if checks["words"] else 1.0
    if term_recall < 0.55 and missed_words:
        missing.append("terms:" + ",".join(missed_words[:6]))

    exact_ok = (exact_hit == exact_total) if exact_total else True
    passed = exact_ok and (term_recall >= 0.55 if checks["words"] else True)
    return {
        "has_fig": True,
        "exact_hit": exact_hit,
        "exact_total": exact_total,
        "term_recall": term_recall,
        "passed": passed,
        "missing": missing,
    }


def find_db(lib_dir, domain):
    for cand in (lib_dir / f"{domain}.db", lib_dir / f"{domain}-v12.db"):
        if cand.exists():
            return cand
    matches = sorted(lib_dir.glob(f"{domain}*.db"))
    return matches[0] if matches else None


def invented_words(hyp_text, ref_text):
    """Count >=4-letter alpha words in hyp_text not seen in ref_text (even allowing 1-2 char OCR slips)."""
    hw = re.findall(r"[a-z]{4,}", hyp_text.casefold())
    if not hw:
        return 0, 0
    rw = set(re.findall(r"[a-z]{4,}", ref_text.casefold()))
    inv = sum(1 for w in hw if w not in rw and not any(
        abs(len(w) - len(r)) <= 2 and difflib.SequenceMatcher(None, w, r).ratio() >= 0.78 for r in rw
    ))
    return inv, len(hw)


def eval_domain(domain, lib_dir, corpus_dir, clean_dir, content_dir):
    db_path = find_db(lib_dir, domain)
    if db_path is None:
        raise FileNotFoundError(f"No DB found for {domain} in {lib_dir}")
    con = sqlite3.connect(db_path)
    docs = {pathlib.PureWindowsPath(p).stem: (did, p, title) for did, p, title in con.execute("SELECT id, path, title FROM docs")}

    # --- 1. Scanned pages: WER, word recall/precision, per-page numbers & dates ---
    scan_pages = 0
    scan_close = 0
    scan_edits = 0
    scan_ref_words = 0
    scan_bow_hit = 0
    scan_bow_want = 0
    scan_bow_have = 0
    scan_num_hit = 0
    scan_num_tot = 0
    scan_date_hit = 0
    scan_date_tot = 0
    scan_inv_hit = 0
    scan_inv_tot = 0
    scan_failures = []
    scanned_docs = set()

    clean_dom = clean_dir / domain
    if clean_dom.exists():
        for clean_pdf in sorted(clean_dom.glob("*.pdf")):
            stem = clean_pdf.stem
            if stem not in docs:
                continue
            scanned_docs.add(stem)
            did = docs[stem][0]
            true_pages = clean_pdf_pages(clean_pdf)
            rows = con.execute("SELECT page, status, note, text FROM pages WHERE doc = ? ORDER BY page", (did,)).fetchall()
            for pg, status, note, stored in rows:
                if status == "text" or pg > len(true_pages):
                    continue
                ref_text = true_pages[pg - 1]
                ref_w = word_tokens(ref_text)
                hyp_w = word_tokens(stored)
                if not ref_w:
                    continue
                edits = levenshtein_words(ref_w, hyp_w)
                wer = edits / len(ref_w)
                rw_c, hw_c = collections.Counter(ref_w), collections.Counter(hyp_w)
                both = sum((rw_c & hw_c).values())

                want_n, got_n = extract_numbers(ref_text), extract_numbers(stored)
                nh, nt, nmiss = counter_recall(want_n, got_n)

                want_d, got_d = extract_dates(ref_text), extract_dates(stored)
                stored_nl = norm_text(stored).casefold()
                dh, dt, dmiss = 0, 0, []
                for d_str, cnt in want_d.items():
                    dt += cnt
                    if date_found(d_str, stored_nl, got_d):
                        dh += cnt
                    else:
                        dmiss.append(d_str)

                scan_pages += 1
                if note == "read closely":
                    scan_close += 1
                scan_edits += edits
                scan_ref_words += len(ref_w)
                scan_bow_hit += both
                scan_bow_want += len(ref_w)
                scan_bow_have += len(hyp_w)
                inv_h, inv_t = invented_words(stored, ref_text)
                scan_inv_hit += inv_h
                scan_inv_tot += inv_t
                scan_num_hit += nh
                scan_num_tot += nt
                scan_date_hit += dh
                scan_date_tot += dt
                if wer > 0.12 or nmiss or dmiss:
                    scan_failures.append({
                        "doc": stem, "page": pg, "note": note, "wer": round(wer, 3),
                        "num_hit": nh, "num_tot": nt, "missed_nums": nmiss[:10],
                        "missed_dates": dmiss[:6],
                    })

    # --- 2. All documents (text + scanned): numbers & dates vs corpus/content ---
    doc_num_hit, doc_num_tot = 0, 0
    doc_date_hit, doc_date_tot = 0, 0
    text_num_hit, text_num_tot = 0, 0
    text_date_hit, text_date_tot = 0, 0
    doc_num_failures = []
    all_fig_blocks = {}  # doc_id -> list of figure blocks
    fact_to_figblock = {}

    for stem, (did, _, _) in sorted(docs.items()):
        true_doc, figs = content_doc_text(content_dir, domain, stem)
        all_fig_blocks[stem] = figs
        for fb in figs:
            for fid in fb.get("facts") or []:
                fact_to_figblock[fid] = fb
        if not true_doc.strip():
            continue
        stored_pages = [r[0] for r in con.execute("SELECT text FROM pages WHERE doc = ? ORDER BY page", (did,)).fetchall()]
        stored_doc = "\n".join(stored_pages)
        # Also include figure passages when checking visual/comic docs where text is inside panels
        if stem in ("comic", "comic-silent"):
            fig_texts = [r[0] for r in con.execute("SELECT text FROM passages WHERE doc = ? AND kind = 'figure'", (did,)).fetchall()]
            stored_doc = stored_doc + "\n" + "\n".join(fig_texts)

        want_n, got_n = extract_numbers(true_doc), extract_numbers(stored_doc)
        nh, nt, nmiss = counter_recall(want_n, got_n)
        want_d, got_d = extract_dates(true_doc), extract_dates(stored_doc)
        stored_nl = norm_text(stored_doc).casefold()
        dh, dt, dmiss = 0, 0, []
        for d_str, cnt in want_d.items():
            dt += cnt
            if date_found(d_str, stored_nl, got_d):
                dh += cnt
            else:
                dmiss.append(d_str)

        doc_num_hit += nh
        doc_num_tot += nt
        doc_date_hit += dh
        doc_date_tot += dt
        if stem not in scanned_docs:
            text_num_hit += nh
            text_num_tot += nt
            text_date_hit += dh
            text_date_tot += dt
        if nmiss or dmiss:
            doc_num_failures.append({
                "doc": stem, "scanned": stem in scanned_docs,
                "num_acc": round(nh / max(1, nt), 3), "missed_nums": nmiss[:12], "missed_dates": dmiss[:6],
            })

    # --- 3. Pictures: figure facts in truth.json + figure block items ---
    truth = json.loads((corpus_dir / domain / "truth.json").read_text(encoding="utf-8"))
    fig_facts_total = 0
    fig_facts_detected = 0
    fig_facts_passed = 0
    fig_exact_hit = 0
    fig_exact_tot = 0
    fig_term_sum = 0.0
    fig_failures = []

    for fid, info in sorted(truth.items()):
        if info.get("where") != "figure":
            continue
        fig_facts_total += 1
        stem = info["doc"]
        did = docs[stem][0] if stem in docs else None
        pages = info["pages"]
        descs = []
        if did is not None:
            for pg in pages:
                rows = con.execute("SELECT text FROM passages WHERE doc = ? AND page = ? AND kind = 'figure'", (did, pg)).fetchall()
                descs.extend(r[0] for r in rows)
        desc_text = "\n".join(descs)
        res = score_figure_fact(info["statement"], desc_text, fact_to_figblock.get(fid))
        if res["has_fig"]:
            fig_facts_detected += 1
        if res["passed"]:
            fig_facts_passed += 1
        fig_exact_hit += res["exact_hit"]
        fig_exact_tot += res["exact_total"]
        fig_term_sum += res["term_recall"]
        if not res["passed"]:
            fig_failures.append({
                "fact_id": fid, "doc": stem, "pages": pages,
                "has_fig": res["has_fig"],
                "exact": f"{res['exact_hit']}/{res['exact_total']}",
                "term_recall": round(res["term_recall"], 2),
                "missing": res["missing"],
                "statement": info["statement"],
            })

    # Visible figure items (all non-trivial labels across all figure blocks in the domain)
    item_hit, item_tot = 0, 0
    for stem, figs in sorted(all_fig_blocks.items()):
        if stem not in docs:
            continue
        did = docs[stem][0]
        # Gather all figure passages per page and doc-wide fallback
        by_page = collections.defaultdict(list)
        all_descs = []
        for pg, txt in con.execute("SELECT page, text FROM passages WHERE doc = ? AND kind = 'figure'", (did,)).fetchall():
            by_page[pg].append(txt)
            all_descs.append(txt)
        doc_desc = "\n".join(all_descs)
        for fb in figs:
            items = [it for it in (fb.get("items") or []) if len(norm_text(it).strip()) >= 2]
            if not items:
                continue
            # Restrict to exact page(s) when this figure block carries truth facts
            pages = sorted({p for fid in (fb.get("facts") or []) if fid in truth for p in truth[fid]["pages"]})
            scope_text = "\n".join(t for pg in pages for t in by_page[pg]) if pages else doc_desc
            dn = norm_text(scope_text).casefold()
            d_nums = extract_numbers(scope_text)
            d_words = set(re.findall(r"[^\W_]+", dn))
            for it in items:
                item_tot += 1
                if eval_label_in_text(it, dn, d_nums, d_words):
                    item_hit += 1

    con.close()
    return {
        "domain": domain,
        "all_num_hit": doc_num_hit, "all_num_tot": doc_num_tot,
        "all_date_hit": doc_date_hit, "all_date_tot": doc_date_tot,
        "text_num_hit": text_num_hit, "text_num_tot": text_num_tot,
        "text_date_hit": text_date_hit, "text_date_tot": text_date_tot,
        "scan_pages": scan_pages, "scan_close": scan_close,
        "scan_edits": scan_edits, "scan_ref_words": scan_ref_words,
        "scan_bow_hit": scan_bow_hit, "scan_bow_want": scan_bow_want, "scan_bow_have": scan_bow_have,
        "scan_num_hit": scan_num_hit, "scan_num_tot": scan_num_tot,
        "scan_date_hit": scan_date_hit, "scan_date_tot": scan_date_tot,
        "scan_inv_hit": scan_inv_hit, "scan_inv_tot": scan_inv_tot,
        "fig_facts_total": fig_facts_total,
        "fig_facts_detected": fig_facts_detected,
        "fig_facts_passed": fig_facts_passed,
        "fig_exact_hit": fig_exact_hit, "fig_exact_tot": fig_exact_tot,
        "fig_term_sum": fig_term_sum,
        "fig_item_hit": item_hit, "fig_item_tot": item_tot,
        "scan_failures": sorted(scan_failures, key=lambda x: (-x["wer"], -(x["num_tot"] - x["num_hit"]))),
        "doc_num_failures": doc_num_failures,
        "fig_failures": fig_failures,
    }


def pct(a, b):
    return f"{100.0 * a / b:5.1f}%" if b else "   -  "


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--libraries", type=pathlib.Path, required=True, help="Directory with DOMAIN.db files")
    ap.add_argument("--corpus", type=pathlib.Path, required=True, help="Directory with DOMAIN/truth.json (corpus8)")
    ap.add_argument("--clean", type=pathlib.Path, required=True, help="Directory with pre-scan clean PDFs (DOMAIN/DOC.pdf)")
    ap.add_argument("--content", type=pathlib.Path, default=ROOT / "corpus/content", help="Directory with corpus/content JSONs")
    ap.add_argument("--domain", nargs="*", help="Subset of domains to evaluate")
    ap.add_argument("--failures", "-v", action="store_true", help="Print detailed failure breakdowns")
    ap.add_argument("--json", type=pathlib.Path, help="Write full JSON report to PATH")
    args = ap.parse_args()

    domains = args.domain or list(DOMAINS)
    results = [eval_domain(d, args.libraries, args.corpus, args.clean, args.content) for d in domains]

    hdr = (f"{'domain':12} {'num_all':>7} {'date_all':>8} | {'scan_pg':>7} {'WER':>6} {'sc_num':>7} {'sc_dt':>6} {'sc_inv':>6} | "
           f"{'fig_det':>7} {'fig_ex':>7} {'fig_ok':>7} {'fig_lbl':>7}")
    print(hdr)
    print("-" * len(hdr))
    tot = collections.Counter()
    for r in results:
        for k in ("all_num_hit", "all_num_tot", "all_date_hit", "all_date_tot",
                  "text_num_hit", "text_num_tot", "text_date_hit", "text_date_tot",
                  "scan_pages", "scan_close", "scan_edits", "scan_ref_words",
                  "scan_bow_hit", "scan_bow_want", "scan_bow_have",
                  "scan_num_hit", "scan_num_tot", "scan_date_hit", "scan_date_tot",
                  "scan_inv_hit", "scan_inv_tot",
                  "fig_facts_total", "fig_facts_detected", "fig_facts_passed",
                  "fig_exact_hit", "fig_exact_tot", "fig_item_hit", "fig_item_tot"):
            tot[k] += r[k]
        wer_s = f"{100.0 * r['scan_edits'] / r['scan_ref_words']:5.1f}%" if r["scan_ref_words"] else "   -  "
        print(f"{r['domain']:12} {pct(r['all_num_hit'], r['all_num_tot']):>7} {pct(r['all_date_hit'], r['all_date_tot']):>8} | "
              f"{r['scan_pages']:7d} {wer_s:>6} {pct(r['scan_num_hit'], r['scan_num_tot']):>7} {pct(r['scan_date_hit'], r['scan_date_tot']):>6} {pct(r['scan_inv_hit'], r['scan_inv_tot']):>6} | "
              f"{r['fig_facts_detected']:3d}/{r['fig_facts_total']:<3d} {pct(r['fig_exact_hit'], r['fig_exact_tot']):>7} "
              f"{pct(r['fig_facts_passed'], r['fig_facts_total']):>7} {pct(r['fig_item_hit'], r['fig_item_tot']):>7}")
    print("-" * len(hdr))
    wer_tot = f"{100.0 * tot['scan_edits'] / tot['scan_ref_words']:5.1f}%" if tot["scan_ref_words"] else "   -  "
    print(f"{'TOTAL':12} {pct(tot['all_num_hit'], tot['all_num_tot']):>7} {pct(tot['all_date_hit'], tot['all_date_tot']):>8} | "
          f"{tot['scan_pages']:7d} {wer_tot:>6} {pct(tot['scan_num_hit'], tot['scan_num_tot']):>7} {pct(tot['scan_date_hit'], tot['scan_date_tot']):>6} {pct(tot['scan_inv_hit'], tot['scan_inv_tot']):>6} | "
          f"{tot['fig_facts_detected']:3d}/{tot['fig_facts_total']:<3d} {pct(tot['fig_exact_hit'], tot['fig_exact_tot']):>7} "
          f"{pct(tot['fig_facts_passed'], tot['fig_facts_total']):>7} {pct(tot['fig_item_hit'], tot['fig_item_tot']):>7}")

    print()
    print(f"Text-layer docs: numbers {tot['text_num_hit']}/{tot['text_num_tot']} ({pct(tot['text_num_hit'], tot['text_num_tot']).strip()}), "
          f"dates {tot['text_date_hit']}/{tot['text_date_tot']} ({pct(tot['text_date_hit'], tot['text_date_tot']).strip()})")
    if tot["scan_pages"]:
        print(f"Scanned pages ({tot['scan_pages']}, {tot['scan_close']} read closely): "
              f"WER {wer_tot.strip()}, word recall {pct(tot['scan_bow_hit'], tot['scan_bow_want']).strip()}, "
              f"word precision {pct(tot['scan_bow_hit'], tot['scan_bow_have']).strip()}, "
              f"invented {tot['scan_inv_hit']}/{tot['scan_inv_tot']} ({pct(tot['scan_inv_hit'], tot['scan_inv_tot']).strip()}), "
              f"numbers {tot['scan_num_hit']}/{tot['scan_num_tot']} ({pct(tot['scan_num_hit'], tot['scan_num_tot']).strip()}), "
              f"dates {tot['scan_date_hit']}/{tot['scan_date_tot']} ({pct(tot['scan_date_hit'], tot['scan_date_tot']).strip()})")
    print(f"Pictures: {tot['fig_facts_detected']}/{tot['fig_facts_total']} facts have a figure on page, "
          f"exact labels/numbers/times {tot['fig_exact_hit']}/{tot['fig_exact_tot']} ({pct(tot['fig_exact_hit'], tot['fig_exact_tot']).strip()}), "
          f"facts passed {tot['fig_facts_passed']}/{tot['fig_facts_total']} ({pct(tot['fig_facts_passed'], tot['fig_facts_total']).strip()}), "
          f"visible items {tot['fig_item_hit']}/{tot['fig_item_tot']} ({pct(tot['fig_item_hit'], tot['fig_item_tot']).strip()})")

    if args.failures:
        print("\n=== WORST SCANNED PAGES (WER > 12% or missed numbers/dates) ===")
        for r in results:
            if not r["scan_failures"]:
                continue
            print(f"\n[{r['domain']}]")
            for f in r["scan_failures"][:10]:
                print(f"  {f['doc']} p.{f['page']} ({f['note'] or 'fast'}): WER={100*f['wer']:.1f}% nums={f['num_hit']}/{f['num_tot']} "
                      f"miss_n={f['missed_nums']} miss_d={f['missed_dates']}")
        print("\n=== TEXT-LAYER DOC NUMBER/DATE MISSES ===")
        for r in results:
            for f in r["doc_num_failures"]:
                if not f["scanned"] and f["num_acc"] < 0.99:
                    print(f"  {r['domain']}/{f['doc']}: num_acc={100*f['num_acc']:.1f}% miss_n={f['missed_nums']} miss_d={f['missed_dates']}")
        print("\n=== FAILED PICTURE FACTS ===")
        for r in results:
            if not r["fig_failures"]:
                continue
            print(f"\n[{r['domain']}] ({len(r['fig_failures'])} failed)")
            for f in r["fig_failures"]:
                print(f"  {f['fact_id']} ({f['doc']} p.{f['pages']}): exact={f['exact']} terms={f['term_recall']} missing={f['missing']}")

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps({"domains": results, "total": dict(tot)}, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
