"""Do passages from scanned pages stand under the right heading? Compares with the same pages before they were scanned (see scan_words.py).

  python eval/scan_sections.py CLEAN LIBRARIES [-v]        LIBRARIES: a folder with DOMAIN.db
For each passage the one on the clean page that shares most words with it tells the true headings. right: its nearest heading is one of them;
none: it has no heading; wrong: it stands under a heading that doesn't belong to it."""
import collections
import difflib
import pathlib
import re
import sqlite3
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from pdfrag import document  # noqa: E402
from pdfrag.reader import Reader  # noqa: E402


def bare(text):
    return "".join(re.findall(r"[^\W_]+", text.casefold()))


def alike(a, b):
    a, b = bare(a), bare(b)
    return bool(a and b) and (a == b or (min(len(a), len(b)) > 8 and (a in b or b in a)) or difflib.SequenceMatcher(None, a, b).ratio() > 0.8)


def truth(pdf):
    """For each page: [(words, headings above it)]"""
    with Reader(pdf) as r:
        pages = document.passages(document.layout([r.page(i)[0] for i in range(r.info["pages"])]))
    return [[(set(re.findall(r"[^\W_]+", t.casefold())), s.split(" > ") if s else []) for kind, s, t, _ in p if kind in ("text", "table")] for p in pages]


def judge(true, made):
    """true: one page of truth(); made: [(section, text)] -> [(verdict, section, true headings)]"""
    out = []
    for section, text in made:
        words = set(re.findall(r"[^\W_]+", text.casefold()))
        best = max(true, key=lambda t: len(t[0] & words), default=None)
        if not best or len(best[0] & words) < 4 or bare(section.split(" > ")[-1]) == bare(text):
            continue  # too little to tell, or a heading that stands alone
        leaf = section.split(" > ")[-1]
        verdict = "none" if not leaf else "right" if any(alike(leaf, t) for t in best[1]) else "wrong"
        out.append((verdict, section, best[1]))
    return out


def main():
    args = [a for a in sys.argv[1:] if a != "-v"]
    clean, libraries = map(pathlib.Path, args)
    total = collections.Counter()
    for pdf in sorted(clean.glob("*/*.pdf")):
        file = libraries / f"{pdf.parent.name}.db"
        if not file.exists():
            continue
        rows = sqlite3.connect(file).execute("SELECT d.path, s.page, s.section, s.text FROM passages s JOIN docs d ON d.id = s.doc JOIN pages p ON p.doc = s.doc AND p.page = s.page"
                                             " WHERE s.kind IN ('text', 'table') AND p.status != 'text' ORDER BY s.id").fetchall()
        made = collections.defaultdict(list)
        for path, page, section, text in rows:
            if path.replace("\\", "/").endswith(f"/{pdf.name}"):
                made[page].append((section, text))
        true, mine = truth(pdf), collections.Counter()
        for page, items in sorted(made.items()):
            for verdict, section, want in judge(true[page - 1], items):
                mine[verdict] += 1
                if "-v" in sys.argv and verdict != "right":
                    print(f"    {page:3} {verdict}: {section[-90:]!r}  true: {' > '.join(want)[-90:]!r}")
        total.update(mine)
        n = max(1, sum(mine.values()))
        print(f"{pdf.parent.name + '/' + pdf.stem:28} {n:4} passages  " + "  ".join(f"{k} {mine[k] / n:.2f}" for k in ("right", "none", "wrong")), flush=True)
    n = max(1, sum(total.values()))
    print(f"{'all':28} {n:4} passages  " + "  ".join(f"{k} {total[k] / n:.2f}" for k in ("right", "none", "wrong")))


if __name__ == "__main__":
    main()
