"""Open PDFs in a separate process, because a damaged file can crash, hang or eat memory inside a PDF library.

`Reader` is the safe side: it starts the process, limits its time and memory, and raises ReaderError when it dies.
"""
import atexit
import io
import multiprocessing as mp
import multiprocessing.util  # registers its own exit handler first, so that ours runs before it
import os
import pathlib
import re
import threading
import time

PAGE_SECONDS = 90
ALIGN_SECONDS = 600
MEMORY = 3 * 2**30
MAX_SIDE = 2600  # pixels of a page rendered for OCR
LAYER = "so far with the text that came with the file"
DOUBT = re.compile(r"\^|(?<!\S)[~|\\](?!\S)|[a-z]\d[a-z]|\d[OolI]\d|\b(?!(?:https?|html)\b)[b-df-hj-np-tv-xz]{4,}\b|\b(?![dkmpnc][A-Z]\b)[a-z][A-Z]\b"
                   r"|\b(?:t[lb]i?[ea]t?|tliis|w[bl]i\w+|wit[bl]i?|\w+[cs]li|flr\w+|\w+ii\w+)\b")


_ending = []  # filled when the program ends: Python waits for its helper processes then, and a new one would make it wait forever
atexit.register(_ending.append, True)


BLANK = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
         b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 99 99]>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n")


class ReaderError(Exception):
    pass


class Locked(ReaderError):
    """The file needs a password."""


class Changed(ReaderError):
    """Another file stands where the document's own was."""

    def __init__(self, path):
        super().__init__(f"the file was changed since it was read: {path}")
        self.path = path


KEYS = {}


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
        self.proc = ctx.Process(target=_serve, args=(far, self.path, self._keys()), daemon=True)
        self.proc.start()
        far.close()
        return self._wait(PAGE_SECONDS)

    def _keys(self):
        return [self.password] if self.password is not None else list(KEYS)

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
        self.info = self._ask("open", self.path, self._keys())

    def page(self, i):
        """Returns (layout.Page, status, note)."""
        return self._ask("page", i)

    def crop(self, i, box, words=False, most=1000):
        """Returns (PNG bytes at most that many pixels wide or high, "")."""
        return self._ask("crop", i, box, words, most)

    def runs(self, i):
        """[(box, text)]: the text runs of a page with a text layer, as they stand on it."""
        return self._ask("runs", i)

    def scan(self, i, parts=1, gaps=(), tilt=0.0):
        """Returns JPEGs of the page, sharp enough for a vision model to read: the whole page, or its columns (gaps: where to cut, in points,
        after turning the page by tilt degrees), each in that many strips from top to bottom."""
        return self._ask("scan", i, parts, gaps, tilt)

    def scan_info(self, i):
        """Pure-geometry layout and 200-DPI smoothed column JPEGs for GPU OCR of one scanned page."""
        return self._ask("scan_info", i)

    def scan_lines(self, i):
        """Pure-geometry line boxes and 1D shape signatures for one scanned page (no JPEG encoding, used by realign)."""
        return self._ask("scan_lines", i)

    def align(self, text, boxes, sigs=None):
        """layout.align_text_to_boxes with confidence, in the reader's process: a page can take ten seconds, and in the app's own process every search waited for it."""
        return self._ask("align", text, boxes, sigs, seconds=ALIGN_SECONDS)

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

    def warm(self, folder, stop=lambda: False):
        """Start the processes before they are needed, so that the first pages don't wait for them (ux-6: grey boxes instead of small pictures, all
        three). They open an empty page of our own in that folder: a file of the user's would be locked on Windows from then on."""
        blank = pathlib.Path(folder) / "blank.pdf"
        blank.write_bytes(BLANK)
        key = str(blank), os.path.getmtime(blank)
        while not stop():
            with self.change:
                if len(self.free) + len(self.busy) >= self.most:
                    return
                self.busy.append(key)
            reader = None
            try:
                reader = Reader(blank)
            finally:
                with self.change:
                    self.busy.remove(key)
                    if reader and stop():
                        reader.close()
                    elif reader:
                        self.free.insert(0, (key, reader))  # the first to be used for another file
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

def _serve(pipe, path, passwords):
    try:
        worker = _Worker(path, passwords)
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
                before.pdf.close()
                pipe.send((True, worker.info))
                continue
            pipe.send((True, getattr(worker, name)(*args)))
        except Exception as e:
            pipe.send((False, f"{type(e).__name__}: {e}"[:300]))


def language_like(text):
    """Does a text layer read like language? Fonts without a proper character map give symbols or shifted letters."""
    body = re.sub(r"[.…·_–—-]{3,}|…", "", re.sub(r"\s", "", text))
    if len(body) < 20:
        return False
    bad = sum(c == "�" or "" <= c <= "" or ord(c) < 32 for c in body)
    if bad > 0.1 * len(body) or sum(c.isalnum() for c in body) < 0.4 * len(body):
        return False
    latin = re.findall(r"\b[a-zà-ÿ]{4,}\b", text)
    return len(latin) < 12 or sum(bool(re.search("[aeiouyà-ÿ]", w)) for w in latin) > 0.8 * len(latin)


def _noise_ratio(image):
    """Share of isolated impulse pixels (salt-and-pepper noise on degraded 1-bit scans)."""
    from . import layout
    return layout.noise_ratio(image)


def _smooth_speckled(image, dpi=200):
    """Turn heavy salt-and-pepper binary noise into clean anti-aliased greyscale; leaves clean scans untouched."""
    if _noise_ratio(image) < 0.005:
        return image
    from PIL import ImageFilter, ImageOps
    radius = max(0.9, 1.2 * (dpi / 200.0))
    return ImageOps.autocontrast(image.convert("L").filter(ImageFilter.GaussianBlur(radius))).convert("RGB")


class _Worker:
    def __init__(self, path, passwords=()):
        import pypdfium2 as pdfium
        for password in (None, *(passwords or ())):
            try:
                return self._open(path, password)
            except pdfium.PdfiumError as e:
                locked = e
        raise locked

    def _open(self, path, password):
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
                     "created": meta.get("CreationDate") or "", "note": note, "password": password}

    def render(self, i, dpi=200, box=None):
        page = self.pdf[i]
        w, h = page.get_size()
        scale = min(dpi / 72, MAX_SIDE / max(w, h)) if box is None else dpi / 72
        crop = (0, 0, 0, 0) if box is None else (max(0, box[0]), max(0, h - box[3]), max(0, w - box[2]), max(0, box[1]))
        return page.render(scale=scale, crop=crop).to_pil().convert("RGB"), scale

    def page(self, i):
        from . import layout
        page = self.pdf[i]
        raw = layout.Page(page)
        extra, raw.remarks = self.notes(i, raw.frame), []
        text = " ".join(s.text for ss in raw.by_dir.values() for s in ss)
        area = raw.w * raw.h
        # Only treat a page that already has a clean digital text layer as a partial-OCR scan when an image covers >82% of the page (a full-page scan, not a cover illustration or diagram).
        scanned = any((b[2] - b[0]) * (b[3] - b[1]) > 0.82 * area for b in raw.images)
        good = language_like(text)
        status, note = "text", ""
        if not good or (scanned and raw.letters < 300):
            seen = self.read_scan(i, raw)
            est = sum(max(1.0, (b[2] - b[0]) / max(4.0, (b[3] - b[1]) * 0.52)) for b in seen.scan_boxes)
            if not good or est > 1.5 * raw.letters:
                note = "" if seen.scan_boxes or not raw.letters else "text layer unreadable"
                if raw.letters >= 20 and not good:
                    note = "text layer unreadable, read with OCR"
                raw, status = seen, "ocr" if est >= 20 else "image-only"
                if status == "image-only":
                    raw.figs = raw.figs or [(0, 0, raw.w, raw.h)]
        if status == "text" and scanned and self.unseen_text(page):
            status, note = "ocr", LAYER
        elif status == "text" and not scanned and raw.letters < 300 and (seen := self.pasted_scan(i, raw, 0.35 * area)):
            raw.figs, raw.scan_boxes, status = seen.figs, seen.scan_boxes, "ocr"
        if extra:
            raw.by_dir.setdefault(0, []).extend(x for x in extra if isinstance(x, layout.Seg))
            raw.remarks = [x for x in extra if not isinstance(x, layout.Seg)]
        return raw, status, note

    def pasted_scan(self, i, raw, least):
        """What read_scan gives for a page with little text of its own and a picture full of lines of text, such as a letter behind the title "Exhibit A"; else None."""
        from . import layout
        size = lambda b: (b[2] - b[0]) * (b[3] - b[1])
        picture = max(raw.images, key=size, default=(0, 0, 0, 0))
        if size(picture) < least:
            return None
        seen = self.read_scan(i, raw)
        inside = [b for b in seen.scan_boxes if layout.overlap(b, picture) > 0.8]
        return seen if len(inside) >= 20 and sum((b[2] - b[0]) / max(4.0, (b[3] - b[1]) * 0.52) for b in inside) > 1000 else None

    def unseen_text(self, page):
        """Is most of the page's text invisible? A scanner or an archive has put it over the picture of the page."""
        import pypdfium2.raw as C
        modes = [C.FPDFTextObj_GetTextRenderMode(o) for o in page.get_objects(filter=[C.FPDF_PAGEOBJ_TEXT], max_depth=5)]
        return 2 * sum(m == C.FPDF_TEXTRENDERMODE_INVISIBLE for m in modes) > len(modes)

    def read_scan(self, i, raw):
        """Pure-geometry scan analysis (no CPU OCR): locates figures and physical text-line boxes for GPU OCR without mutating raw."""
        import copy
        from . import layout
        image, scale = self.render(i, dpi=150)
        seen = copy.copy(raw)
        seen.figs = layout.scan_figures(image, scale, raw.frame, raw.images)
        tilt, gaps = layout.image_columns(image, raw.w, raw.h)
        seen.scan_boxes = layout.scan_line_boxes(image, raw.w, raw.h, gaps=gaps, tilt=tilt, fig_boxes=seen.figs)
        seen.by_dir = {}
        seen.score = 0.0
        seen.across, seen.down, seen.fills = [], [], []
        return seen

    def notes(self, i, frame):
        """Text that isn't in the page itself: filled form fields and what is written on the page, as runs of text; comments as (box, text)."""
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
                elif kind not in (C.FPDF_ANNOT_LINK, C.FPDF_ANNOT_POPUP, C.FPDF_ANNOT_WIDGET):
                    text = string(C.FPDFAnnot_GetStringValue, annot, b"Contents")
                rect = C.FS_RECTF()
                if text and C.FPDFAnnot_GetRect(annot, rect):
                    x0, y0, x1, y1 = frame.box(rect.left, rect.bottom, rect.right, rect.top)
                    if kind not in (C.FPDF_ANNOT_WIDGET, C.FPDF_ANNOT_FREETEXT):
                        out.append(((x0, y0, x1, y1), " ".join(text.split())))
                        continue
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
        extra = self.notes(i, raw.frame)
        raw.by_dir.setdefault(0, []).extend(x for x in extra if isinstance(x, layout.Seg))
        return raw.runs() + [x for x in extra if not isinstance(x, layout.Seg)]

    def scan(self, i, parts=1, gaps=(), tilt=0.0):
        whole = parts == 1 and not gaps
        dpi = 150 if whole else 200
        image, _ = self.render(i, dpi=dpi)
        pw, _ = self.pdf[i].get_size()
        image = _smooth_speckled(image, dpi=dpi)
        if max(image.size) > 2000 and whole:
            image.thumbnail((2000, 2000))
        if tilt:
            image = image.rotate(tilt, resample=3, fillcolor=image.resize((1, 1)).getpixel((0, 0)))
        w, h, out = *image.size, []
        sx = w / max(1.0, pw)
        over = h // 50 if parts > 1 else 0  # a line that the cut goes through is whole in one of the two
        edges = [0, *(int(round(g * sx)) for g in gaps), w]
        for x0, x1 in zip(edges, edges[1:]):
            for k in range(parts):
                buf = io.BytesIO()
                image.crop((x0, max(0, h * k // parts - over), x1, min(h, h * (k + 1) // parts + over))).save(buf, "JPEG", quality=90)
                out.append(buf.getvalue())
        return out

    def scan_info(self, i):
        """Render a scanned page once at 200 DPI and return its pure-geometry layout plus smoothed column JPEGs for GPU OCR."""
        from . import layout
        page = self.pdf[i]
        raw = layout.Page(page)
        pw, ph = raw.w, raw.h
        raw_img, scale = self.render(i, dpi=200)
        image = raw_img
        if max(image.size) > 2000:
            before = max(image.size)
            image = raw_img.copy()
            image.thumbnail((2000, 2000))
            scale *= max(image.size) / max(1, before)
        noisy = layout.noise_ratio(image) >= 0.005
        figs = layout.scan_figures(image, scale, raw.frame, raw.images)
        tilt, gaps = layout.image_columns(image, pw, ph)
        n_tables, table_top = layout.ruled_table_clusters(image, figs, pw, ph)
        has_table = n_tables > 0
        line_boxes = layout.scan_line_boxes(image, pw, ph, gaps=gaps, tilt=tilt, fig_boxes=figs)
        broadsheet = bool(gaps and raw_img.height > 2200)
        ocr_img = raw_img if broadsheet else image
        if broadsheet and max(pw, ph) * (200 / 72) > max(raw_img.size) + 4:
            # Keep true 200 DPI on large multi-column broadsheets before slicing into half-columns (MAX_SIDE caps whole-page renders to ~165 DPI).
            ocr_img = page.render(scale=min(200 / 72, 3600 / max(1.0, pw, ph))).to_pil().convert("RGB")
        clean = _smooth_speckled(ocr_img, dpi=200)
        if tilt:
            clean = clean.rotate(tilt, resample=3, fillcolor=clean.resize((1, 1)).getpixel((0, 0)))
        w, h, jpegs, col_parts = *clean.size, [], 1
        sx, sy = w / max(1.0, pw), h / max(1.0, ph)
        edges = [0, *(int(round(g * sx)) for g in gaps), w]
        if broadsheet and all(h > 2.4 * max(1, x1 - x0) for x0, x1 in zip(edges, edges[1:])):
            col_parts = 2
            for x0, x1 in zip(edges, edges[1:]):
                for y0, y1 in ((0, int(h * 0.52)), (int(h * 0.48), h)):
                    part = clean.crop((x0, y0, x1, y1))
                    if max(part.size) > 1800:
                        part.thumbnail((1800, 1800))
                    buf = io.BytesIO()
                    part.save(buf, "JPEG", quality=90)
                    jpegs.append(buf.getvalue())
        else:
            for x0, x1 in zip(edges, edges[1:]):
                buf = io.BytesIO()
                clean.crop((x0, 0, x1, h)).save(buf, "JPEG", quality=90)
                jpegs.append(buf.getvalue())
        extra_bands = []
        if not gaps and line_boxes:
            def _band_jpg(y0_pt, y1_pt):
                py0, py1 = max(0, int(round(y0_pt * sy))), min(h, int(round(y1_pt * sy)))
                if py1 - py0 < 24:
                    return None
                buf = io.BytesIO()
                clean.crop((0, py0, w, py1)).save(buf, "JPEG", quality=90)
                return buf.getvalue()
            has_top = False
            for _, fy0, _, fy1 in figs:
                if 0.14 * ph <= fy0 <= 0.55 * ph and (fy1 - fy0) >= 0.20 * ph and any(b[3] <= fy0 + 6.0 for b in line_boxes):
                    jpg = _band_jpg(0.0, min(0.56 * ph, fy0 + 0.01 * ph))
                    if jpg:
                        extra_bands.append(("top", jpg))
                        has_top = True
                    break
            for _, fy0, _, fy1 in figs:
                if (fy1 - fy0) >= 0.25 * ph and 0.25 * ph <= fy1 <= 0.88 * ph and len(line_boxes) >= 3:
                    if any(fy1 - 0.025 * ph <= b[1] <= fy1 + 0.045 * ph for b in line_boxes):
                        jpg = _band_jpg(fy1 - 0.02 * ph, min(ph, fy1 + 0.065 * ph))
                        if jpg:
                            extra_bands.append(("caption", jpg))
                        break
            if not has_top:
                top_bs = [b for b in line_boxes if b[1] <= 0.24 * ph]
                for a, b in zip(top_bs, top_bs[1:]):
                    if (b[1] - a[3]) >= 0.022 * ph and a[1] >= 0.05 * ph and a[3] <= 0.17 * ph:
                        if sum(1 for x in top_bs if x[3] <= a[3] + 2.0) >= 2:
                            jpg = _band_jpg(0.0, min(0.24 * ph, a[3] + 0.015 * ph))
                            if jpg:
                                extra_bands.append(("top_gap", jpg))
                            break
        return {"jpegs": jpegs, "col_parts": col_parts, "extra_bands": extra_bands, "noisy": noisy, "tilt": tilt, "gaps": gaps,
                "has_table": has_table, "table_count": n_tables, "table_top": table_top, "line_boxes": line_boxes, "pw": pw, "ph": ph}

    def align(self, text, boxes, sigs):
        from . import layout
        return layout.align_text_to_boxes(text, boxes, with_confidence=True, line_sigs=sigs)

    def scan_lines(self, i):
        """Fast pure-geometry line boxes and 1D shape signatures for realigning stored text on one scanned page."""
        from . import layout
        page = self.pdf[i]
        raw = layout.Page(page)
        pw, ph = raw.w, raw.h
        image, scale = self.render(i, dpi=200)
        if max(image.size) > 2000:
            before = max(image.size)
            image.thumbnail((2000, 2000))
            scale *= max(image.size) / max(1, before)
        figs = layout.scan_figures(image, scale, raw.frame, raw.images)
        tilt, gaps = layout.image_columns(image, pw, ph)
        line_boxes, line_sigs = layout.scan_lines(image, pw, ph, gaps=gaps, tilt=tilt, fig_boxes=figs)
        return {
            "line_boxes": line_boxes,
            "line_sigs": [[[round(v, 3) for v in row] for row in s.tolist()] if s is not None else None for s in line_sigs],
            "pw": pw,
            "ph": ph,
        }

    def crop(self, i, box, words, most):
        w = max(1, box[2] - box[0])
        dpi = min(220, max(96, 72 * 1100 / w)) * max(1, most / 1000) if words or most >= 1000 else min(96, 72 * 1.5 * most / max(w, box[3] - box[1]))
        image, _ = self.render(i, dpi=dpi, box=box)
        if max(image.size) > most:
            image.thumbnail((most, most))
        buf = io.BytesIO()
        image.save(buf, "PNG")
        return buf.getvalue(), ""
