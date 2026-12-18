"""Compare ways to read scanned pages against the text that was printed on them.

  python tools/eval_ocr.py --home DIR --server PATH --out DIR --engine rapid|qwen|gemma|glm|minicpm DOMAIN/DOC ...

words: share of the printed words that were read.  numbers: the same for words with a digit in them.
rows: table rows whose cells all stand on one line, in order.  extra: words read that were never printed.
"""
import argparse
import base64
import collections
import io
import json
import pathlib
import re
import sys
import time

ROOT = pathlib.Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "src"))
from pdfrag.engine import Engine  # noqa: E402
from pdfrag.reader import Reader, _Worker  # noqa: E402
from pdfrag import document  # noqa: E402

ENGINES = {"qwen": ("qwen3.5-9b-q4", "Transcribe this page to Markdown, exactly as printed and in reading order. Write tables as Markdown tables, one row "
                    "per line. Don't describe pictures, don't correct or add anything."),
           "gemma": ("gemma-4-12b-qat", "Transcribe this page to Markdown, exactly as printed and in reading order. Write tables as Markdown tables, one "
                     "row per line. Don't describe pictures, don't correct or add anything."),
           "glm": ("glm-ocr", "OCR with markdown format."), "minicpm": ("minicpm-ocr-1", "Convert the page to Markdown. Write tables as Markdown tables.")}
tokens = lambda s: re.findall(r"[a-z0-9]+(?:[.,/:-][a-z0-9]+)*", s.casefold().replace("–", "-").replace("—", " ").replace("−", "-").replace("’", "'"))


def printed(domain, doc):
    words, rows = [], []
    for part in sorted((ROOT / "corpus/content" / domain / doc).glob("part-??.json")):
        for b in json.loads(part.read_text(encoding="utf-8"))["blocks"]:
            if b["type"] != "figure":
                words += tokens(" ".join([b["text"], b["title"], *b["items"], *sum(b["rows"], [])]).replace("**", ""))
            rows += [[c for c in r if c.strip()] for r in b["rows"][1:]]
    return collections.Counter(words), rows


def score(engine, domain, doc, text):
    want, rows = printed(domain, doc)
    got = collections.Counter(tokens(text))
    share = lambda keep: sum(min(n, got[w]) for w, n in want.items() if keep(w)) / max(1, sum(n for w, n in want.items() if keep(w)))
    lines = [" ".join(tokens(x)) for x in re.sub(r"<tr[^>]*>", "\n", text.replace("\n", " ") if "<tr" in text else text).split("\n")]
    whole = sum(any(all(" ".join(tokens(c)) in x for c in r) for x in lines) for r in rows)
    extra = sum(max(0, n - want[w]) for w, n in got.items()) / max(1, sum(got.values()))
    print(f"{engine:8} {doc:18} words {share(lambda w: True):.3f}  numbers {share(lambda w: any(c.isdigit() for c in w)):.3f}  "
          f"rows {whole}/{len(rows)}  extra {extra:.3f}", flush=True)


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--home", type=pathlib.Path, required=True)
    a.add_argument("--server", required=True)
    a.add_argument("--out", type=pathlib.Path, required=True)
    a.add_argument("--engine", required=True)
    a.add_argument("docs", nargs="+")
    a = a.parse_args()
    if a.engine == "saved":  # only score transcripts that were made on another computer
        for item in a.docs:
            for f in sorted(a.out.glob(item.split("/")[1] + ".*.md")):
                score(f.name.split(".")[1], *item.split("/"), f.read_text(encoding="utf-8"))
        return
    a.out.mkdir(parents=True, exist_ok=True)
    chat = None
    if a.engine != "rapid":
        folder, prompt = ENGINES[a.engine]
        files = sorted((a.home / "models" / folder).glob("*.gguf"))
        chat = Engine(a.server, next(f for f in files if "mmproj" not in f.name), "-c", 12288, "-np", 1, "-ngl", 99, "--jinja",
                      mmproj=next(f for f in files if "mmproj" in f.name), log=a.out / f"{a.engine}.log")
    for item in a.docs:
        domain, doc = item.split("/")
        path, pages, start = a.home / "corpus" / domain / f"{doc}.pdf", [], time.time()
        if chat is None:
            with Reader(path) as r:
                blocks = document.layout([r.page(i)[0] for i in range(r.info["pages"])])
            pages = [document.page_text(b) for b in blocks]
        else:
            w = _Worker(str(path), None)
            for i in range(w.info["pages"]):
                buf = io.BytesIO()
                image, _ = w.render(i, dpi=150)
                image.save(buf, "JPEG", quality=90)
                body = {"temperature": 0, "max_tokens": 3500, "chat_template_kwargs": {"enable_thinking": False}, "messages": [{"role": "user", "content": [
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()}},
                    {"type": "text", "text": prompt}]}]}
                pages.append(chat.call("/v1/chat/completions", body, timeout=300)["choices"][0]["message"]["content"])
        seconds = (time.time() - start) / len(pages)
        text = "\n\n=== page\n\n".join(pages)
        (a.out / f"{doc}.{a.engine}.md").write_text(text, encoding="utf-8")
        print(f"{a.engine:8} {doc:18} {seconds:.1f} s/page", flush=True)
        if (ROOT / "corpus/content").exists():
            score(a.engine, domain, doc, text)
    if chat:
        chat.close()


if __name__ == "__main__":
    main()
