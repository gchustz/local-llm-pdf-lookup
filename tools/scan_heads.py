"""Does the vision model mark the headings of scanned pages when it is asked in other words? Counts true headings found, wrong ones, and the words.

  python tools/scan_heads.py --home DIR --server PATH CLEAN DOMAIN/DOC:PAGES ...      (clean pages: corpus/render.py --clean)"""
import argparse
import collections
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "eval")]
from pdfrag import document, enrich  # noqa: E402
from pdfrag.answer import Chat  # noqa: E402
from pdfrag.reader import Reader  # noqa: E402
from scan_sections import alike  # noqa: E402
from scan_words import words  # noqa: E402

END = " If there is no text on the page, write only: NO TEXT"
WAYS = {
    "as it is": enrich.SCAN_ASK,
    "marks": "Transcribe this page to Markdown, word for word and in reading order. Put each heading on a line of its own that starts with #, ## or ###, by its rank on the page."
             " Write tables as Markdown tables, one row per line. Don't describe pictures, don't correct or add any words." + END,
    "marks, example": "Transcribe this page to Markdown, word for word and in reading order.\n- A heading stands larger, bolder or alone above what it names: write it on a line of its own that starts with # (the page's"
                      " largest headings), ## or ###.\n- Write tables as Markdown tables, one row per line.\n- Don't describe pictures, don't correct or add any words." + END,
}


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--home", type=pathlib.Path, required=True)
    a.add_argument("--server", required=True)
    a.add_argument("clean", type=pathlib.Path)
    a.add_argument("docs", nargs="+")
    a = a.parse_args()
    m, out = a.home / "models/gemma-4-12b-qat", a.home / "out/scan_heads"
    out.mkdir(parents=True, exist_ok=True)
    sums = collections.defaultdict(collections.Counter)
    with Chat(a.server, m / "gemma-4-12b-it-qat-q4_0.gguf", m / "mmproj-gemma-4-12b-it-qat-q4_0.gguf", 16384, log=out / "chat.log") as chat:
        for item in a.docs:
            doc, _, pages = item.partition(":")
            with Reader(a.home / a.clean / f"{doc}.pdf") as true, Reader(a.home / "corpus8" / f"{doc}.pdf") as scan:
                raw = [true.page(i)[0] for i in range(true.info["pages"])]
                want = [words(p) for p in raw]
                blocks = document.layout(raw)
                for p in map(int, pages.split("+")):
                    heads, picture, line = [b.text for b in blocks[p - 1] if b.kind == "heading"], scan.scan(p - 1), ""
                    for k, (name, ask) in enumerate(WAYS.items()):
                        enrich.SCAN_ASK, t = ask, time.time()
                        text, fine = enrich.transcribe(chat, picture, 3500)
                        (out / f"{doc.replace('/', '-')}-{p}-{k}.md").write_text(text, encoding="utf-8")
                        got = [b.text for b in document.from_markdown(text) if b.kind == "heading"]
                        have = collections.Counter(w for w in __import__("re").findall(r"[^\W_]+", text.casefold()))
                        mine = collections.Counter(true=len(heads), found=sum(any(alike(h, g) for g in got) for h in heads), got=len(got), right=sum(any(alike(h, g) for h in heads) for g in got),
                                                   want=want[p - 1].total(), both=(want[p - 1] & have).total(), have=have.total(), seconds=time.time() - t, loops=not fine)
                        sums[name].update(mine)
                        line += f"   {mine['found']}/{mine['true']} of {mine['got']}, {mine['both'] / max(1, mine['want']):.2f}"
                    print(f"{doc} p{p}{line}", flush=True)
    for name, s in sums.items():
        print(f"{name:16} headings found {s['found'] / max(1, s['true']):.2f}, right {s['right'] / max(1, s['got']):.2f}; words found {s['both'] / s['want']:.3f}, right {s['both'] / s['have']:.3f}; {s['seconds']:.0f} s, {s['loops']} loops")


if __name__ == "__main__":
    main()
