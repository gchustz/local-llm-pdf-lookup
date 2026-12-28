"""Start the app:  python -m pdfrag [--browser] [--port N] [PDF or folder ...]"""
import argparse
import multiprocessing
import os
import pathlib
import signal
import subprocess
import sys
import threading
import webbrowser

from . import once
from .app import App, base_dir, data_dir
from .server import Server


class Desktop:
    """The file dialogs of the desktop. The page asks the app's server for them: pywebview's own bridge needs eval in the page, which our security
    policy forbids."""
    window, small = None, False

    def show(self):
        """Bring the window to the front."""
        if self.small or sys.platform.startswith("linux"):
            self.window.restore()
        self.window.show()
        if sys.platform == "win32":
            self.window.on_top = True
            self.window.on_top = False

    def sized(self, small):
        self.small = small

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


def browse(address):
    """Open the web browser. For a page in a file Python would remote-control the browser on a Mac, which the user has to allow first."""
    if sys.platform == "darwin" and address.startswith("file:") and not os.environ.get("BROWSER"):
        subprocess.run(["open", address])
    else:
        webbrowser.open(address)


def second(a, running):
    """This copy is not the only one: the other one has taken its files, and this one ends."""
    if running is None or a.serve or a.fetch_models or running.get("doing"):
        why = running.get("doing") or f"PDF Library is already open. Close it before you {'start server mode' if a.serve else 'download the models this way'}." if running else "PDF Library is running already but doesn't answer. Restart the computer, then open it again."
        print(why, file=sys.stderr, flush=True)
        if sys.platform == "win32" and not (a.serve or a.no_open or a.fetch_models):
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, why, "PDF Library", 0x40)
        return 1
    if a.no_open:
        print(f"{running['address']}?token={running['token']}", flush=True)
    elif running["open"]:
        browse(running["open"])
    print("PDF Library is open already.", file=sys.stderr, flush=True)
    return 0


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
    base = base_dir()
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.AllowSetForegroundWindow(-1)
    request = {"paths": [os.path.abspath(p) for p in a.paths], "show": not (a.no_open or a.serve or a.fetch_models), "browser": a.browser}
    held, running = once.claim(base, request)
    if held and (home := data_dir()).resolve() != base.resolve():
        held, running = once.claim(home, request)
    if not held:
        return second(a, running)
    app = App(home)
    if a.fetch_models:
        once.say(doing="The model files of PDF Library are being downloaded by another program. Open it again when that is done.")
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
                browse(server.entry())
            once.announce(base, server)
            server.serve_forever()
        else:
            try:
                import webview
                threading.Thread(target=server.serve_forever, daemon=True).start()
                desktop = Desktop()
                desktop.window = webview.create_window("PDF Library", server.url, width=1280, height=860, min_size=(420, 480))
                desktop.window.events.minimized += lambda: desktop.sized(True)
                desktop.window.events.restored += lambda: desktop.sized(False)
                server.desktop = desktop
                once.announce(base, server)
                from .app import portable
                webview.start(storage_path=str(app.home / "window") if portable() else None)  # a portable copy keeps the window's own data beside it too
            except Exception:
                if not sys.platform.startswith("linux"):
                    raise
                server.desktop = None
                once.announce(base, server)
                print(server.url, flush=True)
                if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
                    browse(server.entry())
                threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        server.leaving = True
        once.leave(*once.HELD)
        server.shutdown() if not (a.browser or a.no_open) else None
        server.server_close()
        app.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
