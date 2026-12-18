"""Open PDFs in a separate process, because a damaged file can crash, hang or eat memory inside a PDF library.

`Reader` is the safe side: it starts the process, limits its time and memory, and raises ReaderError when it dies.
"""
import atexit
import io
import multiprocessing as mp
import multiprocessing.util  # registers its own exit handler first, so that ours runs before it
import os
import re
import threading
import time

PAGE_SECONDS = 90
MEMORY = 3 * 2**30
MAX_SIDE = 2600  # pixels of a page rendered for OCR


_ending = []  # filled when the program ends: Python waits for its helper processes then, and a new one would make it wait forever
atexit.register(_ending.append, True)


class ReaderError(Exception):
    pass


class Locked(ReaderError):
    """The file needs a password."""


class Reader:
    def __init__(self, path, password=None, memory=MEMORY):
        self.path, self.password, self.memory = str(path), password, memory
        self.proc = None
        self.info = self._start()

    def _start(self):
        if _ending:
            raise ReaderError("the app is closing")
        ctx = mp.get_context("spawn")
        self.pipe, far = ctx.Pipe()
        self.proc = ctx.Process(target=_serve, args=(far, self.path, self.password), daemon=True)
        self.proc.start()
        far.close()
        return self._wait(PAGE_SECONDS)

    def _wait(self, seconds):
        import psutil
        deadline = last = time.time()
        deadline += seconds
        while not self.pipe.poll(0.25):
            now = time.time()
            if now - last > 5:  # we were paused (a CI job on the Mac, a sleeping laptop): that time doesn't count
                deadline += now - last
            last = now
            if not self.proc.is_alive() and not self.pipe.poll(0):
                raise ReaderError(f"the PDF reader crashed (code {self.proc.exitcode})")
            try:
                used = psutil.Process(self.proc.pid).memory_info().rss
            except psutil.Error:
                continue
            if used > self.memory or now > deadline:
                self.close()
                raise ReaderError("needed too much memory" if used > self.memory else f"took longer than {seconds} s")
        try:
            ok, value = self.pipe.recv()
        except EOFError:
            self.proc.join(5)
            raise ReaderError(f"the PDF reader crashed (code {self.proc.exitcode})") from None
        if not ok:
            raise (Locked if value == "locked" else ReaderError)(value)
        return value

    def _ask(self, name, *args, seconds=PAGE_SECONDS):
        if self.proc is None or not self.proc.is_alive():
            self._start()
        try:
            self.pipe.send((name, args))
        except OSError:  # it died a moment ago
            raise ReaderError("the PDF reader crashed") from None
        return self._wait(seconds)

    def open(self, path):
        """Go on with another file in the same process."""
        self.path, self.password = str(path), None
        self.info = self._ask("open", self.path, None)

    def page(self, i):
        """Returns (layout.Page, status, note)."""
        return self._ask("page", i)

    def crop(self, i, box, words=False, most=1000):
        """Returns (PNG bytes at most that many pixels wide or high, the text that OCR finds in it if words)."""
        return self._ask("crop", i, box, words, most)

    def runs(self, i):
        """[(box, text)]: the text runs of a page with a text layer, as they stand on it."""
        return self._ask("runs", i)

    def scan(self, i, parts=1, gaps=(), tilt=0.0):
        """Returns JPEGs of the page, sharp enough for a vision model to read: the whole page, or its columns (gaps: where to cut, in points,
        after turning the page by tilt degrees), each in that many strips from top to bottom."""
        return self._ask("scan", i, parts, gaps, tilt)

    def close(self):
        if self.proc is not None and self.proc.is_alive():
            self.proc.kill()
            self.proc.join(5)

    __enter__ = lambda self: self

    def __exit__(self, *_):
        self.close()


class Readers:
    """A few readers for the window. They stay and change files, because starting a process for every document takes longer than drawing the page."""

    def __init__(self, most=4):
        self.most, self.free, self.busy, self.change = most, [], [], threading.Condition()  # free: [(file, reader)], the longest unused one first

    def use(self, path, do):
        """do(reader) with a reader that has this file open."""
        try:
            key = str(path), os.path.getmtime(path)
        except OSError:
            raise ReaderError("the file is no longer at " + str(path)) from None
        with self.change:
            self.change.wait_for(lambda: self.free or len(self.busy) < self.most)
            k = next((k for k, (have, _) in enumerate(self.free) if have == key), None)
            new = k is None and len(self.free) + len(self.busy) < self.most
            have, reader = (None, None) if new else self.free.pop(k or 0)
            self.busy.append(key)
        fine = False
        try:
            if reader is None:
                reader = Reader(path)
            elif have != key:
                reader.open(path)
            out = do(reader)
            fine = True
            return out
        finally:
            if not fine and reader:
                reader.close()
            with self.change:
                self.busy.remove(key)
                if fine:
                    self.free.append((key, reader))
                self.change.notify_all()

    def let_go(self, path):
        """Nobody has this file open afterwards: Windows doesn't delete or replace open files."""
        with self.change:
            self.change.wait_for(lambda: all(p != str(path) for p, _ in self.busy), timeout=10)
            for item in [x for x in self.free if x[0][0] == str(path)]:
                self.free.remove(item)
                item[1].close()

    def close(self):
        with self.change:
            while self.free:
                self.free.pop()[1].close()


# --- everything below runs in the separate process -------------------------------------------------------------------

def _serve(pipe, path, password):
    try:
        worker = _Worker(path, password)
        pipe.send((True, worker.info))
    except Exception as e:
        pipe.send((False, "locked" if "password" in str(e).lower() else f"{type(e).__name__}: {e}"[:300]))
        return
    while True:
        try:
            name, args = pipe.recv()
        except (EOFError, OSError):
            return
        try:
            if name == "open":
                before, worker = worker, _Worker(*args)
                worker._ocr = before._ocr  # takes a second to load
                before.pdf.close()
                pipe.send((True, worker.info))
                continue
            pipe.send((True, getattr(worker, name)(*args)))
        except Exception as e:
            pipe.send((False, f"{type(e).__name__}: {e}"[:300]))


def language_like(text):
    """Does a text layer read like language? Fonts without a proper character map give symbols or shifted letters."""
    body = re.sub(r"\s", "", text)
    if len(body) < 20:
        return False
    bad = sum(c == "�" or "" <= c <= "" or ord(c) < 32 for c in body)
    if bad > 0.1 * len(body) or sum(c.isalnum() for c in body) < 0.4 * len(body):
        return False
    latin = re.findall(r"\b[a-zà-ÿ]{4,}\b", text)
    return len(latin) < 12 or sum(bool(re.search("[aeiouyà-ÿ]", w)) for w in latin) > 0.8 * len(latin)


class _Worker:
    def __init__(self, path, password):
        import pypdfium2 as pdfium
        note = ""
        try:
            self.pdf = pdfium.PdfDocument(path, password=password)
        except pdfium.PdfiumError as e:
            if "password" in str(e).lower():
                raise
            import pikepdf
            buf = io.BytesIO()
            with pikepdf.open(path, password=password or "") as broken:  # qpdf rebuilds a damaged structure
                broken.save(buf)
            self.pdf, note = pdfium.PdfDocument(buf.getvalue()), "repaired"
        try:
            self.pdf.init_forms()
        except Exception:
            note = (note + " form fields unreadable").strip()
        meta = self.pdf.get_metadata_dict()
        whole = lambda t: (t or "").encode("utf-16", "surrogatepass").decode("utf-16", "replace").strip()  # half a character can't be stored
        self.info = {"pages": len(self.pdf), "title": whole(meta.get("Title")), "author": whole(meta.get("Author")),
                     "created": meta.get("CreationDate") or "", "note": note}
        self._ocr = None

    def render(self, i, dpi=200, box=None):
        page = self.pdf[i]
        w, h = page.get_size()
        scale = min(dpi / 72, MAX_SIDE / max(w, h)) if box is None else dpi / 72
        crop = (0, 0, 0, 0) if box is None else (max(0, box[0]), max(0, h - box[3]), max(0, w - box[2]), max(0, box[1]))
        return page.render(scale=scale, crop=crop).to_pil().convert("RGB"), scale

    def ocr(self, image):
        """Returns [(quad, text, score)]."""
        import numpy as np
        if self._ocr is None:
            from rapidocr import RapidOCR
            self._ocr = RapidOCR(params={"Global.log_level": "error", "EngineConfig.onnxruntime.intra_op_num_threads": 4})
        r = self._ocr(np.asarray(image))
        return list(zip(r.boxes.tolist(), r.txts, r.scores)) if r.txts else []

    def page(self, i):
        from . import layout
        page = self.pdf[i]
        raw = layout.Page(page)
        extra = self.notes(i, raw.frame)
        text = " ".join(s.text for ss in raw.by_dir.values() for s in ss)
        area = raw.w * raw.h
        scanned = any((b[2] - b[0]) * (b[3] - b[1]) > 0.5 * area for b in raw.images)
        good = language_like(text)
        status, note = "text", ""
        if not good or (scanned and raw.letters < 300):
            seen = self.read_scan(i, raw)
            found = sum(len(s.text) for ss in seen.by_dir.values() for s in ss)
            if not good or found > 1.5 * raw.letters:
                note = "" if found or not raw.letters else "text layer unreadable"
                if raw.letters >= 20 and not good:
                    note = "text layer unreadable, read with OCR"
                raw, status = seen, "ocr" if found >= 20 else "image-only"
                if status == "image-only":
                    raw.figs = raw.figs or [(0, 0, raw.w, raw.h)]
        if extra:
            raw.by_dir.setdefault(0, []).extend(extra)
        return raw, status, note

    def read_scan(self, i, raw):
        """A layout.Page made from OCR instead of the text layer."""
        from . import layout
        image, scale = self.render(i)
        found, turn = self.ocr(image), 0
        letters = lambda got: sum(len(t) for _, t, _ in got)
        if letters(found) < 400:  # specks, as on old photocopies, hide the lines from the OCR; blurred, they don't
            from PIL import ImageFilter
            soft = image.filter(ImageFilter.GaussianBlur(1))
            again = self.ocr(soft)
            if letters(again) > 1.5 * letters(found) + 50:
                image, found = soft, again
        tall = [abs(q[2][1] - q[0][1]) > 1.5 * abs(q[2][0] - q[0][0]) for q, t, _ in found if len(t) > 3]
        if len(tall) > 3 and sum(tall) > 0.6 * len(tall):  # a page scanned sideways: try both ways round
            tries = [(sum(s * len(t) for _, t, s in got), k, got) for k in (1, 3) for got in [self.ocr(image.rotate(90 * k, expand=True))]]
            _, turn, found = max(tries, key=lambda x: x[:2])
        segs = []
        corners = lambda quad: (min(p[0] for p in quad) / scale, min(p[1] for p in quad) / scale, max(p[0] for p in quad) / scale, max(p[1] for p in quad) / scale)
        raw.seen = [(raw.frame.back(turn, corners(quad)), text) for quad, text, _ in found]  # where it really stands, before straightening
        # Straighten a skewed scan: turn all points by the usual slope of the long lines.
        slopes = sorted((q[1][1] - q[0][1]) / (q[1][0] - q[0][0]) for q, _, _ in found if q[1][0] - q[0][0] > 15 * scale * 5)
        slope = slopes[len(slopes) // 2] if len(slopes) > 4 else 0.0
        for quad, text, score in found:
            quad = [(x + slope * y, y - slope * x) for x, y in quad]
            xs, ys = [p[0] / scale for p in quad], [p[1] / scale for p in quad]
            x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
            # A slanted line's box is higher than its letters, so take the height along its left edge.
            size = max(4.0, min(y1 - y0, ((quad[3][0] - quad[0][0]) ** 2 + (quad[3][1] - quad[0][1]) ** 2) ** 0.5 / scale)) * 0.8
            segs.append(layout.Seg(x0, y0, x1, y1, (y0 + y1) / 2 + 0.35 * size, size, text))
        group = []  # OCR heights wobble by a tenth or two: give lines of nearly the same height one size
        for s in sorted(segs, key=lambda s: s.size) + [None]:
            if group and (s is None or s.size > 1.22 * group[0].size):
                middle = group[len(group) // 2].size
                for g in group:
                    g.size = middle
                group = []
            group.append(s)
        raw.by_dir = {turn: segs} if segs else {}
        raw.score = sum(s * len(t) for _, t, s in found) / max(1, sum(len(t) for _, t, _ in found))
        raw.across, raw.down, raw.fills = [], [], []
        boxes = [raw.frame.back(turn, (s.x0, s.y0, s.x1, s.y1)) for s in segs]
        raw.figs = layout.ink_figures(image, scale, boxes, raw.frame)
        return raw

    def notes(self, i, frame):
        """Text that isn't in the page itself: filled form fields and comments."""
        import ctypes

        import pypdfium2.raw as C

        from . import layout
        page, out = self.pdf[i], []
        env = self.pdf.formenv

        def string(call, *args):
            n = call(*args, None, 0)
            if n <= 2:
                return ""
            buf = ctypes.create_string_buffer(n)
            call(*args, ctypes.cast(buf, ctypes.POINTER(C.FPDF_WCHAR)), n)
            return buf.raw[:n - 2].decode("utf-16-le", "replace").strip()
        for k in range(min(2000, C.FPDFPage_GetAnnotCount(page))):
            annot = C.FPDFPage_GetAnnot(page, k)
            if not annot:
                continue
            try:
                kind, text = C.FPDFAnnot_GetSubtype(annot), ""
                if kind == C.FPDF_ANNOT_WIDGET and env:
                    what = C.FPDFAnnot_GetFormFieldType(env, annot)
                    if what in (C.FPDF_FORMFIELD_CHECKBOX, C.FPDF_FORMFIELD_RADIOBUTTON):
                        text = "[x]" if C.FPDFAnnot_IsChecked(env, annot) else "[ ]"
                    elif what in (C.FPDF_FORMFIELD_TEXTFIELD, C.FPDF_FORMFIELD_COMBOBOX, C.FPDF_FORMFIELD_LISTBOX):
                        text = string(C.FPDFAnnot_GetFormFieldValue, env, annot)
                elif kind in (C.FPDF_ANNOT_TEXT, C.FPDF_ANNOT_FREETEXT, C.FPDF_ANNOT_HIGHLIGHT, C.FPDF_ANNOT_STAMP):
                    text = string(C.FPDFAnnot_GetStringValue, annot, b"Contents")
                rect = C.FS_RECTF()
                if text and C.FPDFAnnot_GetRect(annot, rect):
                    x0, y0, x1, y1 = frame.box(rect.left, rect.bottom, rect.right, rect.top)
                    size = min(10.0, max(6.0, 0.7 * (y1 - y0)))
                    for n, line in enumerate(re.split(r"[\r\n]+", text)):
                        base = min(y1 - 0.25 * size, y0 + size * 1.1) + n * 1.2 * size
                        out.append(layout.Seg(x0, base - size, min(x1, x0 + 0.55 * size * len(line)), base + 0.25 * size, base, size, line))
            finally:
                C.FPDFPage_CloseAnnot(annot)
        return out

    def runs(self, i):
        from . import layout
        raw = layout.Page(self.pdf[i])
        raw.by_dir.setdefault(0, []).extend(self.notes(i, raw.frame))
        return raw.runs()

    def scan(self, i, parts=1, gaps=(), tilt=0.0):
        whole = parts == 1 and not gaps
        image, scale = self.render(i, dpi=150 if whole else 200)
        if max(image.size) > 2000 and whole:
            image.thumbnail((2000, 2000))
        if tilt:
            image = image.rotate(tilt, resample=3, fillcolor=image.resize((1, 1)).getpixel((0, 0)))
        w, h, out = *image.size, []
        over = h // 50 if parts > 1 else 0  # a line that the cut goes through is whole in one of the two
        edges = [0, *(int(g * scale) for g in gaps), w]
        for x0, x1 in zip(edges, edges[1:]):
            for k in range(parts):
                buf = io.BytesIO()
                image.crop((x0, max(0, h * k // parts - over), x1, min(h, h * (k + 1) // parts + over))).save(buf, "JPEG", quality=90)
                out.append(buf.getvalue())
        return out

    def crop(self, i, box, words, most):
        w = max(1, box[2] - box[0])
        dpi = min(220, max(96, 72 * 1100 / w)) * max(1, most / 1000) if words or most >= 1000 else min(96, 72 * 1.5 * most / max(w, box[3] - box[1]))
        image, _ = self.render(i, dpi=dpi, box=box)
        text = ""
        if words:
            text = " | ".join(t for _, t, s in self.ocr(image) if s > 0.6)
        if max(image.size) > most:
            image.thumbnail((most, most))
        buf = io.BytesIO()
        image.save(buf, "PNG")
        return buf.getvalue(), text
