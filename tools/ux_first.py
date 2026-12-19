"""Record the first run:  tools/ux_first.py MODELS OUTDIR
   or serve it for a browser elsewhere:  tools/ux_first.py MODELS --serve APP_PORT SITE_PORT   (on the Windows PC, through tools/win_first.sh)

Starts the app with an empty home and a stand-in for the download site on this computer. The stand-in sends the real model files, at a
limited speed, and can be told to break the connection."""
import http.server
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
SPEED = 350e6  # bytes a second


class Site(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        if m := re.fullmatch(r"/mode/(fine|broken)", self.path):
            self.server.broken = m[1] == "broken"
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        path = self.server.files.get(self.path if self.server.broken is False else "")
        if path is None:
            if self.server.broken is False:  # not a lost connection: this computer doesn't have the file (ux-7: the app waited for it)
                self.send_error(404)
            self.close_connection = True
            return
        start, size = int((self.headers.get("Range") or "bytes=0-")[6:-1]), path.stat().st_size
        self.send_response(206 if start else 200)
        self.send_header("Content-Length", str(size - start))
        self.end_headers()
        with open(path, "rb") as f:
            f.seek(start)
            try:
                while (data := f.read(1 << 22)) and not self.server.broken:
                    self.wfile.write(data)
                    time.sleep(len(data) / SPEED)
            except OSError:  # the app paused the download
                pass
        self.close_connection = True


def main():
    from pdfrag import app as appmod
    from pdfrag import fetch
    from pdfrag.server import Server
    models, out = pathlib.Path(sys.argv[1]), sys.argv[2]
    serve = out == "--serve"
    wanted = json.loads((ROOT / "src/pdfrag/models.json").read_text())
    site = http.server.ThreadingHTTPServer(("127.0.0.1", int(sys.argv[4]) if serve else 0), Site)
    site.daemon_threads, site.broken = True, False
    site.files = {f"/{w['repo']}/resolve/{w['revision']}/{f['name']}": models / m / f["name"] for m, w in wanted.items() for f in w["files"]
                  if (models / m / f["name"]).exists()}  # every model of the manifest, by its whole address: two models have files of one name
    threading.Thread(target=site.serve_forever, daemon=True).start()
    appmod.card_memory = lambda _: 10240  # as on the 10 GB card that the app is made for: a 24 GB card would be given the 31B model, which is not here
    fetch.SITE = f"http://127.0.0.1:{site.server_port}"
    with tempfile.TemporaryDirectory(dir=models.parent) as home:
        os.environ.pop("PDFRAG_MODELS", None)
        app = appmod.App(home)
        server = Server(app, int(sys.argv[3])) if serve else Server(app)
        app.start()
        if serve:  # until it is killed (tools/win_first.sh kills it by its port); the temporary home goes with the next run's clean-up
            print(server.url, "site", site.server_port, "home", pathlib.Path(home).name, flush=True)
            try:
                server.serve_forever()
            finally:
                app.close()
            return 0
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            return subprocess.run([sys.executable, str(ROOT / "tools/ux_run.py"), server.url, out, "--only", "first-run", "--site", str(site.server_port)]).returncode
        finally:
            app.close()


if __name__ == "__main__":
    sys.exit(main())
