"""Print the blocks of some pages:  uv run python tools/show_layout.py FILE.pdf PAGE [PAGE ...] [--raw]"""
import pathlib
import sys

import pypdfium2 as pdfium

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "src"))
from pdfrag import document, layout  # noqa: E402

raw = "--raw" in sys.argv
name, *pages = [x for x in sys.argv[1:] if x != "--raw"]
pdf = pdfium.PdfDocument(name)
if raw:
    for n in pages:
        page = pdf[int(n) - 1]
        f = layout.Frame(page)
        for q, segs in layout.segments(page, f).items():
            for s in segs:
                print(q, *(round(v, 1) for v in (s.x0, s.y0, s.x1, s.y1, s.base, s.size)), s.bold, repr(s.text[:90]))
        print(layout.drawings(page, f)[:4])
else:
    done = document.layout([layout.Page(pdf[i]) for i in range(len(pdf))])
    for n in pages:
        print(f"=== page {n}")
        for b in done[int(n) - 1]:
            print(f"[{b.kind}{b.level or ''} {b.size:.1f}{' bold' if b.bold else ''} {tuple(round(v) for v in b.box)}]", b.text[:200])
            for r in b.rows:
                print("     ", "H" if b.header and r is b.rows[0] else " ", r)
