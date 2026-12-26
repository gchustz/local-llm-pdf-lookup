"""Ingest domains, enrich them, and answer query batches with the full system. Writes one JSON file per batch for the graders.

  python tools/ask_batch.py --home DIR --db FILE --server PATH --chat NAME [--ingest] [--enrich] --out DIR DOMAIN[:BATCH] ...
"""
import argparse
import csv
import os
import json
import pathlib
import re
import statistics
import subprocess
import sys
import threading
import time

import psutil

ROOT = pathlib.Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "src"))
from pdfrag import answer as qa, packs, plain, profiles, search  # noqa: E402
from pdfrag.engine import Embedder, Ocr  # noqa: E402
from pdfrag.enrich import enrich, ocr_pictures, ocr_scans  # noqa: E402
from pdfrag.ingest import ingest  # noqa: E402
from pdfrag.reader import Readers  # noqa: E402
from pdfrag.store import Store  # noqa: E402

CHATS = {"qwen": ("qwen3.5-9b-q4", "Qwen3.5"), "gemma": ("gemma-4-12b-qat", "gemma"), "gemma-31b": ("gemma-4-31b-qat", "gemma"),
         "gpt-oss-20b": ("gpt-oss-20b-mxfp4", "gpt-oss"), "gpt-oss-120b": ("gpt-oss-120b-mxfp4", "gpt-oss"),
         "qwen4": ("qwen4-35b-a3b", "Qwen4"), "mimo": ("mimo-9b-q5", "MiMo"),
         "gemma-iq4": ("gemma-4-12b-iq4xs", "gemma"), "gemma-q3": ("gemma-4-12b-q3km", "gemma"),
         "granite": ("granite-4.2-8b-q5", "granite"), "ministral": ("ministral-3-14b-iq4", "Ministral"), "glm": ("glm-4.6v-flash-q4", "GLM")}


class Vram(threading.Thread):
    """Samples this PC's total GPU memory: the rise over the start is what the app uses, as long as no other program changes its share.
    ours_peak: the largest share of our own llama-server processes alone, from Windows' counters per process (0 elsewhere)."""

    def __init__(self):
        super().__init__(daemon=True)
        self.start_mb = self.peak = self.read()
        self.ours_peak = 0
        self.start()
        if os.name == "nt":
            threading.Thread(target=self.ours, daemon=True).start()

    def ours(self):
        me = psutil.Process()
        while True:
            try:
                pids = {c.pid for c in me.children(recursive=True) if "llama" in c.name().lower()}
                out = subprocess.run(["typeperf", r"\GPU Process Memory(*)\Dedicated Usage", "-sc", "1"], capture_output=True, text=True, timeout=30).stdout
                rows = list(csv.reader(line for line in out.splitlines() if line.startswith('"')))
                if pids and len(rows) >= 2:
                    used = sum(float(v) for h, v in zip(rows[0][1:], rows[1][1:])
                               if v.strip() and int((re.search(r"pid_(\d+)", h) or [0, 0])[1]) in pids)
                    self.ours_peak = max(self.ours_peak, round(used / 2**20))
            except (OSError, ValueError, subprocess.TimeoutExpired, psutil.Error):
                pass
            time.sleep(1)

    @staticmethod
    def read():
        try:
            return int(subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                                      capture_output=True, text=True, timeout=10).stdout.split()[0])
        except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
            return 0

    def run(self):
        while True:
            self.peak = max(self.peak, self.read())
            time.sleep(0.5)


def chat_files(home, name):
    folder = home / "models" / CHATS[name][0]
    files = sorted(folder.glob("*.gguf"))
    return next(f for f in files if "mmproj" not in f.name), next((f for f in files if "mmproj" in f.name), None)


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--home", required=True, type=pathlib.Path)
    a.add_argument("--db", required=True, help="library file; {domain} in it is replaced")
    a.add_argument("--server", required=True)
    a.add_argument("--chat", default="qwen", choices=CHATS)
    a.add_argument("--ctx", type=int, default=16384)
    a.add_argument("--corpus", default="corpus", help="folder in the home folder with the PDFs to ingest")
    a.add_argument("--args", default="", help="more llama-server options, with commas for spaces: -ncmoe,30")
    a.add_argument("--ingest", action="store_true")
    a.add_argument("--enrich", action="store_true")
    a.add_argument("--think", action="store_true")
    a.add_argument("--warm", type=float, default=0.0, help="sampling temperature for answers (default 0.0, greedy)")
    a.add_argument("--level", default="", help="a level of the model's profile (profiles.json), as the app chooses it on a fuller card: light")
    a.add_argument("--limit", type=int, default=0)
    a.add_argument("--only", default="", help="only the questions with these endings: 08,13")
    a.add_argument("--out", required=True, type=pathlib.Path)
    a.add_argument("--pack", default="generic", help="domain pack name (default: generic)")
    a.add_argument("domains", nargs="+")
    a.add_argument("--set", action="append", default=[], metavar="NAME=NUMBER", help="another setting of plain.py or search.py: PASSAGES=30, ANCHOR=0")
    a.add_argument("--today", default="2026-12-19", help="the date the writer is told, the same for every run so that pairs compare (d1's date)")
    a = a.parse_args()
    os.environ.setdefault("PDFRAG_TODAY", a.today)
    pack = packs.load(a.pack)
    for name, value in (x.split("=") for x in a.set):
        mod = search if hasattr(search, name) else plain
        assert isinstance(getattr(mod, name), (int, float)), name
        setattr(mod, name, type(getattr(mod, name))(value))
    vram = Vram()
    a.out.mkdir(parents=True, exist_ok=True)
    with Embedder(a.server, a.home / "models/embeddinggemma-2", "-ngl", 99) as emb:
        if a.ingest:
            for d in a.domains:
                store = Store(a.db.format(domain=d.split(":")[0]))
                for pdf in sorted((a.home / a.corpus / d.split(":")[0]).glob("*.pdf")):
                    t = time.time()
                    print(f"{pdf.stem:18} {ingest(store, emb, pdf, pack=pack)} {time.time() - t:.1f} s", flush=True)
        if a.enrich:
            ocr_dir = a.home / "models" / profiles.default("ocr")
            if ocr_dir.exists():
                pending = []
                for d in a.domains:
                    store = Store(a.db.format(domain=d.split(":")[0]))
                    docs = store.db.execute(
                        "SELECT DISTINCT d.id, d.title FROM docs d "
                        "WHERE d.status = 'done' AND d.enriched = 0 AND ("
                        "EXISTS (SELECT 1 FROM pages p WHERE p.doc = d.id AND p.close = 1) OR "
                        "EXISTS (SELECT 1 FROM passages ps WHERE ps.doc = d.id AND ps.kind = 'picture')"
                        ") ORDER BY d.id"
                    ).fetchall()
                    if docs:
                        pending.append((store, docs))
                if pending:
                    with Ocr(a.server, ocr_dir, log=a.out / "ocr.log") as ocr:
                        for store, docs in pending:
                            for doc, title in docs:
                                t = time.time()
                                ocr_scans(store, ocr, doc)
                                ocr_pictures(store, ocr, doc)
                                print(f"ocr {title[:55]:55} {time.time() - t:.1f} s", flush=True)
        model, mmproj = chat_files(a.home, a.chat)
        prof = profiles.of("chat", pathlib.Path(model).parent.name)
        describer = profiles.describer(prof)
        if a.enrich and describer:
            desc_folder = a.home / "models" / describer
            desc_files = sorted(desc_folder.glob("*.gguf"))
            desc_model = next(f for f in desc_files if "mmproj" not in f.name)
            desc_mmproj = next((f for f in desc_files if "mmproj" in f.name), None)
            with qa.Chat(a.server, desc_model, desc_mmproj, min(a.ctx, 16384), log=a.out / "describer.log") as desc_chat:
                for d in a.domains:
                    store = Store(a.db.format(domain=d.split(":")[0]))
                    for doc, title in store.db.execute("SELECT id, title FROM docs WHERE status = 'done' AND enriched = 0").fetchall():
                        t = time.time()
                        enrich(store, emb, desc_chat, doc, pack=pack)
                        print(f"enriched {title[:50]:50} {time.time() - t:.1f} s", flush=True)
        level = profiles.named(prof, a.level, a.ctx) if a.level else {"ctx": a.ctx, "picture_args": None}
        with qa.Chat(a.server, model, mmproj, level["ctx"], *filter(None, a.args.split(",")), think=a.think, pictures=level["picture_args"], *level.get("args", ()),
                     log=a.out / "chat.log") as chat:
            if a.warm:
                orig_stream = chat.stream
                chat.stream = lambda messages, max_tokens=1400, warm=a.warm, _s=orig_stream: _s(messages, max_tokens=max_tokens, warm=warm)
            for d in (a.domains if a.enrich and not describer else []):
                store = Store(a.db.format(domain=d.split(":")[0]))
                for doc, title in store.db.execute("SELECT id, title FROM docs WHERE status = 'done' AND enriched = 0").fetchall():
                    t = time.time()
                    enrich(store, emb, chat, doc, pack=pack)
                    print(f"enriched {title[:50]:50} {time.time() - t:.1f} s", flush=True)
            for item in a.domains:
                domain, _, batch = item.partition(":")
                store = Store(a.db.format(domain=domain))
                paths = dict(store.db.execute("SELECT id, path FROM docs"))
                titles = dict(store.db.execute("SELECT id, title FROM docs"))
                names = {i: pathlib.Path(p).stem for i, p in paths.items()}
                readers = Readers(2)

                def crop(doc, page, box, most=1000, paths=paths, readers=readers):  # as the app cuts out a picture
                    return readers.use(paths[doc], lambda r: r.crop(page - 1, box, False, most)[0])
                batch = batch or "tune-1"
                qs = json.loads((ROOT / "eval/queries" / domain / f"{batch}.json").read_text(encoding="utf-8"))["queries"]
                out = []
                qs = [q for q in qs if not a.only or q["id"].rsplit("-", 1)[1] in a.only.split(",")]
                for q in qs[:a.limit or None]:
                    history = []
                    for turn in q["before"] + [q["query"]]:
                        t, first_hit, first_word, thought, tools, hits, raw, unchecked = time.perf_counter(), None, None, None, [], [], None, None
                        for e in plain.answer(store, emb, chat, turn, history, trace=True, pack=pack, crop=crop):
                            now = time.perf_counter() - t
                            if "hits" in e:
                                first_hit, hits = now, e["hits"]
                            elif "thinking" in e:
                                thought = thought or now
                            elif "text" in e:
                                first_word = first_word or now
                            elif "prompt" in e:
                                tools.append(["prompt", e["prompt"]])
                            elif "raw" in e:
                                raw = e["raw"]
                            elif "unchecked" in e:
                                unchecked = e["unchecked"]
                            elif "evidence" in e:
                                tools.append(["evidence", e["evidence"]])
                            elif "searches" in e:
                                tools.append(["whole", [names[d] for d in e["whole"]]])
                            elif "done" in e:
                                done, total = e["done"], now
                        history.append((turn, done["text"]))
                    cites = {n: {"doc": names[c["doc"]], "title": titles[c["doc"]], **{k: c.get(k) for k in ("dated", "page", "quotes", "pictures")}} for n, c in done["citations"].items()}
                    texts = {n: store.db.execute("SELECT text FROM pages WHERE doc = ? AND page = ?", (c["doc"], c["page"])).fetchone()[0][:9000]
                             for n, c in done["citations"].items()}
                    out.append({"id": q["id"], "query": q["query"], "before": q["before"], "answer": done["text"], "raw": raw, "unchecked": unchecked, "steps": done.get("steps"), "citations": cites,
                                "cited_pages": texts, "unknown": done["unknown"], "tools": tools,
                                "sources": [[names[d], titles[d], p, store.db.execute("SELECT text FROM pages WHERE doc = ? AND page = ?", (d, p)).fetchone()[0][:9000]]
                                            for d, p in done["seen"]],
                                "top": [[names[h["doc"]], h["page"]] for h in hits[:8]], "pages_read": len(done["seen"]),
                                "seconds": {"results": round(first_hit, 3), "first_word": round(first_word or total, 2), "total": round(total, 2)}})
                    print(f"{q['id']:22} {total:5.1f} s  {len(tools) - 1} tools  {q['query'][:60]!r} -> {re.sub(chr(10), ' ', done['text'])[:110]!r}", flush=True)
                meta = {"chat": a.chat, "ctx": level["ctx"], "level": a.level, "warm": a.warm, "set": a.set, "answers": out}
                if a.pack != "generic":
                    meta["pack"] = a.pack
                (a.out / f"{domain}-{batch}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
                readers.close()
                for k in ("results", "first_word", "total"):
                    v = sorted(x["seconds"][k] for x in out)
                    print(f"  {domain} {k}: p50 {statistics.median(v):.2f} s  p95 {v[int(len(v) * .95)]:.2f} s")
                print(f"  VRAM over idle: {vram.peak - vram.start_mb} MiB peak" + (f", our servers alone: {vram.ours_peak} MiB peak" if vram.ours_peak else ""), flush=True)


if __name__ == "__main__":
    main()
