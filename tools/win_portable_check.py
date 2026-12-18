"""Unpack the portable zip into a folder of its own, use it, delete the folder, and look for anything that stays behind.

  venv\\Scripts\\python app\\tools\\win_portable_check.py PORTABLE.zip FOLDER MODELS

FOLDER must not exist yet. The offline test runs the program with a library of its own (PDFRAG_HOME); a second start without it checks that
a portable copy keeps its data in the folder "data" beside the program. Opens no window (--no-open).
"""
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

ROOT = pathlib.Path(__file__).parents[1]
OUTSIDE = [pathlib.Path(os.environ[v]) / "pdfrag" for v in ("LOCALAPPDATA", "APPDATA")]


def say(what, good, more=""):
    print(f"{'ok  ' if good else 'FAIL'} {what} {more}", flush=True)
    return good


def ours(folder):
    """Processes still running from the folder."""
    r = subprocess.run(["powershell", "-NoProfile", "-Command",
                        f"Get-Process | Where-Object {{ $_.Path -like '{folder}\\*' }} | ForEach-Object {{ $_.Id }}"], capture_output=True, text=True)
    return [int(x) for x in r.stdout.split()]


def main():
    zipped, folder, models = (pathlib.Path(x).resolve() for x in sys.argv[1:4])
    if folder.exists() or any(p.exists() for p in OUTSIDE):
        sys.exit("the folder or the app's own data folder already exists, which this check must not touch")
    temp = pathlib.Path(tempfile.gettempdir())
    before = {p.name for p in temp.iterdir()}
    good = []
    t = time.time()
    with zipfile.ZipFile(zipped) as z:
        z.extractall(folder)
    app = folder / "PDF Library" / "PDF Library.exe"
    size = sum(f.stat().st_size for f in folder.rglob("*") if f.is_file()) / 1e6
    good.append(say("unpacked", app.exists() and (app.parent / "portable.txt").exists(), f"{time.time() - t:.0f} s, {size:.0f} MB"))
    try:
        for answers in ("0", "1"):
            t = time.time()
            r = subprocess.run([sys.executable, "-m", "pytest", "-q", str(ROOT / "tests/test_offline.py")], cwd=ROOT, capture_output=True, text=True, timeout=900,
                               env={**os.environ, "PDFRAG_APP": str(app), "PDFRAG_MODELS": str(models), "PDFRAG_ANSWERS": answers})
            last = (r.stdout.strip().splitlines() or ["no output"])[-1]
            good.append(say("indexes, searches" + (", answers" if answers == "1" else "") + ", only local connections", r.returncode == 0 and " passed" in last, f"{last} ({time.time() - t:.0f} s)"))
            if r.returncode:
                print(r.stdout[-2500:])
        env = {k: v for k, v in os.environ.items() if k not in ("PDFRAG_HOME", "PDFRAG_LLAMA")}
        p = subprocess.Popen([str(app), "--no-open"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env={**env, "PDFRAG_MODELS": str(models)})
        line, t = "", time.time()
        while time.time() - t < 120 and "http" not in line:
            line = p.stdout.readline()
            if not line and p.poll() is not None:
                break
        good.append(say("starts as a portable copy", "http://127.0.0.1:" in line, line.strip()[:120]))
        good.append(say("keeps its data beside the program", (app.parent / "data").is_dir() and not any(p.exists() for p in OUTSIDE)))
    finally:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True) if "p" in locals() else None
        for _ in range(30):
            left = ours(folder)
            if not left:
                break
            for pid in left:
                subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
            time.sleep(1)
        good.append(say("no program of it left running", not ours(folder)))
        for _ in range(30):
            shutil.rmtree(folder, ignore_errors=True)
            if not folder.exists():
                break
            time.sleep(1)
        new = sorted(n for n in ({p.name for p in temp.iterdir()} - before) if any(w in n.lower() for w in ("pdfrag", "_mei", "llama", "pdf library")))
        good.append(say("removed without a trace", not folder.exists() and not any(p.exists() for p in OUTSIDE) and not new, f"temp: {new}" if new else ""))
    sys.exit(0 if all(good) else 1)


if __name__ == "__main__":
    main()
