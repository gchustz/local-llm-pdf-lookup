"""Does the viewer mark the right lines? For every paragraph and table row of a corpus: do the marked lines hold its words and nothing else?

  uv run python tools/eval_places.py --corpus DIR [--show 5] DOMAIN ..."""
import argparse
import collections
import concurrent.futures as cf
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from pdfrag import document, places  # noqa: E402
from pdfrag.evidence import words  # noqa: E402
from pdfrag.reader import Reader  # noqa: E402


def one(pdf):
    pages, status = [], []
    with Reader(pdf) as reader:
        for i in range(reader.info["pages"]):
            raw, state, _ = reader.page(i)
            pages.append(raw)
            status.append(state)
    out = []
    for n, (raw, blocks, state) in enumerate(zip(pages, document.layout(pages), status), 1):
        runs = raw.runs()
        told = {tuple(b): t for b, t in runs}
        for part, _ in places.parts_of(document.page_text(blocks)):
            want = collections.Counter(words(part))
            if not want:
                continue
            boxes = places.find(part, runs)
            have = collections.Counter(w for b in boxes for w in words(told[tuple(b)]))
            same = sum((want & have).values())
            out.append((state, "row" if part.startswith("|") else "text", same / sum(want.values()), same / max(1, sum(have.values())), pdf.stem, n, part, len(places.merged(boxes, part.startswith("|")))))
    return out


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--corpus", required=True, type=pathlib.Path)
    a.add_argument("--show", type=int, default=0)
    a.add_argument("domains", nargs="+")
    a = a.parse_args()
    pdfs = [p for d in a.domains for p in sorted((a.corpus / d).glob("*.pdf"))]
    with cf.ThreadPoolExecutor(4) as pool:
        rows = [r for rs in pool.map(one, pdfs) for r in rs]
    for state in ("text", "ocr"):
        for kind in ("text", "row"):
            rs = [r for r in rows if r[:2] == (state, kind)]
            if not rs:
                continue
            bad = [r for r in rs if r[2] < 0.9 or r[3] < 0.8]
            print(f"{state:5} {kind:5} {len(rs):6} parts  marked {sum(r[2] >= 0.9 for r in rs) / len(rs):.3f}  nothing else {sum(r[3] >= 0.8 for r in rs) / len(rs):.3f}"
                  f"  not found {sum(r[2] == 0 for r in rs) / len(rs):.3f}  boxes {sum(r[7] for r in rs) / len(rs):.2f}")
            for r in bad[::max(1, len(bad) // max(1, a.show))][:a.show]:
                print(f"     {r[4]} p.{r[5]} has {r[2]:.2f} clean {r[3]:.2f} | {r[6][:150]!r}")


if __name__ == "__main__":
    main()
