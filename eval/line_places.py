"""How exactly the stored lines of scanned pages stand where they are printed, measured with Tesseract (a development tool; the app never uses it).

  .venv/bin/python eval/line_places.py LIBRARY.db CORPUS [--worst N] [--only PART]

LIBRARY.db: a library whose documents came from CORPUS (the folder corpus8; only the synthetic corpus). Every stored line of three words or more is
looked up among the lines Tesseract reads on the page; lines that Tesseract did not find, or found in two places, are left out, so the figures cover
about half of all lines. The error is the distance between the middles of the two in line heights: below 0.6 the mark is on the right line.
Needs the program tesseract. On ux6r (v15) 26 % of 2611 lines stood right (2026-12-18); the aim is 90 %, and no table row more than one line off.
"""
import argparse
import collections
import concurrent.futures
import json
import os
import pathlib
import re
import sqlite3
import statistics
import subprocess
import tempfile
import threading

LOCK = threading.Lock()  # pdfium is not thread safe
SCALE = 200 / 72


def words(text):
    return re.findall(r"[^\W_]+", text.lower())


def printed(pdf, page, folder):
    """The lines Tesseract reads: [(x0, y0, x1, y1, words)] in points."""
    import pypdfium2
    image = pathlib.Path(folder) / f"{threading.get_ident()}.png"
    with LOCK:
        doc = pypdfium2.PdfDocument(pdf)
        doc[page - 1].render(scale=SCALE).to_pil().convert("L").save(image)
        doc.close()
    out = subprocess.run(["tesseract", str(image), "-", "--psm", "3", "tsv"], capture_output=True, text=True, encoding="utf-8", check=True, env={**os.environ, "OMP_THREAD_LIMIT": "1"}).stdout  # its own threads would fight those of the other pages
    lines = collections.defaultdict(list)
    for row in out.split("\n")[1:]:
        c = row.split("\t")
        if len(c) > 11 and c[11].strip() and float(c[10]) > 40:
            x, y, w, h = (int(v) / SCALE for v in c[6:10])
            lines[tuple(c[1:5])].append((x, y, x + w, y + h, c[11]))
    return [(min(a[0] for a in v), min(a[1] for a in v), max(a[2] for a in v), max(a[3] for a in v), set(words(" ".join(a[4] for a in v)))) for v in lines.values()]


def margin(run):
    """How many lines off the library says that this line may stand (pdfrag.places.margin)."""
    off = run[5] if len(run) > 5 else 3
    return (0 if off else 3) if isinstance(off, bool) else off


def errors(job, folder):
    title, pdf, page, runs, rows = job
    lines, out = printed(pdf, page, folder), []
    for run in runs:
        have = set(words(run[4]))
        if len(have) < 3:
            continue
        best = sorted(((len(have & line[4]) / len(have), k) for k, line in enumerate(lines)), reverse=True)
        if not best or best[0][0] < 0.7 or (len(best) > 1 and best[1][0] > best[0][0] - 0.25):
            continue
        line = lines[best[0][1]]
        high = max(6, min(16, line[3] - line[1]))
        out.append((title, page, ((run[1] + run[3]) - (line[1] + line[3])) / 2 / high, " ".join(words(run[4])) in rows, run[4], margin(run)))
    return out


def report(name, found):
    off = sorted(abs(f[2]) for f in found)
    share = lambda most: sum(v < most for v in off) / len(off)
    print(f"{name[:46]:46} {len(off):5} lines  right {share(0.6):4.0%}  within one {share(1.6):4.0%}  within three {share(3):4.0%}  middle {statistics.median(off):4.1f}  most {off[-1]:5.1f}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("library", type=pathlib.Path)
    p.add_argument("corpus", type=pathlib.Path)
    p.add_argument("--worst", type=int, default=0, help="also print the N lines furthest off")
    p.add_argument("--only", default="", help="documents whose file name holds this")
    a = p.parse_args()
    files = {f.name: f for f in a.corpus.rglob("*.pdf")}
    db, jobs = sqlite3.connect(f"file:{a.library}?mode=ro", uri=True), []
    for doc, page, runs in db.execute("SELECT doc, page, runs FROM lines").fetchall():
        name = re.split(r"[\\/]", db.execute("SELECT path FROM docs WHERE id = ?", (doc,)).fetchone()[0])[-1]
        if name not in files or a.only not in name:
            continue
        text = "\n".join(t for (t,) in db.execute("SELECT text FROM passages WHERE doc = ? AND page = ?", (doc, page)))
        jobs.append((name, files[name], page, json.loads(runs), {" ".join(words(line)) for line in text.splitlines() if line.lstrip().startswith("|")}))
    with tempfile.TemporaryDirectory() as folder, concurrent.futures.ThreadPoolExecutor(6) as pool:
        found = [f for part in pool.map(lambda j: errors(j, folder), jobs) for f in part]
    if not found:
        raise SystemExit("no line could be compared: is CORPUS the folder the library was made from?")
    for name in sorted({f[0] for f in found}):
        report(name, [f for f in found if f[0] == name])
    report("all", found)
    for name, part in (("table rows", [f for f in found if f[3]]), *((f"said to be {'exact' if not m else f'within {m}'}", [f for f in found if f[5] == m]) for m in (0, 1, 3))):
        if part:
            report(name, part)
    print(f"inside the margin that the library states: {sum(abs(f[2]) < f[5] + 0.6 for f in found) / len(found):.1%}")
    for f in sorted(found, key=lambda f: -abs(f[2]))[:a.worst]:
        print(f"{f[2]:+6.1f} {f[0]} p. {f[1]}: {f[4][:90]}")


if __name__ == "__main__":
    main()
