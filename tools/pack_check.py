"""Does a built program carry the TTRPG pack? (0.2.0-beta requires it.)  python tools/pack_check.py PROGRAM [ARGS ...]

Starts the program without a window, on an empty data folder of its own and without models (nothing is downloaded), and looks at what a user gets: the
settings page offers "TTRPG sourcebooks", choosing it is accepted, and the program then reports the pack it loaded, which only works when the pack's module
is in the package. Prints one line; exit 0 only when all of it holds. Standard library only, so it runs beside any package."""
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import time
import urllib.request


def main():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
        out = pathlib.Path(home) / "out.txt"
        (pathlib.Path(home) / "no-models").mkdir()
        env = {**os.environ, "PDFRAG_HOME": home, "PDFRAG_MODELS": str(pathlib.Path(home) / "no-models")}
        with open(out, "w") as f:
            app = subprocess.Popen([*sys.argv[1:], "--no-open"], env=env, stdout=f, stderr=subprocess.STDOUT)
        try:
            url = None
            for _ in range(240):
                url = re.search(r"(http://127\.0\.0\.1:\d+)/\?token=([\w-]+)", out.read_text(errors="replace"))
                if url or app.poll() is not None:
                    break
                time.sleep(0.25)
            if not url:
                print("FAIL: no address printed:", out.read_text(errors="replace")[-300:])
                return 1

            def call(path, body=None):
                r = urllib.request.Request(f"{url[1]}{path}?token={url[2]}", None if body is None else json.dumps(body).encode(), {"Content-Type": "application/json"})
                return urllib.request.urlopen(r, timeout=30).read().decode("utf-8")
            offered = re.search(r'name="pack" value="ttrpg">\s*TTRPG sourcebooks', call("/")) is not None
            before = json.loads(call("/api/state"))["pack"]
            call("/api/set", {"name": "pack", "value": "ttrpg"})
            loaded = json.loads(call("/api/state"))["pack"]
            ok = offered and before == "generic" and loaded == "ttrpg"
            print(f"{'PASS' if ok else 'FAIL'}: Library type offers TTRPG sourcebooks: {offered}; pack at start: {before}; pack loaded after choosing it: {loaded}")
            return 0 if ok else 1
        finally:
            app.terminate()
            app.wait(20)


if __name__ == "__main__":
    sys.exit(main())
