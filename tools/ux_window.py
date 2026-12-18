"""Open the real desktop window, use it, and photograph it from the inside (no screen recording permission needed):

  PDFRAG_HOME=... PDFRAG_MODELS=... PDFRAG_LLAMA=... tools/ux_window.py OUTDIR"""
import json
import pathlib
import sys
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import webview  # noqa: E402

from pdfrag import __main__ as start  # noqa: E402


def photo(window, path):
    """The window's content, by WebKit itself."""
    import AppKit
    import WebKit
    from PyObjCTools import AppHelper
    from webview.platforms.cocoa import BrowserView
    view, done = BrowserView.instances[window.uid], threading.Event()

    def taken(image, error):
        if image:
            rep = AppKit.NSBitmapImageRep.imageRepWithData_(image.TIFFRepresentation())
            rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {}).writeToFile_atomically_(str(path), True)
        done.set()
    AppHelper.callAfter(lambda: view.webview.takeSnapshotWithConfiguration_completionHandler_(WebKit.WKSnapshotConfiguration.alloc().init(), taken))
    return done.wait(15)


def use(window, out, report):
    js = window.run_js  # evaluate_js needs eval, which the page's security policy forbids
    time.sleep(4)
    try:
        report["title"], report["size"] = window.title, (window.width, window.height)
        report["documents"] = js("state.docs.length")
        for _ in range(60):
            if js("state.ready.search"):
                break
            time.sleep(1)
        js("document.getElementById('q').value = 'parking bays'; document.getElementById('form').requestSubmit()")
        time.sleep(2)
        report["results"] = js("document.querySelectorAll('.hit').length")
        js("document.querySelector('.hit').click()")
        time.sleep(2)
        report["page picture is"] = js("document.getElementById('page').naturalWidth")
        report["photo 1"] = photo(window, out / "window-results.png")
        js("document.getElementById('tab-library').click(); document.getElementById('as-covers').click()")
        time.sleep(2)
        report["photo 2"] = photo(window, out / "window-covers.png")
        js("copy('from the window').then(() => { window.copied = 'yes'; }, e => { window.copied = String(e); })")
        time.sleep(1)
        report["copy"] = js("window.copied")
        if sys.platform == "darwin":
            import AppKit
            js("document.getElementById('pick-folder').click()")  # the real dialog, closed again without a choice
            time.sleep(3)
            panels = [w for w in AppKit.NSApplication.sharedApplication().windows() if isinstance(w, AppKit.NSSavePanel) and w.isVisible()]
            report["folder dialog"] = f"{len(panels)} open"
            for w in panels:
                w.performSelectorOnMainThread_withObject_waitUntilDone_modes_("cancel:", None, False, [AppKit.NSModalPanelRunLoopMode, AppKit.NSDefaultRunLoopMode])
            time.sleep(1)
    except Exception as e:
        report["trouble"] = f"{type(e).__name__}: {e}"
    finally:
        window.destroy()


def main():
    out, report = pathlib.Path(sys.argv[1]), {}
    out.mkdir(parents=True, exist_ok=True)
    real = webview.start
    webview.start = lambda *a, **k: real(lambda: use(webview.windows[0], out, report), *a, **k)
    sys.argv = ["pdfrag"]
    t = time.time()
    report["ended with"] = start.main()
    report["seconds"] = round(time.time() - t, 1)
    print(json.dumps(report, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
