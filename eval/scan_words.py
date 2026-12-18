"""How many of the words on scanned pages does the fast text recognition get? Needs the pages as they were before they were scanned.

  python corpus/render.py DOMAIN --clean --fonts FONTS --out CLEAN      (for each domain)
  python eval/scan_words.py CORPUS CLEAN [DOMAIN/DOC ...]
  python eval/scan_words.py CORPUS CLEAN --libraries DIR         the text in finished libraries DIR/DOMAIN.db, after the second, closer reading
Prints for each document the share of the true words that were found (recall) and of the found words that are true (precision)."""
import collections
import pathlib
import re
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from pdfrag.ingest import needs_close_reading  # noqa: E402
from pdfrag.reader import Reader  # noqa: E402


def words(page):
    return collections.Counter(re.findall(r"[^\W_]+", " ".join(s.text for ss in page.by_dir.values() for s in ss).casefold()))


def finished(folder, clean):
    """The same measure for the text that a library holds in the end."""
    import sqlite3
    count = lambda t: collections.Counter(re.findall(r"[^\W_]+", t.casefold()))
    total = collections.Counter()
    for pdf in sorted(clean.glob("*/*.pdf")):
        file = folder / f"{pdf.parent.name}.db"
        if not file.exists():
            continue
        rows = [r for r in sqlite3.connect(file).execute("SELECT d.path, p.page, p.text, p.note, p.status FROM pages p JOIN docs d ON d.id = p.doc ORDER BY p.page")
                if r[0].replace("\\", "/").endswith(f"/{pdf.name}") and r[4] != "text"]
        mine, weak = collections.Counter(), []
        with Reader(pdf) as true:
            for _, page, text, note, _ in rows:
                want, have = words(true.page(page - 1)[0]), count(text)
                both = sum((want & have).values())
                mine.update(pages=1, want=sum(want.values()), have=sum(have.values()), both=both, close=note == "read closely")
                if sum(want.values()) and both < 0.9 * sum(want.values()):
                    weak.append(f"{page}:{100 * both // sum(want.values())}{'c' if note == 'read closely' else ''}")
        total.update(mine)
        print(f"{pdf.parent.name + '/' + pdf.stem:28} {mine['pages']:3} pages  recall {mine['both'] / max(1, mine['want']):.3f}  precision {mine['both'] / max(1, mine['have']):.3f}"
              f"  read closely {mine['close']:3}   under 90 %: {' '.join(weak)}", flush=True)
    print(f"{'all':28} {total['pages']:3} pages  recall {total['both'] / max(1, total['want']):.3f}  precision {total['both'] / max(1, total['have']):.3f}")


def main():
    args = sys.argv[1:]
    if "--libraries" in args:
        return finished(pathlib.Path(args[args.index("--libraries") + 1]), pathlib.Path(args[1]))
    corpus, clean, only = pathlib.Path(args[0]), pathlib.Path(args[1]), args[2:]
    total = collections.Counter()
    for pdf in sorted(clean.glob("*/*.pdf")):
        name = f"{pdf.parent.name}/{pdf.stem}"
        if only and name not in only:
            continue
        mine, start, weak = collections.Counter(), time.time(), []
        with Reader(pdf) as true, Reader(corpus / f"{name}.pdf") as seen:
            for i in range(seen.info["pages"]):
                got, status, _ = seen.page(i)
                if status == "text":
                    continue
                want, have = words(true.page(i)[0]), words(got)
                both = sum((want & have).values())
                close = needs_close_reading(got, status)
                mine.update(pages=1, want=sum(want.values()), have=sum(have.values()), both=both, close=close)
                if sum(want.values()) and both < 0.9 * sum(want.values()):
                    weak.append(f"{i + 1}:{100 * both // sum(want.values())}{'c' if close else ''}")
        total.update(mine)
        print(f"{name:28} {mine['pages']:3} pages  recall {mine['both'] / max(1, mine['want']):.3f}  precision {mine['both'] / max(1, mine['have']):.3f}"
              f"  close {mine['close']:3}  {(time.time() - start) / max(1, mine['pages']):.1f} s a page   under 90 %: {' '.join(weak)}", flush=True)
    print(f"{'all':28} {total['pages']:3} pages  recall {total['both'] / max(1, total['want']):.3f}  precision {total['both'] / max(1, total['have']):.3f}  close {total['close']}")


if __name__ == "__main__":
    main()
