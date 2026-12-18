"""Try out when a passage from a scan may stand under a heading from an earlier page (eval/scan_sections.py has the measure).

  python tools/headings.py CLEAN LIBRARIES [RULE] [-v]"""
import collections
import pathlib
import sqlite3
import sys

sys.path[:0] = [str(pathlib.Path(__file__).resolve().parents[1] / d) for d in ("src", "eval")]
from pdfrag import document  # noqa: E402
from scan_sections import judge, truth  # noqa: E402


def page_by_page(pages, rule):
    """[(section, text)] per page. rule: what a page takes over from the one before."""
    out, last = [], []
    for k, p in enumerate(pages):
        own = document.passages([p])[0]
        first = next((i for i, b in enumerate(p) if b.kind == "heading"), None)
        n = len(document.passages([p[:first]])[0]) if first is not None else len(own)  # passages before the first heading
        made = []
        for j, (kind, section, text, _) in enumerate(own):
            if j < n and not section and last and (rule == "leaf" or rule == "first" and j == 0 or rule == "next" and k - last[0] == 1 or rule == "next-first" and j == 0 and k - last[0] == 1):
                section = last[1]
            if kind in ("text", "table"):
                made.append((section, text))
        heads = [b.text for b in p if b.kind == "heading"]
        if heads:
            last = k, heads[-1]
        out.append(made)
    return out


def main():
    clean, libraries = map(pathlib.Path, sys.argv[1:3])
    rules = [a for a in sys.argv[3:] if a != "-v"] or ["all", "leaf", "next", "first", "next-first", "none"]
    sums = {r: collections.Counter() for r in rules}
    for pdf in sorted(clean.glob("*/*.pdf")):
        file = libraries / f"{pdf.parent.name}.db"
        if not file.exists():
            continue
        rows = [r for r in sqlite3.connect(file).execute("SELECT d.path, p.text, p.status FROM pages p JOIN docs d ON d.id = p.doc ORDER BY p.page") if r[0].replace("\\", "/").endswith(f"/{pdf.name}")]
        pages, true, line = [document.from_markdown(t) for _, t, _ in rows], truth(pdf), ""
        for rule in rules:
            made = [[(s, t) for kind, s, t, _ in p if kind in ("text", "table")] for p in document.passages(pages)] if rule == "all" else page_by_page(pages, rule)
            mine = collections.Counter()
            for k, items in enumerate(made):
                if rows[k][2] != "text":
                    for verdict, section, want in judge(true[k], items):
                        mine[verdict] += 1
                        if "-v" in sys.argv and verdict != "right":
                            print(f"    {k + 1:3} {verdict}: {section[-90:]!r}  true: {' > '.join(want)[-90:]!r}")
            sums[rule].update(mine)
            n = max(1, sum(mine.values()))
            line += f"  {rule} " + "/".join(f"{100 * mine[v] // n}" for v in ("right", "none", "wrong"))
        print(f"{pdf.parent.name + '/' + pdf.stem:26}{line}", flush=True)
    for rule, s in sums.items():
        n = max(1, sum(s.values()))
        print(f"{rule:12} {n:4} passages  " + "  ".join(f"{v} {s[v] / n:.2f}" for v in ("right", "none", "wrong")))


if __name__ == "__main__":
    main()
