"""Score the layout step against the content that the corpus PDFs were printed from.

  uv run python tools/eval_layout.py --corpus DIR [--show] DOMAIN[/DOC] ...

para: the paragraph comes out whole and in order.  head: a heading is recognised as one.
row: a table row comes out with all its cells apart.  tied: and its table also carries the right header row.
"""
import argparse
import collections
import json
import pathlib
import re
import sys
import time
import tomllib

import pypdfium2 as pdfium

ROOT = pathlib.Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "src"))
from pdfrag import document, layout  # noqa: E402

a = argparse.ArgumentParser()
a.add_argument("--corpus", required=True, type=pathlib.Path)
a.add_argument("--show", type=int, default=0, help="print this many misses of each kind for each document")
a.add_argument("domains", nargs="+")
a = a.parse_args()
norm = lambda s: re.sub(r"[\W_]+", "", s.replace("**", "")).casefold()
domains = {d["id"]: d for d in tomllib.loads((ROOT / "corpus/domains.toml").read_text())["domain"]}
totals, times = collections.defaultdict(list), []
for item in a.domains:
    domain, _, only = item.partition("/")
    for doc in domains[domain]["docs"]:
        pdf = a.corpus / domain / f"{doc['id']}.pdf"
        if (only and doc["id"] != only) or not pdf.exists():
            continue
        t = time.perf_counter()
        with pdfium.PdfDocument(pdf) as d:
            pages = [layout.Page(d[i]) for i in range(len(d))]
            blocks = [b for page in document.layout(pages) for b in page]
        times.append((time.perf_counter() - t) / len(pages))
        if not sum(p.letters for p in pages):
            print(f"{doc['id']:18} no text layer")
            continue
        body = norm("".join(b.text for b in blocks if b.kind != "table"))
        everything = norm("".join(b.text + "".join(map("".join, b.rows)) for b in blocks))
        heads = {norm(b.text) for b in blocks if b.kind == "heading"}
        rows = collections.defaultdict(set)
        for b in blocks:
            for r in b.rows:
                rows[tuple(norm(c) for c in r if norm(c))].add(tuple(norm(c) for c in b.rows[0] if norm(c)) if b.header else ())
        got, miss = collections.defaultdict(list), collections.defaultdict(list)
        for part in sorted((ROOT / "corpus/content" / domain / doc["id"]).glob("part-??.json")):
            for b in json.loads(part.read_text().replace("☒", "[X]").replace("☐", "[ ]"))["blocks"]:
                if b["type"] in ("para", "quote", "aside") and len(b["text"]) > 60:
                    for p in filter(None, b["text"].split("\n")):
                        got["para"].append(norm(p) in body)
                        if not got["para"][-1]:
                            miss["para"].append(("SPLIT " if norm(p)[:30] in everything and norm(p)[-30:] in everything else "LOST ") + p[:110])
                elif b["type"] in ("heading", "subheading"):
                    got["head"].append(norm(b["text"]) in heads)
                    if not got["head"][-1]:
                        miss["head"].append(b["text"])
                elif b["type"] == "table":
                    head = tuple(norm(c) for c in b["rows"][0] if norm(c))
                    for r in b["rows"][1:]:
                        key = tuple(norm(c) for c in r if norm(c))
                        got["row"].append(key in rows)
                        got["tied"].append(head in rows.get(key, ()))
                        if not got["tied"][-1]:
                            miss["tied" if got["row"][-1] else "row"].append(" | ".join(r)[:130])
        print(f"{doc['id']:18} {doc['look']:12}" + "  ".join(f"{k} {sum(v)}/{len(v)}" for k, v in got.items()) + f"  {times[-1] * 1000:.0f} ms/page")
        for k, v in got.items():
            totals[k] += v
        for k, v in miss.items():
            for x in v[:a.show]:
                print("    ", k, "|", x)
print("TOTAL", "  ".join(f"{k} {sum(v) / len(v):.3f} ({len(v)})" for k, v in totals.items()), f" {sum(times) / len(times) * 1000:.0f} ms/page")
