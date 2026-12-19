"""Call a cloud writer model headless, with no tools, and get JSON that fits a schema.

Only used to make and grade the synthetic corpus. The app never imports this.
"""
import json
import os
import pathlib
import re
import shlex
import subprocess
import tempfile
import threading
import time

SYSTEM = ("You write original fictional documents that will be used to test a document search tool. "
          "Never copy or closely imitate a real published text. Return only the JSON asked for.")
CLAUDE_STOP_AT = 88  # optional: stop generating at this percent of the account quota
_quota = {"at": 0.0, "used": 0}
_lock = threading.Lock()
_agy_slots = threading.Semaphore(2)


class QuotaReached(RuntimeError):
    pass


def claude_used():
    with _lock:
        if time.time() - _quota["at"] > 240:
            local = pathlib.Path(__file__).with_suffix(".local")
            settings = json.loads(local.read_text()) if local.exists() else {}
            host = os.environ.get("PDFRAG_CLAUDE_QUOTA_HOST") or settings.get("quota_host")
            tool = os.environ.get("PDFRAG_CLAUDE_QUOTA_TOOL") or settings.get("quota_tool")
            if not host or not tool:
                raise RuntimeError("Set PDFRAG_CLAUDE_QUOTA_HOST and PDFRAG_CLAUDE_QUOTA_TOOL (or corpus/llm.local) to a command that reports the quota")
            out = subprocess.run([tool, "--dry-run", f"--host={host}"], capture_output=True, text=True, timeout=90).stdout
            m = re.search(rf"(?<!\S){re.escape(host)}\s+\S+\s+(\d+)%", out)
            if not m:
                raise RuntimeError("could not read the Claude quota: " + out[-300:])
            _quota.update(at=time.time(), used=int(m[1]))
        return _quota["used"]


def _claude(model, prompt, schema, cwd, timeout):
    if claude_used() >= CLAUDE_STOP_AT:
        raise QuotaReached(f"Claude quota at {_quota['used']}%")
    r = subprocess.run(["claude", "-p", "--model", model, "--safe-mode", "--tools", "", "--strict-mcp-config",
                        "--no-session-persistence", "--output-format", "json", "--system-prompt", SYSTEM,
                        "--json-schema", json.dumps(schema)],
                       input=prompt, capture_output=True, text=True, cwd=cwd, timeout=timeout)
    d = json.loads(r.stdout)
    d = d[-1] if isinstance(d, list) else d
    if d.get("subtype") != "success" or d.get("structured_output") is None:
        raise RuntimeError(f"claude: {d.get('subtype')} {str(d.get('result'))[:300]}")
    return d["structured_output"], {"out_tokens": d["usage"]["output_tokens"], "usd": d.get("total_cost_usd")}


def _codex(model, prompt, schema, cwd, timeout):
    name, _, effort = model.partition(":")
    sf, of = pathlib.Path(cwd, "schema.json"), pathlib.Path(cwd, "out.json")
    sf.write_text(json.dumps(schema))
    r = subprocess.run(["codex", "exec", "-m", name, "-c", f'model_reasoning_effort="{effort or "low"}"',
                        "--sandbox", "read-only", "--ephemeral", "--skip-git-repo-check", "--ignore-user-config",
                        "--ignore-rules", "--json", "--output-schema", str(sf), "-o", str(of), "-"],
                       input=SYSTEM + "\n\n" + prompt, capture_output=True, text=True, cwd=cwd, timeout=timeout)
    if not of.exists():
        raise RuntimeError(f"codex exit {r.returncode}: {(r.stdout + r.stderr)[-400:]}")
    tokens = [int(x) for x in re.findall(r'"output_tokens":\s*(\d+)', r.stdout)]
    return json.loads(of.read_text()), {"out_tokens": max(tokens, default=None)}


def _agy(model, prompt, schema, cwd, timeout):
    # Use a configured wrapper for the signed-in CLI and limit concurrent calls.
    shell = os.environ.get("PDFRAG_AGY_SSH")
    if not shell:
        raise RuntimeError("set PDFRAG_AGY_SSH to a command that runs a shell where the agy CLI is signed in")
    script = ('PATH=$HOME/.local/bin:/opt/homebrew/bin:$PATH; d=$(mktemp -d) && cd "$d" && cat > in.txt && '
              "head -1 in.txt > schema.json && sed 1d in.txt > prompt.txt && "
              f"agy --model {shlex.quote(model)} --mode plan --sandbox --disable-slash-commands --output-format json "
              f'--json-schema schema.json --print-timeout {timeout - 20}s -p "$(cat prompt.txt)" < /dev/null; '
              'cd / && rm -rf "$d"')
    with _agy_slots:
        r = subprocess.run([shell, script], input=json.dumps(schema) + "\n" + SYSTEM + "\n\n" + prompt,
                           capture_output=True, text=True, cwd=cwd, timeout=timeout)
    try:
        d = json.JSONDecoder().raw_decode(r.stdout.lstrip())[0]
    except ValueError:
        raise RuntimeError(f"agy exit {r.returncode}: {(r.stdout + r.stderr)[-400:]}") from None
    if d.get("status") == "ERROR" or d.get("error"):
        raise RuntimeError(f"agy: {str(d.get('error'))[:300]}")
    out = d.get("structured_output") or d.get("response")
    if isinstance(out, str):
        out = json.loads(re.sub(r"^```(?:json)?|```$", "", out.strip(), flags=re.M))
    return out, {"out_tokens": (d.get("usage") or {}).get("output_tokens")}


PROVIDERS = {"claude": _claude, "codex": _codex, "agy": _agy}


def ask(writer, prompt, schema, check=None, tries=3, timeout=900):
    """writer is "claude/sonnet", "codex/gpt-6.3-astra:low" or "agy/gemini-4-neon-high"."""
    provider, _, model = writer.partition("/")
    note = ""
    for attempt in range(1, tries + 1):
        start = time.time()
        try:
            with tempfile.TemporaryDirectory() as cwd:
                out, meta = PROVIDERS[provider](model, prompt + note, schema, cwd, timeout)
            problem = check(out) if check else None
        except QuotaReached:
            raise
        except (RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired) as e:
            problem = f"{type(e).__name__}: {str(e)[:500]}"
            out = None
        if not problem:
            return out, {"writer": writer, "seconds": round(time.time() - start, 1), "attempt": attempt, **meta}
        note = f"\n\nYour last answer was rejected: {problem}\nFix that." if out is not None else ""
        last = problem
    raise RuntimeError(f"{writer} failed {tries} times; last problem: {last}")
