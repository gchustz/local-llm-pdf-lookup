"""Measure a chat model in llama-server: speed, memory and tool calls. Standard library only, so it runs on the test PC.

  python bench_chat.py --server PATH --models DIR --ctx 16384 NAME=FILE[:extra args] ...
"""
import argparse
import json
import pathlib
import platform
import secrets
import statistics
import subprocess
import threading
import time
import urllib.error
import urllib.request

PORT, KEY = 8931, secrets.token_hex(16)
WINDOWS = platform.system() == "Windows"
FILLER = ("The pump housing on line {n} was opened on day {n} and the seal was found worn along its outer edge. "
          "The fitter noted a gap of {n} hundredths and replaced spring {n} before closing the cover. ")
TOOLS = [{"type": "function", "function": {"name": n, "description": d, "parameters": {
    "type": "object", "properties": p, "required": r}}} for n, d, p, r in [
    ("search", "Search the user's documents. Returns passages with document id and page.",
     {"query": {"type": "string"}, "doc": {"type": "string", "description": "limit to one document id"}}, ["query"]),
    ("open_page", "Read one page of a document.",
     {"doc": {"type": "string"}, "page": {"type": "integer"}}, ["doc", "page"]),
    ("get_table", "Get a table as rows.", {"table_id": {"type": "string"}}, ["table_id"]),
    ("library_overview", "List the documents in the library with a short summary of each.", {}, []),
]]
CALLS = [  # question, acceptable tools, text that must be in the arguments
    ("torque spec rear caliper bolt", {"search"}, "caliper"),
    ("what does error E17 mean", {"search"}, "E17"),
    ("open page 12 of truck-brakes", {"open_page"}, "12"),
    ("show me table lathe-t4", {"get_table"}, "lathe-t4"),
    ("what's in my library?", {"library_overview"}, ""),
    ("can they keep my deposit for carpet wear", {"search"}, "deposit"),
    ("which docs do i have about brakes", {"search", "library_overview"}, ""),
    ("that recipe w the blue pot", {"search"}, "blue"),
    ("compare the oil change intervals in the two compressor manuals", {"search", "library_overview"}, ""),
    ("read p. 3 of the lease", {"open_page", "search", "library_overview"}, ""),
]
SYSTEM = "You answer questions from the user's own PDF library. Always use a tool before answering. Be brief."


def post(path, body, timeout=300):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", json.dumps(body).encode(),
                                 {"Content-Type": "application/json", "Authorization": f"Bearer {KEY}"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def gpu_used():
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10).stdout
        return int(out.split()[0])
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return None


def process_memory(pid):
    """Dedicated GPU MiB on Windows (nvidia-smi can't say), resident MiB elsewhere."""
    if WINDOWS:
        cmd = (f"((Get-Counter '\\GPU Process Memory(pid_{pid}_*)\\Dedicated Usage').CounterSamples | "
               "Measure-Object CookedValue -Sum).Sum")
        out = subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, text=True, timeout=30).stdout
    else:
        out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True, timeout=10).stdout
    try:
        return round(float(out.strip()) / (2**20 if WINDOWS else 1024))
    except ValueError:
        return None


def bench(name, args, server, ctx, log):
    idle, peak, stop = gpu_used(), [0], threading.Event()

    def sample():
        while not stop.wait(0.4):
            peak[0] = max(peak[0], gpu_used() or 0)

    cmd = [server, "--host", "127.0.0.1", "--port", str(PORT), "--api-key", KEY, "--offline", "--no-ui", "-ngl", "99",
           "-fit", "off", "-c", str(ctx), "-np", "1", "--reasoning", "off", "--metrics", *args]
    start = time.time()
    proc = subprocess.Popen(cmd, stdout=log, stderr=log)
    result = {"model": name, "ctx": ctx, "idle_gpu_mib": idle}
    threading.Thread(target=sample, daemon=True).start()
    try:
        while True:
            if proc.poll() is not None:
                return {**result, "error": f"server exited with {proc.returncode}"}
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=2)
                break
            except (urllib.error.URLError, OSError):
                if time.time() - start > 240:
                    return {**result, "error": "server did not start in 240 s"}
                time.sleep(0.3)
        result["load_s"] = round(time.time() - start, 1)
        post("/v1/chat/completions", {"messages": [{"role": "user", "content": "Say ok."}], "max_tokens": 4})
        for label, target in (("2k", 2000), ("12k", 12000)):
            runs = []
            for k in range(3):
                text = "".join(FILLER.format(n=i + k * 1000) for i in range(target // 46))
                t = post("/v1/chat/completions", {"max_tokens": 300, "temperature": 0, "cache_prompt": False, "messages": [
                    {"role": "user", "content": text + "\nWrite a detailed 250-word summary of this log."}]})["timings"]
                runs.append(t)
            med = lambda key: round(statistics.median(r[key] for r in runs), 1)
            result[label] = {"prompt_tokens": runs[0]["prompt_n"], "first_token_ms": med("prompt_ms"),
                             "prompt_tok_s": med("prompt_per_second"), "gen_tok_s": med("predicted_per_second")}
        good, misses, times = 0, [], []
        for question, names, needle in CALLS:
            t = time.time()
            m = post("/v1/chat/completions", {"temperature": 0, "max_tokens": 300, "tools": TOOLS, "messages": [
                {"role": "system", "content": SYSTEM}, {"role": "user", "content": question}]})["choices"][0]["message"]
            times.append(time.time() - t)
            calls = m.get("tool_calls") or []
            ok = bool(calls)
            for c in calls:
                try:
                    json.loads(c["function"]["arguments"])
                except ValueError:
                    ok = False
                ok = ok and c["function"]["name"] in names
            ok = ok and needle.lower() in json.dumps([c["function"] for c in calls]).lower()
            good += ok
            if not ok:
                misses.append([question, [c["function"] for c in calls] or (m.get("content") or "")[:120]])
        result["tool_calls_ok"], result["tool_call_s"] = f"{good}/{len(CALLS)}", round(statistics.median(times), 2)
        result["misses"] = misses
        result["process_mib"] = process_memory(proc.pid)
        result["peak_gpu_mib"] = peak[0] or None
        if idle is not None:
            result["peak_over_idle_mib"] = peak[0] - idle
        return result
    finally:
        stop.set()
        proc.terminate()
        try:
            proc.wait(20)
        except subprocess.TimeoutExpired:
            proc.kill()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--server", required=True)
    p.add_argument("--models", required=True, type=pathlib.Path)
    p.add_argument("--ctx", type=int, default=16384)
    p.add_argument("--extra", default="")
    p.add_argument("model", nargs="+", help="name=relative/path.gguf")
    a = p.parse_args()
    with open("bench_server.log", "w") as log:
        for item in a.model:
            name, _, path = item.partition("=")
            try:
                r = bench(name, ["-m", str(a.models / path), *a.extra.split()], a.server, a.ctx, log)
            except (urllib.error.URLError, OSError, KeyError) as e:
                r = {"model": name, "error": f"{type(e).__name__}: {e}"}
            print(json.dumps(r), flush=True)


if __name__ == "__main__":
    main()
