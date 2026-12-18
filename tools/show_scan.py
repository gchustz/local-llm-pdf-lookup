"""Print the passages of a file as the app would index them:  uv run python tools/show_scan.py FILE.pdf [PAGE ...]"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "src"))
from pdfrag import document  # noqa: E402
from pdfrag.reader import Reader  # noqa: E402

if __name__ == "__main__":
    with Reader(sys.argv[1]) as r:
        got = [r.page(i) for i in range(r.info["pages"])]
    for n, (made, (_, status, note)) in enumerate(zip(document.passages(document.layout([g[0] for g in got])), got), 1):
        if not sys.argv[2:] or str(n) in sys.argv[2:]:
            print(f"=== page {n} {status} {note}")
            for kind, section, text, box in made:
                print(f"--- {kind} ({section}) {[round(v) for v in box]}\n{text}")
