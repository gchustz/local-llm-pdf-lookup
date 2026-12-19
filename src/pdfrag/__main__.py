"""Start the app:  python -m pdfrag [--browser] [--port N] [PDF or folder ...]"""
import argparse
import multiprocessing
import pathlib
import signal
import sys
import threading
import webbrowser

from .app import App
from .server import Server


class Desktop:
    """The file dialogs of the desktop. The page asks the app's server for them: pywebview's own bridge needs eval in the page, which our security
    policy forbids."""
    window = None

    def pick(self, folder):
        import webview
        if folder:
            return list(self.window.create_file_dialog(webview.FileDialog.FOLDER) or [])
        return list(self.window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=True, file_types=("PDF files (*.pdf)",)) or [])

    def save(self, name, text):
        import webview
        chosen = self.window.create_file_dialog(webview.FileDialog.SAVE, save_filename=name)
        if not chosen:
            return False
        pathlib.Path(chosen if isinstance(chosen, str) else chosen[0]).write_text(text, encoding="utf-8")
        return True


def main():
    multiprocessing.freeze_support()
    p = argparse.ArgumentParser(prog="pdfrag")
    p.add_argument("--browser", action="store_true", help="use the web browser instead of a window")
    p.add_argument("--no-open", action="store_true", help="only print the address")
    p.add_argument("--port", type=int, default=0)
    p.add_argument("--fetch-models", action="store_true", help="download the model files, then stop")
    p.add_argument("--serve", metavar="ADDRESS", help="server mode: listen on this tailnet address (100.64.0.0/10) instead of this machine only")
    p.add_argument("--name", action="append", default=[], help="in server mode, another name of this host for the address bar (repeatable)")
    p.add_argument("paths", nargs="*", help="PDF files or folders to add")
    a = p.parse_args()
    stop = lambda *_: (_ for _ in ()).throw(KeyboardInterrupt)
    signal.signal(signal.SIGTERM, stop)
    app = App()
    if a.fetch_models:
        app.download()
        app.fetching.patient = False  # a script wants to hear that there is no connection
        while app.fetching.thread.is_alive():
            s = app.fetching.state()
            print(f"\r{s['what']} {s['file']}  {s['have'] / 1e9:.2f} of {s['total'] / 1e9:.2f} GB   ", end="", flush=True)
            app.fetching.thread.join(1)
        print("\n" + (app.fetching.error or "All model files are in place."))
        return 1 if app.fetching.error else 0
    server = Server(app, a.port, a.serve, a.name)
    if a.serve:
        a.no_open = True
        print(f"Server mode: http://{server.host}:{server.server_port}/ (add ?token= with the token in {app.home / 'server-token'})", flush=True)
    app.start()
    if a.paths:
        app.add(a.paths)
    try:
        if a.browser or a.no_open:
            if not a.serve:  # server mode prints no token: the log is kept
                print(server.url, flush=True)
            if not a.no_open:
                webbrowser.open(server.url)
            server.serve_forever()
        else:
            import os
            try:
                import webview
                threading.Thread(target=server.serve_forever, daemon=True).start()
                server.desktop = Desktop()
                server.desktop.window = webview.create_window("PDF Library", server.url, width=1280, height=860, min_size=(420, 480))
                from .app import portable
                webview.start(storage_path=str(app.home / "window") if portable() else None)  # a portable copy keeps the window's own data beside it too
            except Exception:
                if not sys.platform.startswith("linux"):
                    raise
                server.desktop = None
                print(server.url, flush=True)
                if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
                    webbrowser.open(server.url)
                threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown() if not (a.browser or a.no_open) else None
        app.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
