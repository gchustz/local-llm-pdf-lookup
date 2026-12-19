"""Compare the stored text of scanned corpus documents against the original corpus content JSONs.

  python eval/scan_truth.py AFTER_DIR [--before BEFORE_DIR] [--content corpus/content] [--only PART] [--pages]
  python eval/scan_truth.py AFTER.db [--before BEFORE.db] [--domain DOMAIN] [--content corpus/content]

For every scanned document (any document with at least one page whose status != 'text'), reports:
  words            total stored word tokens on scanned pages
  bad              word tokens not present in the document's original corpus/content/<domain>/<stem>/*.json
  bad_dig          the subset of `bad` tokens containing at least one digit
  miss%            share of original printed word occurrences lacking from the stored library text

Any change to how pages are read (OCR, scan cleanup, resolution, picture prompts) must be checked on the PC
card against a baseline before going to dev by running this tool across every scanned corpus document.
"""
import argparse
import collections
import json
import pathlib
import re
import sqlite3

_TAG_OR_MD = re.compile(r"<[^>]+>|[*_#|]")
_WORD = re.compile(r"[\w$.,'\u2019-]+")
_STRIP = ".,'\u2019-"
_SKIP_KEYS = frozenset({"type", "facts", "id", "style", "kind", "role", "svg", "file", "image"})


def _strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v)


def _printed_strings(obj):
    """Extract only printed text values from corpus/content part JSONs (excluding schema/type/fact-id fields)."""
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if k in _SKIP_KEYS:
                continue
            yield from _printed_strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _printed_strings(v)


def _words(text):
    out = []
    for raw in _WORD.findall(_TAG_OR_MD.sub(" ", text or "")):
        w = raw.strip(_STRIP).lower()
        if w:
            out.append(w)
    return out


def _original_texts(content_root, domain, stem):
    """Return (vocab_set, printed_word_counter) from corpus/content/<domain>/<stem>/*.json."""
    folder = content_root / domain / stem
    if not folder.is_dir():
        return set(), collections.Counter()
    vocab = set()
    printed = collections.Counter()
    for p in sorted(folder.glob("*.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        for s in _strings(data):
            vocab.update(_words(s))
        blocks = data.get("blocks") if isinstance(data, dict) else data
        if blocks is not None:
            for s in _printed_strings(blocks):
                printed.update(_words(s))
    return vocab, printed


def _read_scanned_docs(db_path):
    """Return {stem: {page: text}} for every document that has at least one scanned page (status != 'text')."""
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    scanned = collections.defaultdict(dict)
    for path, page, status, text in con.execute(
        "SELECT d.path, p.page, p.status, p.text FROM pages p JOIN docs d ON d.id = p.doc ORDER BY d.id, p.page"
    ).fetchall():
        if status == "text":
            continue
        stem = pathlib.PurePosixPath(path.replace("\\", "/")).stem
        scanned[stem][page] = text or ""
    con.close()
    return dict(scanned)


def _score(text, vocab, printed):
    ws = _words(text)
    bad = [w for w in ws if w not in vocab]
    bad_d = [w for w in bad if any(c.isdigit() for c in w)]
    have = collections.Counter(ws)
    orig_n = sum(printed.values())
    miss = sum((printed - have).values()) if orig_n else 0
    return len(ws), len(bad), len(bad_d), miss, orig_n


def _pairs(after_path, before_path, domain_override):
    if after_path.is_file():
        dom = domain_override or after_path.stem.split("-")[0]
        return [(dom, after_path, before_path if (before_path and before_path.is_file()) else None)]
    out = []
    for db in sorted(after_path.glob("*.db")):
        dom = db.stem
        b = (before_path / db.name) if (before_path and before_path.is_dir() and (before_path / db.name).exists()) else None
        out.append((dom, db, b))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("after", type=pathlib.Path, help="Library .db or folder of DOMAIN.db files to check")
    ap.add_argument("--before", type=pathlib.Path, default=None, help="Baseline .db or folder of DOMAIN.db files")
    ap.add_argument("--domain", default="", help="Domain name when comparing single .db files")
    ap.add_argument("--content", type=pathlib.Path, default=pathlib.Path("corpus/content"), help="Path to corpus/content")
    ap.add_argument("--only", default="", help="Filter documents whose domain/stem contains this substring")
    ap.add_argument("--pages", action="store_true", help="Also print per-page counts where before and after differ")
    args = ap.parse_args()

    tot_b = [0, 0, 0, 0, 0]
    tot_a = [0, 0, 0, 0, 0]
    have_before = args.before is not None
    if have_before:
        print(f"{'document':28} {'before (w / bad / dig / miss%)':>30}  {'after  (w / bad / dig / miss%)':>30}  {'delta bad/dig/miss':>19}")
    else:
        print(f"{'document':28} {'words':>7} {'bad':>6} {'bad%':>6} {'bad_dig':>8} {'miss':>6} {'miss%':>7}")

    for domain, after_db, before_db in _pairs(args.after, args.before, args.domain):
        a_docs = _read_scanned_docs(after_db)
        b_docs = _read_scanned_docs(before_db) if before_db else {}
        for stem in sorted(set(a_docs) | set(b_docs)):
            label = f"{domain}/{stem}"
            if args.only and args.only not in label:
                continue
            vocab, printed = _original_texts(args.content, domain, stem)
            if not vocab:
                continue
            a_text = "\n".join(a_docs.get(stem, {}).values())
            aw, ab, ad, am, ao = _score(a_text, vocab, printed)
            for i, v in enumerate((aw, ab, ad, am, ao)):
                tot_a[i] += v
            if have_before:
                b_text = "\n".join(b_docs.get(stem, {}).values())
                bw, bb, bd, bm, bo = _score(b_text, vocab, printed)
                for i, v in enumerate((bw, bb, bd, bm, bo)):
                    tot_b[i] += v
                print(
                    f"{label:28} {bw:5d} / {bb:4d} / {bd:3d} / {bm/max(1,bo):5.1%}    "
                    f"{aw:5d} / {ab:4d} / {ad:3d} / {am/max(1,ao):5.1%}    "
                    f"{ab - bb:+5d} / {ad - bd:+4d} / {am - bm:+5d}"
                )
                if args.pages:
                    for pg in sorted(set(a_docs.get(stem, {})) | set(b_docs.get(stem, {}))):
                        bt = b_docs.get(stem, {}).get(pg, "")
                        at = a_docs.get(stem, {}).get(pg, "")
                        if bt != at:
                            pb = _score(bt, vocab, collections.Counter())
                            pa = _score(at, vocab, collections.Counter())
                            if pb[:3] != pa[:3]:
                                print(f"    p.{pg:2d}: before {pb[0]}/{pb[1]}/{pb[2]} -> after {pa[0]}/{pa[1]}/{pa[2]} (delta {pa[1]-pb[1]:+d}/{pa[2]-pb[2]:+d})")
            else:
                print(f"{label:28} {aw:7d} {ab:6d} {ab/max(1,aw):6.1%} {ad:8d} {am:6d} {am/max(1,ao):6.1%}")

    if have_before:
        print("-" * 114)
        print(
            f"{'ALL SCANNED':28} {tot_b[0]:5d} / {tot_b[1]:4d} / {tot_b[2]:3d} / {tot_b[3]/max(1,tot_b[4]):5.1%}    "
            f"{tot_a[0]:5d} / {tot_a[1]:4d} / {tot_a[2]:3d} / {tot_a[3]/max(1,tot_a[4]):5.1%}    "
            f"{tot_a[1] - tot_b[1]:+5d} / {tot_a[2] - tot_b[2]:+4d} / {tot_a[3] - tot_b[3]:+5d}"
        )
    else:
        print("-" * 74)
        print(f"{'ALL SCANNED':28} {tot_a[0]:7d} {tot_a[1]:6d} {tot_a[1]/max(1,tot_a[0]):6.1%} {tot_a[2]:8d} {tot_a[3]:6d} {tot_a[3]/max(1,tot_a[4]):6.1%}")


if __name__ == "__main__":
    main()
