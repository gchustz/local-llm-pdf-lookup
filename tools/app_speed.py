"""Where does the time go between Enter and the first word, in the app itself but without its window?  python tools/app_speed.py --home HOME LIBRARY OUT QUERIES.json ...

Starts the app (--no-open, so nothing appears on the screen) on a copy of LIBRARY (a folder with library.db), waits until answers are ready, and asks the
questions of each file one after the other as the window does: the search for the list of pages and the question at the same time; an item with "before"
gets the last answer as its history, one with "leave_out" or "use_again" first changes which documents are used in answers. The first question is marked cold. Per question, in seconds from the request: the passages are chosen, the first token
(the prompt is read), the first word, the end; and from the model server's log the tokens of the prompt, those read anew and their time. Standard library only."""
import argparse
import json
import os
import pathlib
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--home", type=pathlib.Path, required=True, help="the folder that holds the models")
    a.add_argument("--server", required=True, help="the llama-server program")
    a.add_argument("library", type=pathlib.Path)
    a.add_argument("out", type=pathlib.Path)
    a.add_argument("queries", nargs="+", type=pathlib.Path)
    a = a.parse_args()
    items = [x for f in a.queries for d in [json.loads(f.read_text(encoding="utf-8"))] for x in (d if isinstance(d, list) else d["queries"])]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        home = pathlib.Path(tmp)
        shutil.copy(a.library / "library.db", home / "library.db")
        env = {**os.environ, "PDFRAG_HOME": str(home), "PDFRAG_MODELS": str((a.home / "models").resolve()), "PDFRAG_LLAMA": str(pathlib.Path(a.server).resolve()),
               "PYTHONPATH": str(pathlib.Path(__file__).resolve().parents[1] / "src")}
        with open(home / "out.txt", "w") as f:
            app = subprocess.Popen([sys.executable, "-m", "pdfrag", "--no-open"], env=env, stdout=f, stderr=subprocess.STDOUT)
        try:
            url = None
            while not url:
                if app.poll() is not None:
                    sys.exit("the app ended: " + (home / "out.txt").read_text(errors="replace")[-600:])
                url = re.search(r"(http://127\.0\.0\.1:\d+)/\?token=([\w-]+)", (home / "out.txt").read_text(errors="replace"))
                time.sleep(0.25)

            def call(path, body=None):
                r = urllib.request.Request(f"{url[1]}{path}?token={url[2]}", None if body is None else json.dumps(body).encode(), {"Content-Type": "application/json"})
                return urllib.request.urlopen(r, timeout=300)
            for _ in range(600):
                if json.loads(call("/api/state").read())["ready"]["answers"]:
                    break
                time.sleep(0.5)
            else:
                sys.exit("answers were not ready after 300 s")
            rows, talk = [], []
            for x in items:
                talk = talk[-3:] if x.get("before") else []
                for read in ("leave_out", "use_again"):  # words of titles that the user takes out of answers, or back, just before the question
                    if x.get(read):
                        docs = [d["id"] for d in json.loads(call("/api/state").read())["docs"] if x[read].casefold() in d["title"].casefold()]
                        call("/api/read", {"ids": docs, "read": read == "use_again"}).read()
                        time.sleep(0.7)
                log = home / "chat.log"
                at, t = log.stat().st_size, time.perf_counter()
                listed = threading.Thread(target=lambda: call("/api/search", {"q": x["query"], "all": not x.get("only_read"), "pictures": False}).read())
                listed.start()
                row, text = {"id": x["id"], "cold": not rows, "follows": bool(talk)}, ""
                for line in call("/api/ask", {"q": x["query"], "all": not x.get("only_read"), "history": talk}):
                    if not line.startswith(b"data: "):
                        continue
                    e, now = json.loads(line[6:]), round(time.perf_counter() - t, 2)
                    if "error" in e:
                        row["error"] = e["error"]
                    for key, name in (("evidence", "chosen"), ("thinking", "token"), ("text", "word"), ("done", "end")):
                        if key in e:
                            row.setdefault(name, now)
                    text += e.get("text") or ""
                    if "evidence" in e:
                        row["evidence"] = [[n, said[:160], kind] for n, said, kind in e["evidence"]]
                    if "done" in e:
                        row["done"] = {k: e["done"].get(k) for k in ("text", "citations", "closest", "searched")}
                listed.join()
                with open(log, "rb") as f:
                    f.seek(at)
                    tail = f.read().decode("utf-8", "replace")
                row["log"] = re.findall(r"^.*(?:prompt eval time|n_tokens = |eval time).*$", tail, re.M)[:12]
                read = re.search(r"prompt eval time\s*=\s*([\d.]+) ms\s*/\s*(\d+) tokens", tail)
                if read:
                    row["read_s"], row["read_tokens"] = round(float(read[1]) / 1000, 2), int(read[2])
                talk.append([x["query"], (row.get("done") or {}).get("text") or text])
                rows.append(row)
                print(*(f"{k} {row.get(k)}" for k in ("id", "cold", "follows", "chosen", "token", "word", "end", "read_tokens", "read_s")), flush=True)
            a.out.write_text(json.dumps(rows, indent=1), encoding="utf-8")
            for k in ("chosen", "token", "word", "end", "read_tokens"):
                v = [r[k] for r in rows if r.get(k) is not None]
                if v:
                    print(f"middle {k}: {statistics.median(v):.2f} of {len(v)}, without the first question {statistics.median(v[1:] or v):.2f}, most {max(v):.2f}")
        finally:
            app.terminate()
            app.wait(30)


if __name__ == "__main__":
    main()
