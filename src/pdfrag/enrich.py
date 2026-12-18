"""Background work with the chat model after a document is searchable: a card for the document, words for its pictures."""
import base64
import collections
import difflib
import functools
from html.parser import HTMLParser
import io
import json
import re

from . import document, layout, places
from .answer import with_legend
from .packs import Pack
from .reader import Reader, ReaderError, _smooth_speckled

CARD = {"type": "object", "additionalProperties": False, "required": ["title", "kind", "date", "about", "topics", "replaces"], "properties": {
    "title": {"type": "string"}, "kind": {"type": "string"}, "date": {"type": "string"}, "about": {"type": "string"},
    "topics": {"type": "array", "items": {"type": "string"}, "maxItems": 12}, "replaces": {"type": "string"}}}
CARD_ASK = """Fill in a library card for this document.
title: as printed. kind: what it is, in two to five words. date: the date that it carries (issue, edition, signing or effective date), written as
YYYY-MM-DD, YYYY-MM or YYYY; "" if it has none. about: two sentences on what it covers and who it is for. topics: the specific things
that someone would look up in it. replaces: the document or edition that it amends, corrects or replaces, "" if it doesn't say."""
PICTURE_ASK = """Describe this picture so that someone who half remembers it can find it, and so that specific questions about it can be answered.
Start with what kind of picture it is and what it shows. Then give the visible details:
- People, creatures, buildings and objects with their exact colours (part by part, if a thing has several), clothes, hairstyles, distinctive marks (scars, tattoos, breeds, furniture leg shapes, building materials such as brick or stone), poses and exact counts (including fingers, limbs, objects, panels or hooks when unusual or clearly countable); what is left, right, above, in front or behind; the background including anyone visible through windows or doorways. Say "their own left" or "their own right" for a body side (remembering that when a person faces the viewer, the viewer's left is the person's own right).
- Every legible label, price, number, date, time, axis, stamp, sign, overprint (including coloured text stamped over other text), carving, handwriting and clock face (tracing the short hour hand and long minute hand separately), quoted word for word.
- Arrow and rotation directions (explicitly state clockwise or anticlockwise). For a map or plan, say where each labelled place lies, including vertical or rotated labels. For a chart, give its values and trend. For a wiring or technical drawing, say what connects to what. For multi-panel comics or multi-part sheets, describe each panel or view including background figures and objects without repeating long speech bubbles already given.
Only what is visible, in at most 260 words, no introduction."""

TEXT_READ_ASK = """List every visible sign, stamp, overprint, title, label, price, date, time and number in this picture verbatim, keeping each phrase or line together on one line (never one word per line). Copy every digit exactly as printed. Only what is clearly legible, no introduction."""

CLOCK_ASK = """Look ONLY at the clock face or watch in these images (the whole picture followed by overlapping zoomed quadrants).
On a standard clock face: 12 (XII) is at the top, 2 (II) is upper-right, 3 (III) is right, 4 (IV) is lower-right, 6 (VI) is bottom, 9 (IX) is left.
1. Where on the dial does the SHORTER (hour) hand point (direction on the face, e.g. lower-right, and its number or Roman numeral)?
2. Where on the dial does the LONGER (minute) hand point (direction on the face, e.g. upper-right, and its number or Roman numeral; multiply by 5 for minutes)?
3. Give the exact time as H:MM (and in words). If there is no legible clock face, reply: NO CLOCK"""

# Without the line on headings it writes them as plain lines, and then nobody knows which meeting or invoice a passage belongs to.
SCAN_ASK = """Transcribe this page to Markdown, word for word and in reading order. Put each heading on a line of its own that starts with #, ## or ###, by its rank on the page.
Write tables as Markdown tables, one row per line. Copy every number, decimal point, fraction (such as 14¾ or 14 3/4), date, year and proper name exactly as printed; never guess, round or modernize digits. Don't describe pictures, don't correct or add any words. If there is no text on the page, write only: NO TEXT"""

VERIFY_NUMBER_ASK = """Look closely at this zoomed excerpt from a scanned page. One reading saw {seen!r} and another saw {other!r}. Copy the exact number, code, date or time printed in the image. Reply with ONLY that single token, nothing else."""

VERIFY_NAME_ASK = """Look closely at this zoomed excerpt from a scanned page. One reading saw {seen!r} and another saw {other!r}. Copy the exact word or name printed in the image. Reply with ONLY that single word, nothing else."""

_TEXT_RETRY_CUE = re.compile(r"\b(stamp\w*|overprint\w*|crossed out|illegible|unclear|poster|plat\b|sign\b|notice|margin|carved|engraved)\b", re.I)
_CLOCK_CUE = re.compile(
    r"\b(?:wall\s+clock|clock\s+face|clock\s+tower|grandfather\s+clock|alarm\s+clock|pocket\s+watch|wristwatch|"
    r"analog\s+clock|clock\s+(?:with|showing|shows|reads|reading|hands|on\s+the)|shows?\s+the\s+time)\b",
    re.I,
)
_NO_CLOCK_REPLY = re.compile(r"\b(?:no\s+clock|no\s+(?:traditional|standard|legible|analog)\s+clock)\b", re.I)
_NUM_TOK = re.compile(r"[A-Za-z0-9$£€#]+(?:[-–/:.,°'][A-Za-z0-9$£€°%]+)*")
_PROP_TOK = re.compile(r"\b[A-Z][a-z]{3,}\b")
_OCR_GARBLE_NUM = re.compile(r"(?:[0-9]l|^l[0-9]|[0-9]\.[lI]|:[0-9]*O|[0-9.]O[0-9]|^dl[0-9]|T\d+e$|/[A-Z]l$)")


def tokens(text):
    return re.findall(r"[^\W_]{3,}", text.casefold())


def _join_strips(chunks):
    """Join overlapping vertical strips, dropping duplicated lines at strip boundaries."""
    if len(chunks) <= 1:
        return "\n\n".join(chunks)
    out = chunks[0].splitlines()
    for ch in chunks[1:]:
        nxt = ch.splitlines()
        tail = [i for i, l in enumerate(out) if l.strip()][-6:]
        head = [i for i, l in enumerate(nxt) if l.strip()][:6]
        drop = 0
        for hi in head:
            hl = re.sub(r"\W+", " ", nxt[hi].casefold()).strip()
            if len(hl) < 12:
                continue
            if any(difflib.SequenceMatcher(None, re.sub(r"\W+", " ", out[ti].casefold()).strip(), hl).ratio() > 0.72 for ti in tail):
                drop = hi + 1
        out.append("")
        out.extend(nxt[drop:])
    return "\n".join(out)


def _clean_figure_text(text, page_status):
    """Keep genuine captions and vector-chart text; drop noisy RapidOCR artefacts and digit-soup before prompting or storing."""
    if not text:
        return ""
    lines = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        non_space = sum(not c.isspace() for c in line)
        letters = sum(c.isalpha() for c in line)
        # Drop halftone digit-soup (e.g. '004 31 35633 04 26822...')
        if len(line) > 120 and letters < 0.25 * max(1, non_space):
            continue
        # On scanned pages, '|'-separated runs inside a figure box come from fast OCR on a picture, not a text layer.
        if page_status != "text" and " | " in line:
            continue
        # Drop tiny isolated OCR noise lines (e.g. 'm', 'i', '目 | 目=', '田 | LL', 'ST | RING F')
        if " | " in line:
            parts = [p.strip() for p in line.split(" | ") if p.strip()]
            good = [p for p in parts if len(p) >= 2 and any(("a" <= c.lower() <= "z") or c.isdigit() for c in p)
                    and not (len(p) == 2 and p.isalpha() and p[0] == p[1])]
            if not good:
                continue
            # Keep vector-chart labels (many clean parts), skip short 1-2 fragment bitmap OCR guesses like '1061 | DK' or 'ST | RING F'
            if len(good) <= 2 and all(len(p) <= 10 for p in good) and not any(len(p) >= 6 and p.isalpha() for p in good):
                continue
            line = " | ".join(good)
        elif len(line) <= 2 and not line.isdigit():
            continue
        lines.append(line)
    return "\n".join(lines)


def _split_halves(png):
    """Return [top, bottom] or [left, right] overlapping PNG halves for a close text read."""
    from PIL import Image
    try:
        im = Image.open(io.BytesIO(png)).convert("RGB")
    except Exception:
        return [png]
    w, h = im.size
    crops = (im.crop((0, 0, w, int(h * 0.55))), im.crop((0, int(h * 0.45), w, h))) if h >= w else (
        im.crop((0, 0, int(w * 0.55), h)), im.crop((int(w * 0.45), 0, w, h)))
    out = []
    for c in crops:
        buf = io.BytesIO()
        c.save(buf, "PNG")
        out.append(buf.getvalue())
    return out


def _split_quads(png):
    """Return 4 overlapping 55% quadrant PNGs for zoomed reading of small details such as clock hands."""
    from PIL import Image
    try:
        im = Image.open(io.BytesIO(png)).convert("RGB")
    except Exception:
        return [png]
    w, h = im.size
    crops = (
        im.crop((0, 0, int(w * 0.55), int(h * 0.55))),
        im.crop((int(w * 0.45), 0, w, int(h * 0.55))),
        im.crop((0, int(h * 0.45), int(w * 0.55), h)),
        im.crop((int(w * 0.45), int(h * 0.45), w, h)),
    )
    out = []
    for c in crops:
        buf = io.BytesIO()
        c.save(buf, "PNG")
        out.append(buf.getvalue())
    return out


def _smooth_figure_png(png):
    """Anti-alias speckled 1-bit scanned figure crops before vision prompting; leaves clean images untouched."""
    from PIL import Image
    try:
        im = Image.open(io.BytesIO(png)).convert("RGB")
    except Exception:
        return png
    clean = _smooth_speckled(im, dpi=200)
    if clean is im:
        return png
    buf = io.BytesIO()
    clean.save(buf, "PNG")
    return buf.getvalue()


def stuck(text):
    """Does the model write exactly the same over and over? Returns the text up to there, else None. Rows of a table differ at least in a number."""
    step = len(text) - 60 - text.rfind(text[-60:], 0, len(text) - 1)
    far = max(480, 4 * step)
    if step > len(text) - 60 or len(text) < far + step or text[-far:] != text[-far - step:-step]:
        return None
    start = len(text) - far - step
    while start and text[start - 1] == text[start - 1 + step]:
        start -= 1
    return text[:start + step]


def transcribe(chat, pictures, limit, parts=1):
    """Returns (text, did it come to an end by itself) for a page in one or more pictures."""
    out, fine = [], True
    for picture in pictures:
        ended = True

        def check(text, n):
            nonlocal ended
            cut = stuck(text)
            ended = cut is None and n < limit - 5
            return cut
        text = chat.ask([{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(picture).decode()}},
                                                      {"type": "text", "text": SCAN_ASK}]}], max_tokens=limit, check=check) or ""
        fine = fine and ended
        if not re.fullmatch(r"\W*no text\W*", text, re.I):
            out.append(text.strip())
    if parts > 1 and len(out) > 1:
        # Join vertical strips within each column with boundary-line deduplication, then join columns.
        cols = [_join_strips(out[k:k + parts]) for k in range(0, len(out), parts)]
        return "\n\n".join(cols), fine
    return "\n\n".join(out), fine


def _norm_num(t):
    return t.replace(",", "").replace("°", "").replace("–", "-").replace("—", "-").strip(".,;:()[]\"'").casefold()


def _num_spans(text):
    out = []
    for m in _NUM_TOK.finditer(text):
        raw = m.group(0)
        s = raw.strip(".,;:()[]\"'")
        if any(c.isdigit() for c in s):
            lead = raw.find(s)
            out.append((s, m.start() + lead, m.start() + lead + len(s)))
    return out


def _local_words(text, start, end):
    window = text[max(0, start - 36):start] + " " + text[end:min(len(text), end + 36)]
    return set(re.findall(r"[a-z]{3,}", window.casefold()))


def _similar_num(rt, gt, local_sim):
    nrt, ngt = _norm_num(rt), _norm_num(gt)
    if nrt == ngt:
        return False
    # Ignore fast OCR reading currency symbols as a leading digit (e.g. '50.54' vs '$0.54').
    if ngt.startswith(("$", "£", "€")) and not nrt.startswith(("$", "£", "€")) and nrt[1:] == ngt[1:]:
        return False
    # Punctuation-only differences: keep time colon vs dot/dash (7:30 vs 7.30) and dropped decimals ($1.10 vs $110).
    if re.sub(r"[^a-z0-9]", "", nrt) == re.sub(r"[^a-z0-9]", "", ngt):
        if re.fullmatch(r"\d{1,2}:\d{2}", nrt) and re.fullmatch(r"\d{1,2}[.-]\d{2}", ngt):
            return True
        return bool(re.search(r"\d\.\d", nrt) and "." not in ngt)
    if abs(len(nrt) - len(ngt)) > 1:
        return False
    if len(nrt) == 2 and len(ngt) == 2:
        return local_sim >= 0.5 and nrt.isdigit() and ngt.isdigit() and (nrt[0] == ngt[0] or nrt[1] == ngt[1])
    if len(nrt) < 3 or len(ngt) < 3:
        return False
    sm = difflib.SequenceMatcher(None, nrt, ngt)
    dist = sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag != "equal")
    if dist > 2 or (len(nrt) == 3 and dist > 1):
        return False
    return sm.ratio() >= 0.60


def _find_number_disagreements(runs, text, pw, ph, limit=8):
    """Find numeric/code tokens where fast OCR and vision transcription disagree at the same local context."""
    g_lines = text.splitlines()
    g_spans = [_num_spans(gl) for gl in g_lines]
    g_norm = {_norm_num(tok) for spans in g_spans for tok, _, _ in spans}
    g_words_per_line = [set(re.findall(r"[a-z]{3,}", gl.casefold())) for gl in g_lines]
    found, seen_spans = [], set()
    for x0, y0, x1, y1, r_line in runs:
        r_words = set(re.findall(r"[a-z]{3,}", r_line.casefold()))
        r_spans = _num_spans(r_line)
        r_line_norm = {_norm_num(tok) for tok, _, _ in r_spans}
        for rt, rs, re_ in r_spans:
            if _OCR_GARBLE_NUM.search(rt):
                continue
            nrt = _norm_num(rt)
            if nrt in g_norm or rt in text or nrt in text.casefold():
                continue
            r_loc = _local_words(r_line, rs, re_)
            best, best_sc = None, -1.0
            for li, gl in enumerate(g_lines):
                if not gl.strip():
                    continue
                contain = len(r_words & g_words_per_line[li]) / len(r_words) if r_words else 0.0
                if r_words and contain < 0.45 and len(nrt) < 6:
                    continue
                for gt, gs, ge in g_spans[li]:
                    ngt = _norm_num(gt)
                    if ngt in r_line_norm:
                        continue
                    g_loc = _local_words(gl, gs, ge)
                    local_sim = len(r_loc & g_loc) / len(r_loc) if r_loc else 0.0
                    if not r_words and len(nrt) < 5:
                        continue
                    if not _similar_num(rt, gt, local_sim):
                        continue
                    sc = local_sim * 3.0 + contain * 1.5 + difflib.SequenceMatcher(None, nrt, ngt).ratio()
                    if sc > best_sc:
                        best_sc = sc
                        best = (li, gs, ge, gt)
            if not best:
                continue
            li, gs, ge, gt = best
            if (li, gs, ge) in seen_spans:
                continue
            seen_spans.add((li, gs, ge))
            # Tight ~2.5:1 zoomed box around the token inside the OCR line so the vision model sees full detail.
            frac = (rs + len(rt) / 2.0) / max(1, len(r_line))
            cx = x0 + (x1 - x0) * frac
            lh = max(12.0, y1 - y0)
            pad_y = max(16.0, lh * 1.5)
            half_w = max(90.0, pad_y * 2.6, len(rt) * lh * 0.9)
            box = [max(0.0, cx - half_w), max(0.0, y0 - pad_y), min(pw, cx + half_w), min(ph, y1 + pad_y)]
            found.append((li, gs, ge, gt, rt, box))
            if len(found) >= limit:
                return found
    return found


def _find_name_disagreements(runs, text, pw, ph, limit=4):
    """Find Title-Case proper nouns where clean fast OCR and vision transcription disagree at the same local context."""
    g_low = text.casefold()
    g_lines = text.splitlines()
    found, seen_spans = [], set()
    for x0, y0, x1, y1, r_line in runs:
        if any(_OCR_GARBLE_NUM.search(w) for w in r_line.split()):
            continue
        r_low = r_line.casefold()
        for m in _PROP_TOK.finditer(r_line):
            rw = m.group(0)
            if rw.casefold() in g_low:
                continue
            r_loc = _local_words(r_line, m.start(), m.end())
            if len(r_loc) < 2:
                continue
            best, best_sc = None, -1.0
            for li, gl in enumerate(g_lines):
                for gm in _PROP_TOK.finditer(gl):
                    gw = gm.group(0)
                    if rw.casefold() == gw.casefold() or gw.casefold() in r_low:
                        continue
                    if g_low.count(gw.casefold()) > 1:
                        continue
                    sm = difflib.SequenceMatcher(None, rw.casefold(), gw.casefold())
                    dist = sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag != "equal")
                    if dist > 2 or sm.ratio() < 0.65:
                        continue
                    g_loc = _local_words(gl, gm.start(), gm.end())
                    lsim = len(r_loc & g_loc) / len(r_loc)
                    if lsim >= 0.75:
                        sc = lsim * 2.0 + sm.ratio()
                        if sc > best_sc:
                            best_sc = sc
                            best = (li, gm.start(), gm.end(), gw)
            if not best:
                continue
            li, gs, ge, gw = best
            if (li, gs, ge) in seen_spans:
                continue
            seen_spans.add((li, gs, ge))
            frac = (m.start() + len(rw) / 2.0) / max(1, len(r_line))
            cx = x0 + (x1 - x0) * frac
            lh = max(12.0, y1 - y0)
            pad_y = max(16.0, lh * 1.5)
            half_w = max(90.0, pad_y * 2.6, len(rw) * lh * 0.9)
            box = [max(0.0, cx - half_w), max(0.0, y0 - pad_y), min(pw, cx + half_w), min(ph, y1 + pad_y)]
            found.append((li, gs, ge, gw, rw, box))
            if len(found) >= limit:
                return found
    return found


def _verify_numbers(chat, reader, page_idx, text, runs, pw, ph, score=1.0):
    """Cross-check disagreeing numbers (and high-confidence proper nouns) between fast OCR and vision transcription with zoomed crops."""
    disagreements = [(d, False) for d in _find_number_disagreements(runs, text, pw, ph)]
    if score >= 0.95:
        disagreements += [(d, True) for d in _find_name_disagreements(runs, text, pw, ph)]
    if not disagreements:
        return text
    lines = text.splitlines()
    edits = collections.defaultdict(list)
    for (li, gs, ge, gt, rt, box), is_name in disagreements:
        try:
            png, _ = reader.crop(page_idx, box, False, 900)
        except ReaderError:
            continue
        prompt = (VERIFY_NAME_ASK if is_name else VERIFY_NUMBER_ASK).format(seen=gt, other=rt)
        ans = (chat.ask([{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}},
            {"type": "text", "text": prompt}]}], max_tokens=24) or "").strip()
        if is_name:
            cand = (re.findall(r"[A-Za-z]+", ans) or [""])[0]
            if cand.casefold() != rt.casefold():
                continue
            chosen = rt
        else:
            # Extract the first numeric token from the reply in case the model appended units like "P.M."
            cand = next((tok for tok, _, _ in _num_spans(ans)), ans.strip("`'\"., "))
            nc, nr, ng = _norm_num(cand), _norm_num(rt), _norm_num(gt)
            if not nc or nc == ng:
                continue
            if nc == nr:
                chosen = rt
            elif abs(len(nc) - len(nr)) <= 1 and difflib.SequenceMatcher(None, nc, nr).ratio() >= 0.7:
                chosen = cand
            else:
                continue
        edits[li].append((gs, ge, chosen))
    for li, spans in edits.items():
        line = lines[li]
        for gs, ge, chosen in sorted(spans, reverse=True):
            line = line[:gs] + chosen + line[ge:]
        lines[li] = line
    return "\n".join(lines)


def _scan_plan(old, score, runs_row):
    """Choose (parts, gaps, tilt) for close reading of one scanned page."""
    parts, gaps, tilt = 1, [], 0.0
    pw, ph = (runs_row[1], runs_row[2]) if runs_row else (612.0, 792.0)
    if len(old) > 4500:  # a newspaper or dense multi-column page has too much on it for one look
        tilt, gaps = layout.columns(json.loads(runs_row[0]), pw, ph) if runs_row else (0.0, [])
        parts = min(4, 1 + len(old) // (len(gaps) + 1) // 4500)
    elif score < 0.85 and len(old) >= 200:
        parts = 4 if len(old) > 2500 else 3
    return parts, gaps, tilt


class _TableParser(HTMLParser):
    """Minimal HTML <table> parser converting GLM-OCR Table Recognition output to rows of cell strings."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables, self._rows, self._row, self._cell = [], None, None, None

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag == "table":
            self._rows = []
        elif tag == "tr" and self._rows is not None:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []
        elif tag == "br" and self._cell is not None:
            self._cell.append(" ")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(" ".join("".join(self._cell).split()).replace("|", "\\|"))
            self._cell = None
        elif tag == "tr" and self._row is not None and self._rows is not None:
            if any(self._row):
                self._rows.append(self._row)
            self._row = None
        elif tag == "table" and self._rows is not None:
            if self._rows:
                self.tables.append(self._rows)
            self._rows = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def html_tables_to_markdown(raw):
    """Convert HTML <table> blocks in OCR output into Markdown tables."""
    if not raw or "<table" not in raw.lower():
        return []
    parser = _TableParser()
    parser.feed(raw)
    out = []
    for rows in parser.tables:
        ncols = max(len(r) for r in rows)
        if ncols < 2:
            continue
        padded = [r + [""] * (ncols - len(r)) for r in rows]
        lines = [
            "| " + " | ".join(padded[0]) + " |",
            "| " + " | ".join(["---"] * ncols) + " |",
            *("| " + " | ".join(r) + " |" for r in padded[1:]),
        ]
        out.append("\n".join(lines))
    return out


def _merge_text_and_table(text_out, table_raw, top_first=False):
    """Merge missing tables from Table Recognition into Text Recognition output without duplicating existing text."""
    tables = html_tables_to_markdown(table_raw)
    if not tables:
        return text_out
    have = set(re.findall(r"[a-z0-9]{2,}", (text_out or "").casefold()))
    extra = []
    for tbl in tables:
        toks = re.findall(r"[a-z0-9]{2,}", tbl.casefold())
        if not toks:
            continue
        overlap = sum(1 for t in toks if t in have) / len(toks)
        if overlap < 0.75:
            extra.append(tbl)
            have.update(toks)
    if not extra:
        return text_out
    merged_tbl = "\n\n".join(extra)
    if not (text_out or "").strip():
        return merged_tbl
    return f"{merged_tbl}\n\n{text_out.strip()}" if top_first else f"{text_out.strip()}\n\n{merged_tbl}"


def _unseen_word_share(cand_text, ref_text):
    """Share of >=4-letter words in cand_text absent from ref_text (allowing 1-2 char OCR slips).
    Catches LLM hallucinations on degraded scans while tolerating minor spelling corrections."""
    cw = re.findall(r"[a-z]{4,}", (cand_text or "").casefold())
    if not cw:
        return 0.0
    rw = set(re.findall(r"[a-z]{4,}", (ref_text or "").casefold()))
    if not rw:
        return 1.0
    unseen = 0
    for w in cw:
        if w in rw:
            continue
        if any(abs(len(w) - len(r)) <= 2 and difflib.SequenceMatcher(None, w, r).ratio() >= 0.78 for r in rw):
            continue
        unseen += 1
    return unseen / len(cw)


def _is_looping(text):
    after = collections.Counter(tokens(text))
    return bool(after and max(after.values()) > 60 and max(after.values()) > 0.2 * sum(after.values()))


_OCR_DICE_DL = re.compile(r"\b(\d*)[dD][lI](00|0|2)\b")
_OCR_DICE_LD = re.compile(r"\b[lI][dD](4|6|8|10|12|20|100)\b")
_OCR_MID_L = re.compile(r"(?<=\d)[lI](?=\d)")
_OCR_MID_O = re.compile(r"(?<=\d)[oO](?=\d)")


def _normalize_ocr_tokens(text):
    """Fix unambiguous OCR letter-digit confusions inside dice notation and numbers (e.g. dl2 -> d12, ld6 -> 1d6, 5o00 -> 5000).
    Returns (fixed_text, count)."""
    if not text:
        return text, 0
    total = 0
    text, n = _OCR_DICE_DL.subn(r"\g<1>d1\2", text)
    total += n
    text, n = _OCR_DICE_LD.subn(r"1d\1", text)
    total += n
    text, n = _OCR_MID_L.subn("1", text)
    total += n
    text, n = _OCR_MID_O.subn("0", text)
    total += n
    return text, total


def _count_md_tables(text):
    """Count distinct contiguous Markdown pipe-table blocks in text."""
    n, in_tbl = 0, False
    for raw in (text or "").splitlines():
        is_row = raw.strip().startswith("|")
        if is_row and not in_tbl:
            n += 1
        in_tbl = is_row
    return n


def _needs_table_fallback(ocr_text, expected_tables=1):
    """True when GPU OCR on a ruled-table page dropped all tables, dropped one of multiple tables,
    flattened consecutive numbered table rows onto one line, or stripped pipes from >= 3 sequential numbered rows."""
    n_md = _count_md_tables(ocr_text)
    if n_md == 0 or n_md < max(1, expected_tables):
        return True
    # Check non-table lines for flattened sequential rows (e.g. '7 Gilded Mermaid 8 Hungry Lantern 9 Wobbly Gannet')
    # or >= 3 consecutive bare numbered non-table rows (e.g. '12 ... \n 13 ... \n 14 ...').
    seq_lines, prev_num = 0, None
    for raw in (ocr_text or "").splitlines():
        s = raw.strip()
        if not s:
            continue
        if s.startswith("|"):
            seq_lines, prev_num = 0, None
            continue
        # Flattened row check: 3 consecutive integers k, k+1, k+2 on the same line separated by short cell labels
        nums = [(int(m.group(1)), m.start()) for m in re.finditer(r"(?:^|\s)(\d{1,2})\s+(?=[A-Za-z])", s)]
        if len(nums) >= 3:
            run = 1
            for (a, pa), (b, pb) in zip(nums, nums[1:]):
                if b == a + 1 and 4 <= pb - pa <= 65:
                    run += 1
                    if run >= 3:
                        return True
                else:
                    run = 1
        # Bare sequential numbered row check across lines
        m = re.match(r"^(\d{1,2})\s+\S", s)
        if m:
            val = int(m.group(1))
            if prev_num is not None and val == prev_num + 1:
                seq_lines += 1
                if seq_lines >= 3:
                    return True
            else:
                seq_lines = 1
            prev_num = val
        else:
            seq_lines, prev_num = 0, None
    return False


def _clean_pic_ocr(raw):
    """Clean GPU OCR output from a picture crop into a single pipe-separated label line, dropping fences and tiny noise."""
    if not raw or not raw.strip():
        return ""
    if re.fullmatch(r"\W*no text\W*", raw.strip(), re.I):
        return ""
    out, seen = [], set()
    for line in raw.splitlines():
        s = re.sub(r"\$?\\textcircled\{([^}]+)\}\$?", r"\1", line)
        s = re.sub(r"<[^>]+>", " ", s).strip()
        if not s or s.startswith("```") or re.fullmatch(r"[-*_=|`~•·.]+", s):
            continue
        s = " ".join(s.replace("|", " ").split())
        if len(s) < 2:
            continue
        # Drop isolated 1-3 digit artifacts (e.g. "100" on a textless photo) and non-alphanumeric symbol noise.
        if re.fullmatch(r"\d{1,3}", s):
            continue
        alnum = sum(c.isalnum() for c in s)
        if alnum < 2 or alnum / max(1, len(s.replace(" ", ""))) < 0.45:
            continue
        # Drop pure non-Latin garbage (e.g. CJK hallucination on blurry textures).
        latin_or_num = sum(("a" <= c.lower() <= "z") or c.isdigit() for c in s)
        if latin_or_num < 2:
            continue
        key = s.casefold()
        if key not in seen:
            seen.add(key)
            out.append(s)
    if not out:
        return ""
    joined = " | ".join(out)
    # Require at least one real 3+ char word/code across the whole label line so stray 2-char blips don't pollute photos.
    if not re.search(r"[A-Za-z]{3,}|[A-Za-z]\d+|\d[A-Za-z]|[£$€]\d|\d{4}", joined):
        return ""
    return joined[:1200]


def ocr_pictures(store, ocr, doc, progress=lambda done, total, what: None, stop=None):
    """Phase A (alongside ocr_scans, zero extra peak VRAM): read printed labels inside clean bitmap picture crops with GPU OCR."""
    path = store.db.execute("SELECT path FROM docs WHERE id = ?", (doc,)).fetchone()[0]
    if "pictures" in store.finished(doc, "step"):
        return
    todo = store.db.execute("SELECT page, box FROM passages WHERE doc = ? AND kind = 'picture' ORDER BY id", (doc,)).fetchall()
    if not todo:
        return
    had = set(store.finished(doc, "pic_ocr")) | set(store.finished(doc, "picture"))
    pending = [(pg, box) for pg, box in todo if f"{pg} {box}" not in had]
    if not pending:
        return
    from PIL import Image
    check = lambda txt, _n: stuck(txt)
    with Reader(path) as reader:
        for n, (page, box) in enumerate(pending, 1):
            # Skip figures that already carry embedded PDF vector labels from ingest.
            old = store.db.execute("SELECT text FROM passages WHERE doc = ? AND page = ? AND kind = 'figure' AND box = ?", (doc, page, box)).fetchone()
            old_txt = old[0] if old else ""
            if old_txt and any(" | " in l and len(l) >= 20 for l in old_txt.splitlines()):
                store.finish(doc, "pic_ocr", f"{page} {box}", "")
                progress(n, len(pending), "reading picture labels")
                continue
            try:
                png, _ = reader.crop(page - 1, json.loads(box), False, 1000)
                im = Image.open(io.BytesIO(png)).convert("RGB")
            except (ReaderError, Exception):
                store.finish(doc, "pic_ocr", f"{page} {box}", "")
                continue
            # Skip heavily speckled/noisy 1-bit scans where OCR hallucinates fake street/place names on map textures.
            if layout.noise_ratio(im) >= 0.005:
                store.finish(doc, "pic_ocr", f"{page} {box}", "")
                progress(n, len(pending), "reading picture labels")
                continue
            w, h = im.size
            # Split wide landscape figures (e.g. side-by-side bays/diagrams) into 2 overlapping halves to keep small labels sharp and avoid cross-column confusion.
            crops = [im.crop((0, 0, int(w * 0.56), h)), im.crop((int(w * 0.44), 0, w, h))] if (w >= 1.20 * h and w >= 700) else [im]
            parts = []
            for c in crops:
                buf = io.BytesIO()
                c.save(buf, "JPEG", quality=88)
                out = (ocr.read(buf.getvalue(), prompt="Text Recognition:", max_tokens=400, stop=stop, check=check) or "").strip()
                if out:
                    parts.append(out)
            cleaned = _clean_pic_ocr("\n".join(parts))
            store.finish(doc, "pic_ocr", f"{page} {box}", cleaned)
            progress(n, len(pending), "reading picture labels")


def ocr_scans(store, ocr, doc, progress=lambda done, total, what: None, stop=None):
    """Phase A: read every scanned page of doc with the dedicated GPU OCR model and save results + geometry in work('ocr')."""
    path = store.db.execute("SELECT path FROM docs WHERE id = ?", (doc,)).fetchone()[0]
    todo = [pg for (pg,) in store.db.execute("SELECT page FROM pages WHERE doc = ? AND close = 1 ORDER BY page", (doc,)).fetchall()]
    if not todo:
        return
    had = set(store.finished(doc, "ocr")) | set(store.finished(doc, "scan"))
    pending = [pg for pg in todo if str(pg) not in had]
    if not pending:
        return
    check = lambda txt, _n: stuck(txt)
    with Reader(path) as reader:
        for n, page in enumerate(pending, 1):
            try:
                info = reader.scan_info(page - 1)
            except ReaderError:
                continue
            parts = []
            for jpg in info["jpegs"]:
                out = (ocr.read(jpg, prompt="Text Recognition:", max_tokens=2400, stop=stop, check=check) or "").strip()
                if out and not re.fullmatch(r"\W*no text\W*", out, re.I):
                    parts.append(out)
            glm_text = "\n\n".join(parts)
            lboxes = info["line_boxes"]
            low_yield = len(lboxes) >= 8 and (len(glm_text) / len(lboxes)) < 22
            if info["has_table"] or low_yield:
                tbl_parts = []
                for jpg in info["jpegs"]:
                    tout = (ocr.read(jpg, prompt="Table Recognition:", max_tokens=2400, stop=stop, check=check) or "").strip()
                    if tout:
                        tbl_parts.append(tout)
                if tbl_parts:
                    glm_text = _merge_text_and_table(glm_text, "\n".join(tbl_parts), top_first=info["table_top"])
            glm_text, _ = _normalize_ocr_tokens(glm_text)
            rec = {
                "text": glm_text,
                "has_table": bool(info["has_table"]),
                "table_count": int(info.get("table_count", int(bool(info["has_table"])))),
                "noisy": bool(info["noisy"]),
                "gaps": list(info["gaps"]),
                "tilt": float(info["tilt"]),
                "line_boxes": [list(b) for b in lboxes],
            }
            store.finish(doc, "ocr", page, json.dumps(rec, ensure_ascii=False))
            progress(n, len(pending), "reading scans")


def _passage_box(text, aligned):
    """Bounding box for one passage on a scanned page, from its geometry-aligned line runs."""
    if not aligned:
        return [0, 0, 0, 0]
    found = places.find(text, aligned)
    if found:
        return [
            round(min(b[0] for b in found), 1),
            round(min(b[1] for b in found), 1),
            round(max(b[2] for b in found), 1),
            round(max(b[3] for b in found), 1),
        ]
    want = set(tokens(text))
    if want:
        best = max(aligned, key=lambda r: len(set(tokens(r[1])) & want), default=None)
        if best and (set(tokens(best[1])) & want):
            return list(best[0])
    return [0, 0, 0, 0]


def rescan(store, embedder, chat, doc, progress=lambda done, total, what: None, pack=Pack(), ocr=None):
    """Phase B: combine GPU OCR with gated clean-table vision reading (Option 2b), align lines to geometry boxes, and index."""
    if ocr is not None:
        ocr_scans(store, ocr, doc, progress)
    path, title = store.db.execute("SELECT path, title FROM docs WHERE id = ?", (doc,)).fetchone()
    todo = store.db.execute("SELECT page, text, score, width, height FROM pages WHERE doc = ? AND close = 1 ORDER BY page", (doc,)).fetchall()
    if not todo:
        return
    ocr_had, had = store.finished(doc, "ocr"), store.finished(doc, "scan")
    blocks, line_boxes_by_page = {}, {}
    with Reader(path) as reader:
        for n, (page, old, score, pw, ph) in enumerate(todo, 1):
            pw, ph = pw or 612.0, ph or 792.0
            if str(page) in ocr_had:
                try:
                    line_boxes_by_page[page] = json.loads(ocr_had[str(page)]).get("line_boxes") or []
                except ValueError:
                    pass
            if str(page) in had:  # read before the app was closed
                if had[str(page)]:
                    blocks[page] = document.from_markdown(had[str(page)])
                continue
            if str(page) in ocr_had:
                rec = json.loads(ocr_had[str(page)])
                ocr_text, _ = _normalize_ocr_tokens(rec.get("text") or "")
                has_table = bool(rec.get("has_table"))
                table_count = int(rec.get("table_count", int(has_table)))
                noisy = bool(rec.get("noisy"))
                gaps = rec.get("gaps") or []
                tilt = float(rec.get("tilt") or 0.0)
                lboxes = rec.get("line_boxes") or []
                line_boxes_by_page[page] = lboxes
                text = ocr_text
                # Option 2b: vision-chat fallback ONLY on non-noisy real ruled-table pages where GPU OCR missed or flattened a table,
                # gated by '|' table output and <= 6% unseen words vs GPU OCR.
                if chat.sees and has_table and not noisy and _needs_table_fallback(ocr_text, table_count):
                    try:
                        chat_txt, fine = transcribe(chat, reader.scan(page - 1, 1, gaps, tilt), 2400, parts=1)
                        if not fine:
                            chat_txt, fine = transcribe(chat, reader.scan(page - 1, 2, gaps, tilt), 2400, parts=2)
                    except ReaderError:
                        chat_txt = ""
                    if chat_txt.strip() and "|" in chat_txt and not _is_looping(chat_txt):
                        ocr_words = re.findall(r"[a-z]{4,}", ocr_text.casefold())
                        prose_chat = "\n".join(l for l in chat_txt.splitlines() if not l.strip().startswith("|"))
                        u_check = _unseen_word_share(prose_chat, ocr_text) if len(chat_txt) > 1.20 * max(1, len(ocr_text)) else _unseen_word_share(chat_txt, ocr_text)
                        if len(ocr_words) < 5 or u_check <= 0.06:
                            if lboxes and ocr_text.strip():
                                ocr_runs = [[*b, t] for b, t in layout.align_text_to_boxes(ocr_text, lboxes)]
                                chat_txt = _verify_numbers(chat, reader, page - 1, chat_txt, ocr_runs, pw, ph, score=0.96)
                            text, _ = _normalize_ocr_tokens(chat_txt)
                # Restore Markdown heading markers (# / ##) from physical line-box heights when plain-text OCR omitted them.
                if text.strip() and lboxes:
                    text = layout.restore_scan_headings(text, lboxes)
                good = bool(text.strip()) and not _is_looping(text)
                if good:
                    blocks[page] = document.from_markdown(text)
                store.finish(doc, "scan", page, text if good else "")
                progress(n, len(todo), "reading scans closely")
                continue
            # Fallback when ocr_scans was not run (e.g. without an OCR model folder).
            try:
                if hasattr(reader, "scan_info"):
                    info = reader.scan_info(page - 1)
                    gaps, tilt, lboxes, noisy = info["gaps"], info["tilt"], info["line_boxes"], info["noisy"]
                else:
                    gaps, tilt, lboxes, noisy = [], 0.0, [], False
                line_boxes_by_page[page] = lboxes
                parts = 3 if noisy else 1
                text, fine = transcribe(chat, reader.scan(page - 1, parts, gaps, tilt), 2400, parts=parts)
                if not fine:
                    text, fine = transcribe(chat, reader.scan(page - 1, parts + 1, gaps, tilt), 2400, parts=parts + 1)
            except ReaderError:
                continue
            good = bool(text.strip()) and not _is_looping(text)
            if good:
                blocks[page] = document.from_markdown(text)
            store.finish(doc, "scan", page, text if good else "")
            progress(n, len(todo), "reading scans closely")
    ends = collections.Counter(document._key(b.text) for p in blocks.values() for b in {id(b): b for b in p[:1] + p[-1:]}.values() if b.text)
    for page, p in blocks.items():  # running headers and page numbers
        while p and p[-1].kind != "table" and (ends[document._key(p[-1].text)] > 2 or document.PAGE_NUMBER.fullmatch(p[-1].text.casefold())):
            p.pop()
        while p and p[0].kind != "table" and (ends[document._key(p[0].text)] > 2 or document.PAGE_NUMBER.fullmatch(p[0].text.casefold())):
            p.pop(0)
    for page, p in blocks.items():  # a table that goes on at the top of this page gets its header row back
        last = blocks.get(page - 1) or [None]
        a, b = last[-1], p[0] if p else None
        if a and b and a.kind == b.kind == "table" and a.header and len(a.rows[0]) == len(b.rows[0]):
            if [c.casefold() for c in b.rows[0]] != [c.casefold() for c in a.rows[0]]:
                b.rows.insert(0, a.rows[0])
            b.header = True
    for page, made in zip(blocks, document.passages(blocks, blocks)):
        final_text = document.page_text(blocks[page])
        lboxes = line_boxes_by_page.get(page) or []
        aligned = layout.align_text_to_boxes(final_text, lboxes) if lboxes else []
        if aligned:
            store.add_lines(doc, page, aligned)
        items = [(kind, section, text, _passage_box(text, aligned)) for kind, section, text, _ in made]
        vecs = embedder.texts([(title, f"{s}\n{t}" if s else t) for _, s, t, _ in items]) if items else []
        store.set_entities(doc, page, pack.entities(blocks[page]))
        store.replace_page(doc, page, final_text, "read closely", [(page, *i, v) for i, v in zip(items, vecs)])
    with store.writing() as db:
        db.execute("UPDATE pages SET close = 0 WHERE doc = ? AND close = 1", (doc,))


def card(store, embedder, chat, doc):
    """A summary of the document from its first pages and its headings."""
    title, path = store.db.execute("SELECT title, path FROM docs WHERE id = ?", (doc,)).fetchone()
    start = "\n\n".join(t for (t,) in store.db.execute("SELECT text FROM pages WHERE doc = ? ORDER BY page LIMIT 3", (doc,)))[:5000]
    sections = []
    for (s,) in store.db.execute("SELECT section FROM passages WHERE doc = ? AND section != '' ORDER BY id", (doc,)):
        if s not in sections:
            sections.append(s)
    heads = "\n".join(s.rpartition(" > ")[2] for s in sections)[:4000]
    nameless = title == re.split(r"[\\/]", path)[-1].rpartition(".")[0]  # nothing better than the name of the file was found
    first_page = store.db.execute("SELECT status, text FROM pages WHERE doc = ? ORDER BY page LIMIT 1", (doc,)).fetchone()
    scanned_p1 = bool(first_page and first_page[0] in ("ocr", "image-only"))
    h1 = next((m.group(1).strip() for m in [re.match(r"^#\s+(.+)", l.strip()) for l in first_page[1].splitlines()[:6]] if m), "") if scanned_p1 else ""
    prompt_title = h1[:200] if (nameless and h1 and len(h1) >= 6) else title
    out = chat.ask([{"role": "user", "content": f"File title: {prompt_title}\n\nFirst pages:\n{start}\n\nHeadings:\n{heads}\n\n{CARD_ASK}"}], CARD, 500)
    if (year := re.match(r"\s*(\d{4})", out["date"])) and year[1] not in f"{start}\n{heads}":
        out["date"] = ""  # a date the document does not carry (ux-3: a 1926 survey labelled 1986); the page's printed date or the file name's year stands in
    if out["title"].strip() and (nameless or scanned_p1):
        cand = " ".join(out["title"].split())[:200]
        # On a scanned document whose page 1 carries an explicit top-level H1 heading, never let the card replace it with a body line or sub-item heading.
        if h1 and len(h1) >= 6 and cand.casefold() not in h1.casefold() and h1.casefold() not in cand.casefold():
            if not any(w in cand.casefold() for w in re.findall(r"[a-z]{4,}", h1.casefold())[:2]):
                cand = out["title"] = h1[:200]
        title = cand
    text = f"{out['title']}. {out['kind']}. {out['about']} Topics: {', '.join(out['topics'])}."
    with store.writing():
        store.db.execute("UPDATE docs SET card = ?, dated = ?, title = ? WHERE id = ?", (json.dumps(out, ensure_ascii=False), out["date"], title, doc))
    store.replace_passage(doc, 1, "card", "", text, [0, 0, 0, 0], embedder.texts([(title, text)])[0])


def pictures(store, embedder, chat, doc, progress=lambda done, total, what: None):
    """Give each picture a description that can be searched like text."""
    path, title = store.db.execute("SELECT path, title FROM docs WHERE id = ?", (doc,)).fetchone()
    todo = store.db.execute("SELECT page, section, box FROM passages WHERE doc = ? AND kind = 'picture' ORDER BY id", (doc,)).fetchall()
    if not todo:
        return
    page_info = {pg: (st, w, h) for pg, st, w, h in store.db.execute("SELECT page, status, width, height FROM pages WHERE doc = ?", (doc,))}
    had = store.finished(doc, "picture")
    pic_ocr = store.finished(doc, "pic_ocr")
    with Reader(path) as reader:
        for n, (page, section, box) in enumerate(todo, 1):
            if f"{page} {box}" in had:
                continue
            old = store.db.execute("SELECT text FROM passages WHERE doc = ? AND page = ? AND kind = 'figure' AND box = ?", (doc, page, box)).fetchone()
            status, pw, ph = page_info.get(page, ("text", 612.0, 792.0))
            clean_old = _clean_figure_text(old[0] if old else "", status)
            ocr_lbl = (pic_ocr.get(f"{page} {box}") or "").strip()
            if ocr_lbl and ocr_lbl.casefold() not in clean_old.casefold():
                clean_old = f"{clean_old}\n{ocr_lbl}" if clean_old else ocr_lbl
            coords = json.loads(box)
            try:
                png, _ = reader.crop(page - 1, with_legend(store.db, doc, page, coords), False, 1800)  # with 1,000 a brown ladle with an orange handle was an orange ladle
            except ReaderError:
                continue
            png_view = _smooth_figure_png(png) if status != "text" else png
            known = f"It is in \"{title}\"" + (f", section \"{section}\"" if section else "") + (
                f". Caption or nearby printed text: {clean_old}. Trust what you see in the picture if anything differs" if clean_old else "") + "."
            words = (chat.ask([{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png_view).decode()}},
                {"type": "text", "text": f"{PICTURE_ASK}\n\n{known}"}]}], max_tokens=500, check=lambda t, _n: stuck(t)) or "").strip()
            # Focused overlapping 4-quadrant close-up (with whole picture first for dial orientation) when a clock face or watch is present.
            if _CLOCK_CUE.search(words):
                quads = [png_view, *_split_quads(png_view)]
                clk = (chat.ask([{"role": "user", "content": [
                    *({"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(q).decode()}} for q in quads),
                    {"type": "text", "text": CLOCK_ASK}]}], max_tokens=120, check=lambda t, _n: stuck(t)) or "").strip()
                if clk and not _NO_CLOCK_REPLY.search(clk):
                    words = f"{words}\nClose-up clock reading: {clk}"
            # Selective zoomed verbatim text pass for large non-chart figures with stamps, overprints, signs or unclear text
            bw, bh = max(0.0, coords[2] - coords[0]), max(0.0, coords[3] - coords[1])
            drawn = clean_old.count(" | ") >= 3
            if not drawn and pw * ph > 0 and bw * bh >= 0.35 * pw * ph and min(bw, bh) >= 220 and _TEXT_RETRY_CUE.search(words):
                halves = _split_halves(png_view)
                extra = (chat.ask([{"role": "user", "content": [
                    *({"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(h).decode()}} for h in halves),
                    {"type": "text", "text": TEXT_READ_ASK}]}], max_tokens=160, check=lambda t, _n: stuck(t)) or "").strip()
                if extra and not re.fullmatch(r"\W*no text\W*", extra, re.I):
                    words = f"{words}\nVisible text:\n{extra}"
            text = (clean_old + "\n" if clean_old else "") + words
            store.replace_passage(doc, page, "figure", section, text, coords, embedder.texts([(title, f"{section}\nPicture: {text}")])[0])
            store.finish(doc, "picture", f"{page} {box}")
            progress(n, len(todo), "describing pictures")


def enrich(store, embedder, chat, doc, progress=lambda done, total, what: None, pack=Pack(), ocr=None):
    """Can be stopped at any time, and goes on with the page or the picture that comes next."""
    if ocr is not None:
        ocr_scans(store, ocr, doc, progress)
        ocr_pictures(store, ocr, doc, progress)
    steps = [("scans", functools.partial(rescan, pack=pack)), ("pictures", pictures)] if chat.sees else []
    steps.insert(1, ("card", lambda store, embedder, chat, doc, _: card(store, embedder, chat, doc)))
    for name, step in steps:
        if name not in store.finished(doc, "step"):
            step(store, embedder, chat, doc, progress)
            store.finish(doc, "step", name)
    with store.writing():
        store.db.execute("UPDATE docs SET enriched = 1 WHERE id = ?", (doc,))
        store.db.execute("DELETE FROM work WHERE doc = ?", (doc,))
