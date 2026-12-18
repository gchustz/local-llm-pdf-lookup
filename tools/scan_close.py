"""How many words of a hard scan does the vision model read, for different picture sizes and cuts, and what does it cost in graphics memory and time?

  python tools/scan_close.py --home DIR --server PATH CLEAN TOKENS[:ROWSxCOLUMNS],... DOMAIN/DOC:PAGES ...      (clean pages: corpus/render.py --clean)"""
import argparse
import base64
import collections
import io
import pathlib
import re
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from PIL import ImageFilter  # noqa: E402

from pdfrag.answer import Chat  # noqa: E402
from pdfrag.enrich import SCAN_ASK  # noqa: E402
from pdfrag.reader import _Worker  # noqa: E402

words = lambda t: collections.Counter(re.findall(r"[^\W_]+", t.casefold()))


def used():
    return int(subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"], capture_output=True, text=True).stdout.split()[0])


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--home", type=pathlib.Path, required=True)
    a.add_argument("--server", required=True)
    a.add_argument("clean", type=pathlib.Path)
    a.add_argument("ways")
    a.add_argument("docs", nargs="+")
    a = a.parse_args()
    m = a.home / "models/gemma-4-12b-qat"
    out = a.home / "out/scan_close"
    out.mkdir(parents=True, exist_ok=True)
    idle, last, chat = used(), None, None
    for way in a.ways.split(","):
        size, _, cut = way.partition(":")
        soft, cut = cut.endswith("b"), cut.rstrip("b")  # b: the speckle is blurred away first
        rows, cols = map(int, (cut or "1x1").split("x"))
        if size != last:
            if chat:
                chat.close()
                time.sleep(3)
            more = ["--image-max-tokens", size, "-ub", int(size) + 32, "-b", 2048] if int(size) > 280 else []
            chat, last = Chat(a.server, m / "gemma-4-12b-it-qat-q4_0.gguf", m / "mmproj-gemma-4-12b-it-qat-q4_0.gguf", 16384, *more, log=out / f"chat-{size}.log"), size
        for item in a.docs:
            doc, _, pages = item.partition(":")
            scan, true = _Worker(str(a.home / "corpus8" / f"{doc}.pdf"), None), _Worker(str(a.clean / f"{doc}.pdf"), None)
            for p in map(int, pages.split("+")):
                im = scan.render(p - 1, dpi=200)[0]
                im = im.filter(ImageFilter.GaussianBlur(1)) if soft else im
                w, h, text, t = *im.size, [], time.time()
                for c in range(cols):
                    for r in range(rows):
                        over = h // rows // 12 if rows > 1 else 0
                        part = im.crop((w * c // cols, max(0, h * r // rows - over), w * (c + 1) // cols, min(h, h * (r + 1) // rows + over)))
                        buf = io.BytesIO()
                        part.convert("RGB").save(buf, "JPEG", quality=90)
                        text.append(chat.ask([{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()}},
                                                                            {"type": "text", "text": SCAN_ASK}]}], max_tokens=3500))
                want, have = words(" ".join(s.text for ss in true.page(p - 1)[0].by_dir.values() for s in ss)), words("\n".join(text))
                both = sum((want & have).values())
                (out / f"{doc.replace('/', '-')}-{p}-{size}-{rows}x{cols}{'b' * soft}.md").write_text("\n\n=====\n\n".join(text), encoding="utf-8")
                print(f"{way:10} {doc} p{p}  recall {both / max(1, sum(want.values())):.2f}  precision {both / max(1, sum(have.values())):.2f}  {time.time() - t:5.1f} s  {used() - idle} MiB over idle", flush=True)
    chat.close()


if __name__ == "__main__":
    main()
