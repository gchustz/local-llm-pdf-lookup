"""Score (question, passage) pairs with a reranker served by llama-server, for eval/rank_lab.py.

  python eval/rerank_run.py --server LLAMA_SERVER --model RERANKER.gguf jobs.json scores.json [--ngl 99]

jobs.json: [{"key": ..., "query": ..., "items": [[id, text], ...]}, ...]; scores.json: {key: {id: score}}. Done keys are kept, so a stopped run goes on.
"""
import argparse
import json
import pathlib
import subprocess
import time
import urllib.request


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--server", required=True)
    a.add_argument("--model", required=True)
    a.add_argument("--ngl", default="0")
    a.add_argument("--port", default="8092")
    a.add_argument("--chars", type=int, default=1200)
    a.add_argument("jobs", type=pathlib.Path)
    a.add_argument("out", type=pathlib.Path)
    a = a.parse_args()
    jobs = json.loads(a.jobs.read_text())
    done = json.loads(a.out.read_text()) if a.out.exists() else {}
    srv = subprocess.Popen([a.server, "-m", a.model, "--reranking", "--host", "127.0.0.1", "--port", a.port, "-ngl", a.ngl, "-np", "8", "-c", "32768",
                            "-b", "4096", "-ub", "4096"], stdout=open(str(a.out) + ".server.log", "w"), stderr=subprocess.STDOUT)
    try:
        for _ in range(300):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{a.port}/health", timeout=2)
                break
            except Exception:
                time.sleep(1)
        t, n = time.time(), 0
        for j in jobs:
            if j["key"] in done:
                continue
            items = [(i, x[:a.chars]) for i, x in j["items"] if x.strip()]
            req = urllib.request.Request(f"http://127.0.0.1:{a.port}/v1/rerank", json.dumps({"query": j["query"], "documents": [x for _, x in items]}).encode(),
                                         {"Content-Type": "application/json"})
            r = json.load(urllib.request.urlopen(req, timeout=900))
            done[j["key"]] = {str(items[x["index"]][0]): x["relevance_score"] for x in r["results"]}
            n += 1
            if n % 20 == 0:
                a.out.write_text(json.dumps(done))
                print(f"{n} questions, {time.time() - t:.0f} s", flush=True)
        a.out.write_text(json.dumps(done))
        print(f"done: {n} questions in {time.time() - t:.0f} s", flush=True)
    finally:
        srv.terminate()


if __name__ == "__main__":
    main()
