"""Record what the app shows when something is wrong:  tools/ux_trouble.py MODELS CORPUS OUTDIR

Every fault is a real one, made on purpose: a model server that finds no memory, one that is killed, a full disk, an app that has ended."""
import json
import os
import pathlib
import shutil
import sys
import tempfile
import threading
import time
from collections import namedtuple

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))
NO_MEMORY = """#!/bin/sh
# The real server, except that the language model finds the graphics card full.
case "$*" in *--embeddings*) ;; *--list-devices*) if [ -e "$FULL_CARD" ]; then free=3120; else free=9216; fi; echo "  CUDA0: NVIDIA GeForce RTX 3080 (10239 MiB, $free MiB free)"; exit 0;; *) [ -f "$FULL_CARD" ] && echo "ggml_backend_cuda_buffer_type_alloc_buffer: failed to allocate CUDA0 buffer of size 5862400000" && exit 1;; esac
exec "{real}" "$@"
"""


def main():
    from playwright.sync_api import sync_playwright
    from pdfrag import app as appmod
    from pdfrag.server import Server
    from ux_run import Task, browser
    models, corpus, out = map(pathlib.Path, sys.argv[1:4])
    with tempfile.TemporaryDirectory(dir=out.parent) as home, sync_playwright() as pw:
        home = pathlib.Path(home)
        full = home / "card-is-full"
        full.touch()
        fake = home / "llama-server"
        fake.write_text(NO_MEMORY.format(real=os.environ["PDFRAG_LLAMA"]))
        fake.chmod(0o755)
        os.environ.update(PDFRAG_LLAMA=str(fake), PDFRAG_MODELS=str(models), FULL_CARD=str(full))
        appmod.psutil.virtual_memory = lambda: namedtuple("m", "available total")(64e9, 68e9)  # reach the graphics card's own error
        appmod.mac_available = lambda: None  # on a Mac too: the card's figure from --list-devices, as on the Windows PC that this shows
        appmod.memory_users = lambda: [("Star Harbor", 5.9e9), ("Firefox", 4.1e8)] if full.exists() else []
        plain = appmod.App.state
        appmod.App.state = lambda self: {**plain(self), "drive": "C:", "storage": True, "platform": "win32"}  # as on the Windows PC that this shows
        app = appmod.App(home / "data")
        server = Server(app)
        app.start()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        app.add([corpus / "legal" / "handbook.pdf"])
        b = browser(pw)
        vid = out / "video" / "trouble"
        page = b.new_page(viewport={"width": 1366, "height": 768}, record_video_dir=str(vid), record_video_size={"width": 1366, "height": 768})
        page.on("pageerror", lambda e: print("page error:", str(e)[:400], flush=True))  # at once, not only at the end (ux-4: the window stopped following the app)
        page.goto(server.url)
        t = Task(page, out, "trouble", "Someone whose computer has problems", "Understand what is wrong and what to do (recorded on a slow computer without a graphics card: reading and searching take much longer in this log than they do for this person)")
        try:
            t.until("() => /memory/.test(document.getElementById('notice').textContent)", 120)
        except TimeoutError:  # say what the app saw instead
            s = app.state()
            print({k: s.get(k) for k in ("ready", "loading", "problem", "trouble", "tries", "level")}, page.locator("#notice").text_content(), flush=True)
            page.screenshot(path=str(out / "trouble-stuck.png"))
            raise
        t.step("The graphics card has no room for the language model", "card-full")
        t.until("() => /handbook/i.test(document.getElementById('busy').textContent + document.getElementById('docs').textContent)", 120)
        t.ask("rules for bicycles", "not-yet-searchable", wait=False)
        try:
            t.until("() => document.querySelector('.hit img')?.complete", 300)
        except TimeoutError:  # say where adding stood (ux-4: it stayed at "Opening" for 5 minutes)
            s = app.state()
            print({k: s.get(k) for k in ("working", "queue", "log", "ready", "problem")}, flush=True)
            for f in (home / "data").glob("*.log"):
                print(f.name, f.read_text(errors="replace")[-3000:], flush=True)
            import faulthandler
            faulthandler.dump_traceback(all_threads=True)
            box = []
            threading.Thread(target=lambda: box.append(app.find("rules for bicycles", True)), daemon=True).start()
            time.sleep(20)
            print("search in 20 s:", "returned" if box else "still waiting", str(box)[:300], flush=True)
            page.screenshot(path=str(out / "trouble-stuck.png"))
            raise
        t.step("The document was added, and the page looked again by itself", "found-after-adding")
        t.ask("parking bays for visitors", "search-still-works", wait=False)
        t.click("#retry", "Pressed Try again while the card is still full", "still-full", 3500)
        real, use = shutil.disk_usage, namedtuple("use", "total used free")
        appmod.shutil.disk_usage = lambda _: use(1e12, 1e12, 1e8)
        app.add([corpus / "legal" / "insurance.pdf"])
        t.until("() => /nearly full/.test(document.getElementById('notice').textContent)", 60)
        t.step("The disk is full while a document is waiting", "disk-full")
        t.click("#tab-library", "Looked at the library", "disk-full-library")
        appmod.shutil.disk_usage = real
        t.until("() => document.querySelectorAll('#docs tr:not(.queued)').length === 2 && !/is nearly full/.test(document.getElementById('notice').textContent)", 60)
        t.step("There is space again: indexing went on by itself", "goes-on")
        full.unlink()
        t.until("() => /Getting ready/.test(document.getElementById('notice').textContent)", 60)
        t.step("Closed the game: written answers start by themselves", "starting")
        t.until("() => /available again/.test(document.getElementById('notice').textContent)", 180)
        t.step("The language model runs now", "runs")
        t.click("#tab-ask", "Went back to asking", "answers-offered")
        server.shutdown()
        server.server_close()
        t.until("() => /has stopped/.test(document.getElementById('notice').textContent)", 30)
        t.step("The app has ended while the window is still open", "app-ended")
        t.log["finished"], t.log["seconds"] = True, round(time.time() - t.start, 1)
        page.close()
        made = pathlib.Path(page.video.path())
        t.log["video"] = "video/trouble.webm"
        made.replace(out / t.log["video"])
        made.parent.rmdir()
        (out / "log-trouble.json").write_text(json.dumps({"tasks": [t.log]}, indent=1, ensure_ascii=False))
        b.close()
        app.close()
    print("recorded", t.n, "pictures")


if __name__ == "__main__":
    main()
