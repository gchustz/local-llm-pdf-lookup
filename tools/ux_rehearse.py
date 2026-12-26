"""The persona tasks with a stand-in for the language model, to find faults of the window and of the recorder without a graphics card.

  uv run python tools/ux_rehearse.py HOME CORPUS OUT DOMAIN=DATABASE ... [-- options of ux_run.py]   (PDFRAG_LLAMA and PDFRAG_MODELS as for the app)
The stand-in restates the first sentences of the passages that it is given. Its pictures are not for the graders."""
import pathlib
import re
import subprocess
import sys
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))
from join import join  # noqa: E402
from pdfrag.answer import Read  # noqa: E402
from pdfrag.app import App  # noqa: E402
from pdfrag.server import Server  # noqa: E402
from pdfrag.store import Store  # noqa: E402


class Stand:
    ctx, sees, think, proc = 16384, False, False, None

    def ask(self, talk, schema=None, max_tokens=0, **_):
        return "none" if schema is None else {}

    def stream(self, talk, *_, **__):
        given = talk[-1]["content"]
        for k in range(4):
            time.sleep(0.3)
            yield Read.of({"processed": 2000 * (k + 1), "total": 8000, "cache": 0})
        yield "Notes: none\n\nAnswer: "
        for m in list(re.finditer(r'^\[(\d+)\] "[^\n]*\n+(?:\([^\n]*?\) )?([^\n|]{40,400}?[.:])\s', given, re.M))[:3]:
            for word in re.findall(r"\S+\s*", m[2]):
                time.sleep(0.03)
                yield word
            yield f" [{m[1]}]\n\n"

    def close(self):
        pass


def main():
    args, more = sys.argv[1:], []
    if "--" in args:
        args, more = args[:args.index("--")], args[args.index("--") + 1:]
    home, corpus, out = map(pathlib.Path, args[:3])
    home.mkdir(parents=True, exist_ok=True)
    if not (home / "library.db").exists():
        for item in args[3:]:
            join(Store(home / "library.db"), corpus, *item.split("="))
    app = App(home)
    app._start_chat = lambda: setattr(app, "chat", Stand() if app.setting("answers", "1") == "1" else None)
    app._enrich_one = lambda: None
    app.start()
    server = Server(app)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    while app.embedder is None or app.chat is None:
        time.sleep(0.2)
    code = subprocess.run([sys.executable, ROOT / "tools/ux_run.py", server.url, out, "--corpus", corpus, *more]).returncode
    server.shutdown()
    app.close()
    return code


if __name__ == "__main__":
    sys.exit(main())
