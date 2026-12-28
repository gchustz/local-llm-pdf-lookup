"""Background work with the chat model after a document is searchable: a card for the document, words for its pictures."""
import base64
import collections
import contextlib
import difflib
import functools
from html.parser import HTMLParser
import io
import json
import re

from . import clock, document, layout, places
from .answer import with_legend
from .packs import Pack
from .reader import LAYER, Changed, Reader, ReaderError, _smooth_speckled

CARD = {"type": "object", "additionalProperties": False, "required": ["title", "kind", "date", "about", "topics", "replaces"], "properties": {
    "title": {"type": "string"}, "kind": {"type": "string"}, "date": {"type": "string"}, "about": {"type": "string"},
    "topics": {"type": "array", "items": {"type": "string"}, "maxItems": 12}, "replaces": {"type": "string"}}}
CARD_ASK = """Fill in a library card for this document.
title: as printed. kind: what it is, in two to five words. date: the document's own cover, header or latest issue date (not an earlier first-part date in a multi-part bundle), written as
YYYY-MM-DD, YYYY-MM or YYYY; "" if it has none. about: two sentences on what it covers and who it is for. topics: the specific things
that someone would look up in it. replaces: the document or edition that it amends, corrects or replaces, "" if it doesn't say."""
PICTURE_ASK = """Describe this picture so that someone who half remembers it can find it, and so that specific questions about it can be answered.
Start with one concise sentence naming what kind of picture it is, what it shows, and its main visible labels, readings, values or distinctive markings (for a chart or diagram, include its title and key annotated values right in the opening sentence, before describing axes, ticks or grid lines). Then give the visible details:
- People, creatures, buildings and objects with their exact visible hues (part by part if an object has two colours — name the actual bright hue you see, such as orange, red, yellow, teal or dark brown, rather than defaulting brightly tinted or painted surfaces to light brown), clothes, hairstyles, distinctive marks (scars, tattoos, breeds, furniture leg shapes, building materials such as brick or stone), poses and exact counts (write both word and numeral, e.g. seven (7), for fingers, limbs, objects, panels, boxes, cells or hooks when unusual or clearly countable, plus numbered or lettered ranges concisely such as 0–11, 1–4 or A–G); what is left, right, above, in front or behind; the background including anyone visible through windows or doorways. Say "their own left" or "their own right" for a body side (remembering that when a person faces the viewer, the viewer's left is the person's own right).
- Every legible label, price, number, date, time, axis, stamp, sign, overprint (including coloured text stamped over other text), carving, handwriting and clock face (tracing the short hour hand and long minute hand separately), quoted word for word.
- Arrow and rotation directions (explicitly state clockwise or anticlockwise). For a map or plan, say where each labelled place lies using compass directions (north, south-west, etc.), including vertical or rotated labels. For a chart, give its trend and printed values; for unlabelled points estimated from an axis, say "approximately" rather than stating an exact number. For a wiring or technical drawing, say what connects to what. For multi-panel comics or multi-part sheets, describe each panel or view including background figures and objects without repeating long speech bubbles already given.
When items are numbered or lettered sequentially, always state both the count (word and numeral) and compact range (for example, "four numbered cells (1-4)" or "seven lettered boxes (A-G)").
Only what is visible, in at most 260 words, no introduction."""

TEXT_READ_ASK = """List every visible sign, stamp, overprint, title, label, price, date, time and number in this picture verbatim, keeping each phrase or line together on one line (never one word per line). Copy every digit exactly as printed. Only what is clearly legible, no introduction."""

RADIAL_ASK = """Look ONLY at the numbered radial lines around the centre point in this diagram.
1. State the exact compact range of labels (for example: 0-11 h).
2. State where 0 h sits (top, bottom, left or right) and where 3 h sits (left or right).
3. Remember: if 0 h is at the top and 3 h is on the LEFT, the progression is ANTICLOCKWISE (Northern Hemisphere); if 0 h is at the top and 3 h is on the RIGHT, it is CLOCKWISE. State the progression direction clearly."""

CHARACTER_MARK_ASK = """Inspect the faces closely in these four zoomed quadrants.
1. Facial marks: look right beneath each eye and on the cheeks for any subtle scar, crescent mark, mole or tattoo. State its exact shape and which eye/side of the person's OWN face it is on (when a person faces the viewer, the viewer's LEFT is the person's OWN RIGHT).
2. Hair and clothing details: briefly confirm hair style/colour and distinctive clothing or accessories.
Be concise and report only what is actually visible."""

VERIFY_DATES_ASK = """Look closely at this scanned page excerpt. List every printed 4-digit year or date you can read, each with the 3 to 5 words immediately before it, one per line. Read each digit directly from the image without assuming consecutive rows share the same year. If no 4-digit year appears, reply: NONE"""

# Without the line on headings it writes them as plain lines, and then nobody knows which meeting or invoice a passage belongs to.
SCAN_ASK = """Transcribe this page to Markdown, word for word and in reading order. Put each heading on a line of its own that starts with #, ## or ###, by its rank on the page.
Write tables as Markdown tables, one row per line. Copy every number, decimal point, fraction (such as 14¾ or 14 3/4), date, year and proper name exactly as printed; never guess, round or modernize digits. Don't describe pictures, don't correct or add any words. If there is no text on the page, write only: NO TEXT"""

VERIFY_NUMBER_ASK = """Look closely at this zoomed excerpt from a scanned page. One reading saw {seen!r} and another saw {other!r}. Copy the exact number, code, date or time printed in the image. Reply with ONLY that single token, nothing else."""

VERIFY_NAME_ASK = """Look closely at this zoomed excerpt from a scanned page. One reading saw {seen!r} and another saw {other!r}. Copy the exact word or name printed in the image. Reply with ONLY that single word, nothing else."""

_TEXT_RETRY_CUE = re.compile(r"\b(stamp\w*|overprint\w*|crossed out|illegible|unclear|poster|plat\b|sign\b|notice|margin|carved|engraved)\b", re.I)
_CLOCK_CUE = re.compile(
    r"\b(?:wall\s+clock|clock\s+face|watch\s+face|clock\s+tower|grandfather\s+clock|alarm\s+clock|pocket\s+watch|wristwatch|"
    r"analog\s+clock|(?:gold|silver|brass|round|hanging)\s+clock|"
    r"clock\s+(?:with|showing|shows|reads|reading|hands|hangs|hanging|on\s+the)|shows?\s+the\s+time)\b|"
    r"\bclock\b[^.?!\n]{0,40}\b(?:time|hands?|o['’]clock|\d{1,2}:\d{2})\b",
    re.I,
)
_NO_CLOCK_REPLY = re.compile(r"\b(?:no\s+clock|no\s+(?:traditional|standard|legible|analog|two-handed)\s+clock)\b", re.I)
_CLOCK_HAND_SENT = re.compile(
    r"\b(?:hour\s+hand|minute\s+hand)\b|"
    r"\b(?:its|the)\s+hands\b[^.?!\n]{0,60}\b(?:point\w*|set|show\w*|read\w*|o['’]clock|\d{1,2}:\d{2}|numeral|mark)\b|"
    r"\b(?:clock|watch)\b[^.?!\n]{0,80}\b(?:points?|shows?|showing|reads?|reading|time|hands?|o['’]clock|\d{1,2}:\d{2}|approximately)\b|"
    r"\b(?:time|o['’]clock|\d{1,2}:\d{2})\b[^.?!\n]{0,60}\b(?:clock|watch)\b",
    re.I,
)
_CLOCK_CLAIM_SENT = re.compile(
    r"\b(?:clock|watch)\b[^.?!\n]{0,80}\b(?:hangs?|hanging|wall|shows?|showing|reads?|reading|time|hands?|o['’]clock|\d{1,2}:\d{2}|approximately)\b",
    re.I,
)
_RADIAL_CUE = re.compile(r"(?:\b0\s*h\b.{0,220}\b3\s*h\b|\b3\s*h\b.{0,220}\b0\s*h\b)", re.S | re.I)
_CHARACTER_CUE = re.compile(r"\b(?:turnaround|character\s+(?:design\s+)?sheet|three-quarter|expression\s+sheet)\b", re.I)
_YEAR_TOK = re.compile(r"\b(1[789]\d\d|20\d\d)\b")
_CAPTION_LEAD = re.compile(r"^(?:fig(?:ure)?\.?|plate|chart|map|diagram|table|exhibit)\b", re.I)
_BRACKET_FIELD = re.compile(r"\[[A-Za-z][A-Za-z0-9 /_-]{2,28}\]")
_PIC_CODE_SIG = re.compile(r"\d|[£$€%]|\b[A-Z]{3,}\b")
_NUM_TOK = re.compile(r"[A-Za-z0-9$£€#]+(?:[-–/:.,°'][A-Za-z0-9$£€°%]+)*")
_PROP_TOK = re.compile(r"\b[A-Z][a-z]{3,}\b")
_OCR_GARBLE_NUM = re.compile(r"(?:[0-9]l|^l[0-9]|[0-9]\.[lI]|:[0-9]*O|[0-9.]O[0-9]|^dl[0-9]|T\d+e$|/[A-Z]l$)")


def tokens(text):
    return re.findall(r"[^\W_]{3,}", text.casefold())


_MD_SEP_ROW = re.compile(r"^\|\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?$")


def _chat_image_tokens(chat):
    """Return the chat server's configured --image-max-tokens budget (default 840 when unknown)."""
    val = getattr(chat, "image_tokens", None)
    if isinstance(val, int) and val > 0:
        return val
    args = getattr(getattr(chat, "proc", None), "args", None) or ()
    for i, tok in enumerate(args):
        if str(tok) == "--image-max-tokens" and i + 1 < len(args):
            try:
                return int(args[i + 1])
            except (TypeError, ValueError):
                pass
    return 840


def _same_line(a, b):
    """Are these two readings of one printed line? The rows of a dice table differ in little but a number or one short word, so in a row every word counts."""
    plain = [re.sub(r"\W+", " ", x.casefold()).strip() for x in (a, b)]
    row = [x.strip().startswith("|") for x in (a, b)]
    if row[0] != row[1] or min(map(len, plain)) < (1 if row[0] else 12) or any(re.findall(x, a) != re.findall(x, b) for x in ((r"\d+(?:[.,]\d+)*", r"[-+\u2212\u2013<>\u2264\u2265%\u00a3$\u20ac\u00b5\u03bc/\u00b7|]") if row[0] else (r"\d+",))):
        return False
    alike = lambda x, y, least: x == y or difflib.SequenceMatcher(None, x, y).ratio() > least
    if not row[0]:
        return alike(*plain, 0.72)
    words = [x.split() for x in plain]
    return len(words[0]) == len(words[1]) and all(alike(x, y, 0.7) if min(len(x), len(y)) > 4 else x == y for x, y in zip(*words))


def _seen_twice(upper, lower):
    """How many lines at the start of the lower strip stand at the end of the upper one already. The lines must follow each other in both. The cut can go
    through the last line of the upper strip and the first of the lower one, and the lower one may begin with a header row."""
    best = 0, 0
    for less in (0, 1):
        end = upper[:len(upper) - less]
        for skip in (0, 1, 2):
            for n in range(min(len(end), len(lower) - skip), best[0], -1):
                if all(map(_same_line, end[-n:], lower[skip:skip + n])):
                    best = n, skip + n
                    break
    return best[1]


def _join_strips(chunks):
    """Join overlapping vertical strips, dropping duplicated lines (and orphan table separators) at strip boundaries."""
    if len(chunks) <= 1:
        return "\n\n".join(chunks)
    out = chunks[0].splitlines()
    for ch in chunks[1:]:
        nxt = ch.splitlines()
        real = lambda ls: [i for i, l in enumerate(ls) if l.strip() and not _MD_SEP_ROW.match(l.strip())]
        head = real(nxt)[:8]
        twice = _seen_twice([out[i] for i in real(out)[-8:]], [nxt[i] for i in head])
        drop = head[twice - 1] + 1 if twice else 0
        last_non_empty = next((l.strip() for l in reversed(out) if l.strip()), "")
        rest = nxt[drop:]
        if last_non_empty.startswith("|"):
            while rest and (not rest[0].strip() or _MD_SEP_ROW.match(rest[0].strip())):
                rest.pop(0)
            if rest and rest[0].strip().startswith("|"):
                while out and not out[-1].strip():
                    out.pop()
                out.extend(rest)
                continue
        out.append("")
        out.extend(rest)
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


_ABSENCE_LEAD = re.compile(
    r"^(?:there\s+(?:are|is)\s+no\b|no\s+(?:legible|visible|printed|written|other|facial|distinctive)?\s*"
    r"(?:label(?:s|ing|ling)?|prices?|numbers?|dates?|times?|axes|stamps?|signs?|overprints?|carvings?|handwriting|"
    r"clock\s*faces?|clocks?|watches?|arrows?|rotation\s*directions?|text|words?|marks?|scars?|tattoos?)\b|"
    r"(?:the\s+|this\s+)?(?:image|picture|illustration|drawing|photo(?:graph)?|panel|scene)\s+"
    r"(?:contains?|shows?|has)\s+no\b)",
    re.I,
)
_ABSENCE_ITEM = re.compile(
    r"\b(?:label(?:s|ing|ling)?|prices?|numbers?|dates?|times?|axes|stamps?|signs?|overprints?|carvings?|handwriting|"
    r"clock\s*faces?|clocks?|watches?|arrows?|rotation|directions?|text|words?|lettering|marks?|scars?|tattoos?)\b",
    re.I,
)
_ABSENCE_POSITIVE = re.compile(r"\b(?:but|except|however|although|though|only|instead|shows?\s+(?!no\b))\b", re.I)


def _strip_absence_boilerplate(text):
    """Drop standalone sentences that merely echo prompt-checklist items as absent
    (e.g. 'There are no legible labels, prices, dates, times, ..., or clock faces.'),
    which pollute FTS search and confuse users in previews."""
    if not text or not text.strip():
        return text or ""
    kept_paras = []
    for para in text.split("\n"):
        if not para.strip():
            kept_paras.append(para)
            continue
        sents = re.split(r"(?<=[.!?])\s+", para.strip())
        kept = [
            s for s in sents
            if not (_ABSENCE_LEAD.match(s) and _ABSENCE_ITEM.search(s) and not _ABSENCE_POSITIVE.search(s))
        ]
        if kept:
            kept_paras.append(" ".join(kept))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept_paras)).strip()


_OCR_CONFUSABLES = ({"i", "l", "1"}, {"o", "0"})


def _is_distinct_label_tok(w):
    return len(w) >= 5 and (any(c.isdigit() for c in w) or sum(c.isupper() for c in w) >= 2 or (w[0].isupper() and any(c.islower() for c in w)))


def _is_non_ocr_edit1(a, b):
    """True when same-length tokens a and b differ by exactly 1 non-confusable character (not i/l/1 or o/0)."""
    al, bl = a.casefold(), b.casefold()
    if len(al) != len(bl) or al == bl:
        return False
    diffs = [(x, y) for x, y in zip(al, bl) if x != y]
    if len(diffs) != 1:
        return False
    x, y = diffs[0]
    return not any(x in grp and y in grp for grp in _OCR_CONFUSABLES)


def _reconcile_pic_ocr_labels(words, clean_old):
    """Guard against VLM cross-label assimilation on pictures that carry two look-alike labels
    (e.g. two similar drug/part/model names differing by 1 character): when OCR/vector labels in clean_old
    explicitly contain both tok_a and tok_b, and VLM prose places tok_a inside tok_b's exclusive 2-token context,
    restore tok_b's verbatim spelling."""
    if not words or not clean_old or " | " not in clean_old:
        return words
    segs = [seg.strip() for ln in clean_old.splitlines() if " | " in ln for seg in ln.split(" | ") if seg.strip()]
    if len(segs) < 2:
        return words
    tok_ctx_after = collections.defaultdict(set)
    tok_ctx_before = collections.defaultdict(set)
    distinct_toks = {}
    for seg in segs:
        toks = re.findall(r"[A-Za-z0-9]+", seg)
        for i, tok in enumerate(toks):
            if not _is_distinct_label_tok(tok):
                continue
            key = tok.casefold()
            distinct_toks.setdefault(key, tok)
            if i + 2 < len(toks):
                tok_ctx_after[key].add((toks[i + 1].casefold(), toks[i + 2].casefold(), toks[i + 1], toks[i + 2]))
            if i >= 2:
                tok_ctx_before[key].add((toks[i - 2].casefold(), toks[i - 1].casefold(), toks[i - 2], toks[i - 1]))
    keys = list(distinct_toks)
    if len(keys) < 2:
        return words
    out = words
    for kb in keys:
        tb = distinct_toks[kb]
        for ka in keys:
            if ka == kb or not _is_non_ocr_edit1(distinct_toks[ka], tb):
                continue
            ta = distinct_toks[ka]
            a_after = {(c1, c2) for c1, c2, _, _ in tok_ctx_after[ka]}
            a_before = {(c1, c2) for c1, c2, _, _ in tok_ctx_before[ka]}
            for c1, c2, r1, r2 in tok_ctx_after[kb]:
                if (c1, c2) in a_after:
                    continue
                pat = re.compile(r"\b" + re.escape(ta) + r"(\s+" + re.escape(r1) + r"\s+" + re.escape(r2) + r")\b", re.I)
                out = pat.sub(lambda m, rep=tb: rep + m.group(1), out)
            for c1, c2, r1, r2 in tok_ctx_before[kb]:
                if (c1, c2) in a_before:
                    continue
                pat = re.compile(r"\b(" + re.escape(r1) + r"\s+" + re.escape(r2) + r"\s+)" + re.escape(ta) + r"\b", re.I)
                out = pat.sub(lambda m, rep=tb: m.group(1) + rep, out)
    return out


def _reconcile_clock(words, clk):
    """Reconcile a first-pass picture description with the verified close-up clock reading.
    When clk is empty (e.g. an error), leave words unchanged; when it confirms NO CLOCK, drop
    hallucinated clock-time sentences and emit no reading line; when a clock is confirmed
    (an exact 'H:MM' or 'not certain'), drop unverified first-pass hand/time guesses and append
    one canonical line: 'Close-up clock reading: <H:MM | not certain>'."""
    if not clk or not clk.strip():
        return words.strip()
    no_clock = bool(_NO_CLOCK_REPLY.search(clk))
    pat = _CLOCK_CLAIM_SENT if no_clock else _CLOCK_HAND_SENT
    kept_paras = []
    for para in words.split("\n"):
        if not para.strip():
            kept_paras.append(para)
            continue
        sents = re.split(r"(?<=[.!?])\s+", para.strip())
        kept = [s for s in sents if not pat.search(s)]
        if kept:
            kept_paras.append(" ".join(kept))
    cleaned = "\n".join(kept_paras).strip() or words.strip()
    if no_clock:
        return cleaned
    return f"{cleaned}\nClose-up clock reading: {clk}"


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
    """Merge tables from Table Recognition into Text Recognition output: append missing tables, or replace flattened non-pipe rows with a Markdown table."""
    tables = html_tables_to_markdown(table_raw)
    if not tables:
        return text_out
    cur = text_out or ""
    have = set(re.findall(r"[a-z0-9]{2,}", cur.casefold()))
    extra = []
    for tbl in tables:
        toks = re.findall(r"[a-z0-9]{2,}", tbl.casefold())
        if not toks:
            continue
        overlap = sum(1 for t in toks if t in have) / len(toks)
        if overlap < 0.75:
            extra.append(tbl)
            have.update(toks)
        elif "|" not in cur:
            # Table Recognition parsed a real table whose text was already emitted as flattened non-pipe lines: swap those lines for the Markdown table.
            tbl_set = set(toks)
            lines = cur.splitlines()
            matched = []
            for idx, ln in enumerate(lines):
                ltoks = re.findall(r"[a-z0-9]{2,}", ln.casefold())
                if ltoks and sum(1 for t in ltoks if t in tbl_set) / len(ltoks) >= 0.65:
                    matched.append(idx)
            if matched:
                lo, hi = matched[0], matched[-1]
                # Keep replacing only when the span is compact (mostly matched lines, not unrelated prose in between).
                non_blank = [i for i in range(lo, hi + 1) if lines[i].strip()]
                if non_blank and len(matched) / len(non_blank) >= 0.70:
                    cur = "\n".join([*lines[:lo], tbl, *lines[hi + 1:]])
    if not extra:
        return cur
    merged_tbl = "\n\n".join(extra)
    if not cur.strip():
        return merged_tbl
    return f"{merged_tbl}\n\n{cur.strip()}" if top_first else f"{cur.strip()}\n\n{merged_tbl}"


def _merge_missing_band(base_text, band_text, position="top"):
    """Prepend or insert lines from a cropped band whose meaningful tokens are absent from base_text."""
    if not (band_text or "").strip():
        return base_text
    have = set(re.findall(r"[a-z0-9]{3,}", (base_text or "").casefold()))
    keep = []
    for raw in band_text.splitlines():
        s = raw.strip()
        if not s:
            continue
        toks = re.findall(r"[a-z0-9]{3,}", s.casefold())
        if not toks:
            continue
        overlap = sum(1 for t in toks if t in have) / len(toks)
        if overlap < 0.65:
            keep.append(s)
            have.update(toks)
    if not keep:
        return base_text
    chunk = "\n\n".join(keep)
    if not (base_text or "").strip():
        return chunk
    # When a top band recovers a footnote beneath a leading Markdown table, place it right after the table to preserve reading order.
    if position == "top" and base_text.lstrip().startswith("|"):
        lines = base_text.splitlines()
        end = 0
        while end < len(lines) and (not lines[end].strip() or lines[end].strip().startswith("|")):
            end += 1
        head = "\n".join(lines[:end]).rstrip()
        tail = "\n".join(lines[end:]).lstrip()
        return f"{head}\n\n{chunk}\n\n{tail}".strip()
    return f"{chunk}\n\n{base_text.strip()}" if position in ("top", "top_gap", "caption") else f"{base_text.strip()}\n\n{chunk}"


def _format_radial_reading(rad_text):
    """Normalize spaced ranges like '0 h - 11 h' to '0-11 h' and derive clockwise/anticlockwise deterministically from reported 0 h / 3 h positions."""
    if not (rad_text or "").strip():
        return ""
    norm = re.sub(r"\b(\d+)\s*h\s*[-–]\s*(\d+)\s*h\b", r"\1-\2 h", rad_text, flags=re.I)
    low = norm.casefold()
    top_0 = bool(re.search(r"\b0\s*h\b.{0,35}\btop\b", low))
    left_3 = bool(re.search(r"\b3\s*h\b.{0,35}\bleft\b", low))
    right_3 = bool(re.search(r"\b3\s*h\b.{0,35}\bright\b", low))
    rng = re.search(r"\b(\d+-\d+\s*h)\b", norm, re.I)
    r_txt = f" ({rng.group(1)})" if rng else ""
    if top_0 and left_3 and not right_3:
        return f"{norm}\nVerified radial direction{r_txt}: anticlockwise (Northern Hemisphere)."
    if top_0 and right_3 and not left_3:
        return f"{norm}\nVerified radial direction{r_txt}: clockwise."
    return norm


def _verify_noisy_dates(chat, reader, page_idx, text):
    """Un-anchored strip year cross-check on single-column noisy scans: patches ONLY same-decade last-digit year slips, leaving prose untouched."""
    if not text or not _YEAR_TOK.search(text):
        return text
    try:
        parts = 5 if _chat_image_tokens(chat) < 800 else 3
        strips = reader.scan(page_idx, parts, [], 0.0)
    except ReaderError:
        return text
    if not strips:
        return text
    cands = []
    for jpg in strips:
        reply = (chat.ask([{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(jpg).decode()}},
            {"type": "text", "text": VERIFY_DATES_ASK}]}], max_tokens=200, check=lambda t, _n: stuck(t)) or "").strip()
        if not reply or re.fullmatch(r"\W*none\W*", reply, re.I):
            continue
        for ln in reply.splitlines():
            for m in _YEAR_TOK.finditer(ln):
                yr = m.group(1)
                pre = ln[:m.start()]
                words = set(re.findall(r"[a-z]{3,}", pre.casefold()))
                nums = set(re.findall(r"\b\d{1,3}\b", pre))
                if words or nums:
                    cands.append((words, nums, yr))
    if not cands:
        return text
    lines = text.splitlines()
    for li, gl in enumerate(lines):
        spans = list(_YEAR_TOK.finditer(gl))
        if not spans:
            continue
        edits = []
        for m in spans:
            old_y = m.group(1)
            win = gl[max(0, m.start() - 48):m.start()]
            g_words = set(re.findall(r"[a-z]{3,}", win.casefold()))
            g_nums = set(re.findall(r"\b\d{1,3}\b", win))
            votes = collections.Counter()
            for cw, cn, cy in cands:
                if cy[:3] != old_y[:3]:
                    continue  # same-decade gate: rejects decade/century hallucinations (e.g. 1926 -> 1956/1986)
                w_sim = (len(cw & g_words) / len(cw)) if cw else 0.0
                n_hit = bool(cn and g_nums and (cn & g_nums))
                if (cw and w_sim >= 0.50 and (not cn or n_hit)) or (n_hit and w_sim >= 0.25):
                    votes[cy] += 2 if n_hit else 1
            if not votes:
                continue
            best_y, best_v = votes.most_common(1)[0]
            if best_y != old_y and best_v > votes.get(old_y, 0):
                edits.append((m.start(), m.end(), best_y))
        if edits:
            line = gl
            for s, e, ny in sorted(edits, reverse=True):
                line = line[:s] + ny + line[e:]
            lines[li] = line
    return "\n".join(lines)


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
    merged = list(out)
    changed = True
    while changed:
        changed = False
        for i in range(len(merged)):
            a = merged[i]
            if not a:
                continue
            for j in range(len(merged)):
                if i == j or not merged[j]:
                    continue
                b = merged[j]
                max_k = min(len(a), len(b)) - 1
                best_k = 0
                for k in range(max_k, 2, -1):
                    ov = a[-k:]
                    if ov == b[:k] and not any(c.isspace() for c in ov):
                        has_num_sep = any(c.isdigit() for c in ov) and any(c in "/-:" for c in ov)
                        if not (ov.isalpha() and k >= 4) and not (has_num_sep and k >= 3):
                            continue
                        inside_a = len(a) > k and a[-k - 1].isalnum()
                        inside_b = len(b) > k and b[k].isalnum()
                        if inside_a and inside_b:
                            best_k = k
                            break
                if best_k:
                    merged[i] = a + b[best_k:]
                    merged[j] = ""
                    changed = True
                    break
            if changed:
                break
    out = [p for p in merged if p]
    def _is_cut_fragment(p, others):
        pl = p.casefold()
        unbalanced_end = p.count("(") > p.count(")") or p.count("[") > p.count("]") or p[-1] in "([-/"
        unbalanced_start = p.count(")") > p.count("(") or p.count("]") > p.count("[") or p[0] in ".,:;)]"
        for q in others:
            ql = q.casefold()
            if len(q) <= len(p):
                continue
            if ql.startswith(pl):
                nxt = q[len(p)]
                if unbalanced_end or (p[-1].islower() and nxt.islower()):
                    return True
            if ql.endswith(pl):
                prv = q[-len(p) - 1]
                if unbalanced_start or (p[0].islower() and prv.isalpha()):
                    return True
        return False
    out = [p for p in out if not _is_cut_fragment(p, out)]
    # Drop short single-token scraps (e.g. "Dri", "ea") that are strict prefixes or suffixes of a longer word already in the label line.
    words_in = [w for p in out for w in re.findall(r"[a-z]{3,}", p.casefold())]
    if words_in:
        out = [p for p in out if not (re.fullmatch(r"[A-Za-z]{2,4}", p) and any(len(w) > len(p) and (w.startswith(p.casefold()) or w.endswith(p.casefold())) for w in words_in))]
    if not out:
        return ""
    joined = " | ".join(out)
    # Reject hallucinated form-letter templates made of bracketed placeholders (e.g. "[Signature] | [Date] | [Company Name]").
    if len(_BRACKET_FIELD.findall(joined)) >= 2 or all(_BRACKET_FIELD.fullmatch(p) for p in out):
        return ""
    # Drop tiny lowercase-only clipped scraps (e.g. "ther | him.") with no digits, no capitals and no 5+ char words.
    toks = re.findall(r"[A-Za-z0-9]+", joined)
    if toks and all(len(t) <= 4 for t in toks) and not any(c.isdigit() for c in joined) and not any(t[0].isupper() for t in toks):
        return ""
    # Require at least one real 3+ char word/code across the whole label line so stray 2-char blips don't pollute photos.
    if not re.search(r"[A-Za-z]{3,}|[A-Za-z]\d+|\d[A-Za-z]|[£$€]\d|\d{4}", joined):
        return ""
    return joined[:1200]


def _confirm_pic_ocr(ocr_lbl, words):
    """True when GPU OCR picture text is corroborated as printed text rather than an invented caption or stray scrap on a textless picture."""
    if not (ocr_lbl or "").strip():
        return False
    lbl_toks = set(re.findall(r"[a-z0-9]{3,}", ocr_lbl.casefold())) or set(re.findall(r"[a-z0-9]{2,}", ocr_lbl.casefold()))
    if not lbl_toks:
        return False
    if _PIC_CODE_SIG.search(ocr_lbl):
        # Drop tiny uncorroborated coded scraps (e.g. "Uni | nit 4") when zero tokens appear anywhere in the picture description.
        if len(ocr_lbl) < 14:
            d_toks = set(re.findall(r"[a-z0-9]{2,}", (words or "").casefold()))
            return bool(lbl_toks & d_toks)
        return True
    # Plain prose / sentence-case OCR without digits, currency or ALL-CAPS codes (such as an OCR model captioning a wordless panel)
    # is kept as printed text only when the independent picture description quotes at least 25% of its tokens.
    quoted = " ".join(re.findall(r'["“]([^"”]+)["”]', words or "")).casefold()
    q_toks = set(re.findall(r"[a-z0-9]{3,}", quoted)) or set(re.findall(r"[a-z0-9]{2,}", quoted))
    return (len(lbl_toks & q_toks) / len(lbl_toks)) >= 0.25


@contextlib.contextmanager
def opened(store, doc):
    """(a reader with the document's file, a check to make before anything read from it is kept): the check fails when another file has taken its place."""
    path, sha = store.db.execute("SELECT path, sha256 FROM docs WHERE id = ?", (doc,)).fetchone()

    def same():
        if store.replaced(path, sha):
            raise Changed(path)
    same()
    with Reader(path) as reader:
        yield reader, same


def ocr_pictures(store, ocr, doc, progress=lambda done, total, what: None, stop=None):
    """Phase A (alongside ocr_scans, zero extra peak VRAM): read printed labels inside clean bitmap picture crops with GPU OCR."""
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
    with opened(store, doc) as (reader, same):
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
            except Exception:
                im = None
            same()
            if im is None:
                store.finish(doc, "pic_ocr", f"{page} {box}", "")
                continue
            # Skip heavily speckled/noisy 1-bit scans where OCR hallucinates fake street/place names on map textures.
            if layout.noise_ratio(im) >= 0.005:
                store.finish(doc, "pic_ocr", f"{page} {box}", "")
                progress(n, len(pending), "reading picture labels")
                continue
            w, h = im.size
            # Split wide landscape figures (e.g. side-by-side bays/diagrams) at the lowest-ink vertical column near centre
            # so small labels stay sharp without slicing through words at a fixed cut.
            if w >= 1.20 * h and w >= 700:
                import numpy as np
                g = np.asarray(im.convert("L"), dtype=np.float32)
                paper = float(np.percentile(g, 85))
                col_ink = (g < (paper - 22.0)).mean(axis=0)
                lo, hi = int(w * 0.42), int(w * 0.58)
                split_x = lo + int(np.argmin(col_ink[lo:hi])) if hi > lo else w // 2
                pad = int(w * 0.06)
                crops = [im.crop((0, 0, min(w, split_x + pad), h)), im.crop((max(0, split_x - pad), 0, w, h))]
            else:
                crops = [im]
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
    todo = [pg for (pg,) in store.db.execute("SELECT page FROM pages WHERE doc = ? AND close = 1 ORDER BY page", (doc,)).fetchall()]
    if not todo:
        return
    had = set(store.finished(doc, "ocr")) | set(store.finished(doc, "scan"))
    pending = [pg for pg in todo if str(pg) not in had]
    if not pending:
        return
    check = lambda txt, _n: stuck(txt)
    with opened(store, doc) as (reader, same):
        for n, page in enumerate(pending, 1):
            try:
                info = reader.scan_info(page - 1)
            except ReaderError:
                info = None
            same()
            if info is None:
                store.finish(doc, "ocr", page)
                continue
            parts = []
            for jpg in info["jpegs"]:
                out = (ocr.read(jpg, prompt="Text Recognition:", max_tokens=2400, stop=stop, check=check) or "").strip()
                if out and not re.fullmatch(r"\W*no text\W*", out, re.I):
                    parts.append(out)
                elif info.get("col_parts", 1) > 1:
                    parts.append("")
            col_parts = int(info.get("col_parts") or 1)
            if col_parts > 1 and len(parts) > 1:
                cols = [_join_strips([c for c in parts[k:k + col_parts] if c]) for k in range(0, len(parts), col_parts)]
                glm_text = "\n\n".join(c for c in cols if c)
            else:
                glm_text = "\n\n".join(parts)
            lboxes = info["line_boxes"]
            raw_glm_lines = sum(1 for l in glm_text.splitlines() if l.strip())
            low_yield = len(lboxes) >= 8 and (len(glm_text) / len(lboxes)) < 22
            if info["has_table"] or low_yield:
                tbl_parts = []
                for jpg in info["jpegs"]:
                    tout = (ocr.read(jpg, prompt="Table Recognition:", max_tokens=2400, stop=stop, check=check) or "").strip()
                    if tout:
                        tbl_parts.append(tout)
                if tbl_parts:
                    top_tbl = bool(info["table_top"]) and int(info.get("table_count", 1)) == 1
                    glm_text = _merge_text_and_table(glm_text, "\n".join(tbl_parts), top_first=top_tbl)
            # Recover top/caption bands that full-page OCR occasionally skips around large figures or top gaps.
            for kind, band_jpg in info.get("extra_bands") or ():
                if kind == "top_gap" and lboxes and raw_glm_lines >= 0.90 * len(lboxes):
                    continue
                bout = (ocr.read(band_jpg, prompt="Text Recognition:", max_tokens=700, stop=stop, check=check) or "").strip()
                if bout and not re.fullmatch(r"\W*no text\W*", bout, re.I):
                    before = glm_text
                    glm_text = _merge_missing_band(glm_text, bout, position=kind)
                    if kind == "top_gap" and glm_text != before and info["has_table"]:
                        btbl = (ocr.read(band_jpg, prompt="Table Recognition:", max_tokens=700, stop=stop, check=check) or "").strip()
                        if btbl:
                            glm_text = _merge_text_and_table(glm_text, btbl, top_first=True)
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


def _picture_union(pics):
    """Union bounding box of valid picture boxes on a page, or [0, 0, 0, 0] if none."""
    boxes = []
    for _, _, box_s in pics:
        try:
            b = json.loads(box_s)
        except ValueError:
            continue
        if isinstance(b, list) and len(b) == 4 and b[2] > b[0] and b[3] > b[1]:
            boxes.append(b)
    if not boxes:
        return [0, 0, 0, 0]
    return [
        round(min(b[0] for b in boxes), 1),
        round(min(b[1] for b in boxes), 1),
        round(max(b[2] for b in boxes), 1),
        round(max(b[3] for b in boxes), 1),
    ]


def _panel_runs(text, box):
    """Short sentence-bounded runs anchored to a picture panel box so places.find matches any quoted sentence or paragraph."""
    runs = []
    for raw in text.splitlines():
        raw = raw.strip()
        if not raw:
            continue
        for sent in re.split(r"(?<=[.!?])\s+", raw):
            ws = sent.split()
            for k in range(0, len(ws), 8):
                runs.append((box, " ".join(ws[k:k + 8])))
    return runs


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


def _names_columns(table):
    """Is the first row of this table a header of its own? It names a die, or stands in words above a column of numbers."""
    first, *rows = table.rows
    below = lambda k: [r[k].strip() for r in rows if len(r) > k and r[k].strip()]
    number = lambda x: re.match(r"\W*\d", x)
    return table.header and any(re.fullmatch(r"\W*\d*d\d+\W*", x.casefold()) or x.strip() and not re.search(r"\d", x) and below(k) and all(map(number, below(k))) for k, x in enumerate(first))


def typed(old, blocks):
    """What the page said before its scan was read, such as a typed title or a comment, as far as the reading doesn't say it."""
    said = document.bare(document.page_text(blocks))
    return [layout.Block("text", (0, 0, 0, 0), part.lstrip("# "), 10) for part in old.split("\n\n") if not part.startswith("[picture") and document.bare(part) not in said]


def rescan(store, embedder, chat, doc, progress=lambda done, total, what: None, pack=Pack(), ocr=None):
    """Phase B: combine GPU OCR with gated clean-table vision reading (Option 2b), align lines to geometry boxes, and index."""
    if ocr is not None:
        ocr_scans(store, ocr, doc, progress)
    (title,) = store.db.execute("SELECT title FROM docs WHERE id = ?", (doc,)).fetchone()
    todo = store.db.execute("SELECT page, CASE note WHEN ? THEN '' ELSE text END, score, width, height FROM pages WHERE doc = ? AND close = 1 ORDER BY page", (LAYER, doc)).fetchall()
    if not todo:
        return
    ocr_had, had = store.finished(doc, "ocr"), store.finished(doc, "scan")
    blocks, line_boxes_by_page = {}, {}
    with opened(store, doc) as (reader, same):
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
            if ocr_had.get(str(page)) == "":  # the reading failed on this page, which is tried again at the next start of the app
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
                        parts0 = 2 if _chat_image_tokens(chat) < 800 else 1
                        chat_txt, fine = transcribe(chat, reader.scan(page - 1, parts0, gaps, tilt), 2400, parts=parts0)
                        if not fine:
                            chat_txt, fine = transcribe(chat, reader.scan(page - 1, parts0 + 1, gaps, tilt), 2400, parts=parts0 + 1)
                    except ReaderError:
                        chat_txt = ""
                    # If GPU OCR already produced >= 1 table without flattened rows, only accept chat_txt when it actually adds another table.
                    already_ok_table = _count_md_tables(ocr_text) >= 1 and not _needs_table_fallback(ocr_text, 1)
                    adds_table = (not already_ok_table) or (_count_md_tables(chat_txt) > _count_md_tables(ocr_text))
                    if chat_txt.strip() and "|" in chat_txt and adds_table and not _is_looping(chat_txt):
                        ocr_words = re.findall(r"[a-z]{4,}", ocr_text.casefold())
                        prose_chat = "\n".join(l for l in chat_txt.splitlines() if not l.strip().startswith("|"))
                        u_check = _unseen_word_share(prose_chat, ocr_text) if len(chat_txt) > 1.20 * max(1, len(ocr_text)) else _unseen_word_share(chat_txt, ocr_text)
                        if len(ocr_words) < 5 or u_check <= 0.06:
                            if lboxes and ocr_text.strip():
                                ocr_runs = [[*b, t] for b, t, _ in _aligned(reader, ocr_text, lboxes)]
                                chat_txt = _verify_numbers(chat, reader, page - 1, chat_txt, ocr_runs, pw, ph, score=0.96)
                            text, _ = _normalize_ocr_tokens(chat_txt)
                # On heavily speckled single-column scans with printed years, run an un-anchored 3-strip year cross-check (same-decade patch only; prose untouched).
                if chat.sees and noisy and not gaps and _YEAR_TOK.search(text):
                    text = _verify_noisy_dates(chat, reader, page - 1, text)
                # Restore Markdown heading markers (# / ##) from physical line-box heights when plain-text OCR omitted them.
                if text.strip() and lboxes:
                    text = layout.restore_scan_headings(text, lboxes)
                good = bool(text.strip()) and not _is_looping(text)
                same()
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
                parts = 3 if noisy else (2 if _chat_image_tokens(chat) < 800 else 1)
                text, fine = transcribe(chat, reader.scan(page - 1, parts, gaps, tilt), 2400, parts=parts)
                if not fine:
                    text, fine = transcribe(chat, reader.scan(page - 1, parts + 1, gaps, tilt), 2400, parts=parts + 1)
            except ReaderError:
                continue
            same()
            good = bool(text.strip()) and not _is_looping(text)
            if good:
                blocks[page] = document.from_markdown(text)
            store.finish(doc, "scan", page, text if good else "")
            progress(n, len(todo), "reading scans closely")
        ends, taken = collections.defaultdict(list), []
        for page, p in blocks.items():
            for b in {id(b): b for b in p[:1] + p[-1:]}.values():
                if b.text:
                    ends[document._key(b.text)].append((page, b.text))
        furniture = {k for k, lines in ends.items() if len(lines) > 2 and document.steady(lines)}
        for page, p in blocks.items():  # running headers and page numbers
            for at in (-1, 0):
                while p and p[at].kind != "table" and (document._key(p[at].text) in furniture or document.PAGE_NUMBER.fullmatch(p[at].text.casefold())):
                    b = p.pop(at)
                    if not document.PAGE_NUMBER.fullmatch(b.text.casefold()) and document._key(b.text) not in {document._key(x.text) for *_, x in taken}:
                        taken.append((page, at, b))
        for page, p in blocks.items():  # a table that goes on at the top of this page gets its header row back
            last = blocks.get(page - 1) or [None]
            a, b = last[-1], p[0] if p else None
            if a and b and a.kind == b.kind == "table" and a.header and len(a.rows[0]) == len(b.rows[0]) and not _names_columns(b):
                if [c.casefold() for c in b.rows[0]] != [c.casefold() for c in a.rows[0]]:
                    b.rows.insert(0, a.rows[0])
                b.header = True
        said = document.bare(" ".join(document.page_text(p) for p in blocks.values()))
        for page, at, b in reversed(taken):  # what such a line says is kept where it stood first
            if document.says_more(b.text, [x for _, x in ends[document._key(b.text)]], said):
                blocks[page].insert(len(blocks[page]) if at else 0, b)
        for page, old, *_ in todo:
            if page in blocks:
                blocks[page] += typed(old, blocks[page])
        prev_section = ""
        for page, made in zip(blocks, document.passages(blocks, blocks)):
            final_text = document.page_text(blocks[page])
            pics = store.db.execute("SELECT id, section, box FROM passages WHERE doc = ? AND page = ? AND kind IN ('picture', 'figure') ORDER BY id", (doc, page)).fetchall()
            fallback_box = _picture_union(pics)
            has_fallback = fallback_box[2] > fallback_box[0] and fallback_box[3] > fallback_box[1]
            lboxes, lsigs = line_boxes_by_page.get(page) or [], None
            if hasattr(reader, "scan_lines"):
                try:
                    sinfo = reader.scan_lines(page - 1)
                    lboxes = sinfo.get("line_boxes") or []
                    lsigs = sinfo.get("line_sigs") or None
                except ReaderError:
                    pass
            aligned_conf = _aligned(reader, final_text, lboxes, lsigs)
            same()
            aligned = [(b, t) for b, t, _ in aligned_conf]
            if aligned_conf:
                store.add_lines(doc, page, aligned_conf)
            elif has_fallback and final_text.strip():
                # Text read from inside a drawing or comic panel has no standalone line boxes: anchor it to the panel box (margin 9, place not known, since it is the whole panel: 8 % of such lines stood within three lines).
                store.add_lines(doc, page, [(b, t, 9) for b, t in _panel_runs(final_text, fallback_box)])
            items = []
            for kind, section, text, _ in made:
                box = _passage_box(text, aligned)
                if not (box[2] > box[0] and box[3] > box[1]) and has_fallback:
                    box = fallback_box
                items.append((kind, section, text, box))
            vecs = embedder.texts([(title, f"{s}\n{t}" if s else t) for _, s, t, _ in items]) if items else []
            store.set_entities(doc, page, pack.entities(blocks[page]))
            store.replace_page(doc, page, final_text, "read closely", [(page, *i, v) for i, v in zip(items, vecs)])
            # Propagate restored section headings onto scanned-page picture/figure passages that had empty section at ingest time.
            if pics:
                first_sec = next((s for _, s, _, _ in items if s), "")
                with store.writing() as db:
                    for pid, psec, pbox_s in pics:
                        if psec:
                            continue
                        try:
                            pbox = json.loads(pbox_s)
                        except ValueError:
                            continue
                        above = [s for _, s, _, b in items if s and b[3] > 0 and b[1] <= pbox[1] + 18.0]
                        sec = above[-1] if above else (prev_section or first_sec)
                        if sec:
                            db.execute("UPDATE passages SET section = ? WHERE id = ?", (sec, pid))
            last_sec = next((s for _, s, _, _ in reversed(items) if s), "")
            if last_sec:
                prev_section = last_sec
            elif page not in blocks:
                prev_section = ""
    with store.writing() as db:
        db.executemany("UPDATE pages SET close = 2 WHERE doc = ? AND page = ? AND close = 1", [(doc, int(page)) for page, record in ocr_had.items() if not record])
        db.execute("UPDATE pages SET close = 0 WHERE doc = ? AND close = 1", (doc,))


def _aligned(reader, text, boxes, sigs=None):
    if not boxes:
        return []
    if hasattr(reader, "align"):
        try:
            return reader.align(text, boxes, sigs)
        except ReaderError:
            pass
    return layout.align_text_to_boxes(text, boxes, with_confidence=True, line_sigs=sigs)


def realign(store, doc=None, progress=lambda done, total, what: None, path_for=None):
    """Recompute line positions and text/table passage boxes for scanned pages without running any model.
    Leaves stored page text, passage text, embeddings, full-text index, entities, cards and pictures untouched.
    Only pages that were read closely: on the others each line still has the box that the first reading measured for it, which no estimate betters.
    Suitable both for upgrading existing libraries after an update and for refreshing positions without re-reading."""
    import pathlib
    if doc is not None:
        docs = store.db.execute("SELECT id, path FROM docs WHERE id = ? AND status = 'done'", (doc,)).fetchall()
    else:
        docs = store.db.execute("SELECT id, path FROM docs WHERE status = 'done' ORDER BY id").fetchall()
    jobs = []
    for doc_id, raw_path in docs:
        pages = store.db.execute(
            "SELECT page, text FROM pages WHERE doc = ? AND status = 'ocr' AND close = 0 AND note = 'read closely' AND text != '' ORDER BY page",
            (doc_id,),
        ).fetchall()
        if pages:
            jobs.append((doc_id, raw_path, pages))
    total = sum(len(pages) for _, _, pages in jobs)
    done = updated = 0
    for doc_id, raw_path, pages in jobs:
        resolved = path_for(raw_path) if path_for is not None else raw_path
        if not resolved or not pathlib.Path(resolved).exists():
            done += len(pages)
            progress(done, total, "aligning scans")
            continue
        try:
            reader = Reader(resolved)
        except ReaderError:
            done += len(pages)
            progress(done, total, "aligning scans")
            continue
        with reader:
            for page, page_text in pages:
                done += 1
                try:
                    info = reader.scan_lines(page - 1) if hasattr(reader, "scan_lines") else reader.scan_info(page - 1)
                except ReaderError:
                    progress(done, total, "aligning scans")
                    continue
                lboxes = info.get("line_boxes") or []
                lsigs = info.get("line_sigs") or None
                pics = store.db.execute(
                    "SELECT id, section, box FROM passages WHERE doc = ? AND page = ? AND kind IN ('picture', 'figure') ORDER BY id",
                    (doc_id, page),
                ).fetchall()
                fallback_box = _picture_union(pics)
                has_fallback = fallback_box[2] > fallback_box[0] and fallback_box[3] > fallback_box[1]
                aligned_conf = _aligned(reader, page_text, lboxes, lsigs)
                aligned = [(b, t) for b, t, _ in aligned_conf]
                if aligned_conf:
                    store.add_lines(doc_id, page, aligned_conf)
                elif has_fallback and page_text.strip():
                    store.add_lines(doc_id, page, [(b, t, 9) for b, t in _panel_runs(page_text, fallback_box)])
                p_rows = store.db.execute(
                    "SELECT id, text FROM passages WHERE doc = ? AND page = ? AND kind IN ('text', 'table') ORDER BY id",
                    (doc_id, page),
                ).fetchall()
                if p_rows:
                    with store.writing() as db:
                        for pid, ptxt in p_rows:
                            box = _passage_box(ptxt, aligned)
                            if not (box[2] > box[0] and box[3] > box[1]) and has_fallback:
                                box = fallback_box
                            db.execute("UPDATE passages SET box = ? WHERE id = ?", (json.dumps(box), pid))
                updated += 1
                progress(done, total, "aligning scans")
    return updated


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
    if first_page and first_page[1]:
        # When page 1's opening cover header (before the first ## sub-part) carries a single explicit ISO date (not a range),
        # prefer it over an earlier sub-part date chosen from inside a multi-part bundle (e.g. Amendment No. 1 vs bundle cover date).
        hdr = []
        for raw_line in first_page[1].splitlines():
            s = raw_line.strip()
            if s.startswith("##"):
                break
            if s:
                hdr.append(s)
            if len(hdr) >= 5:
                break
        hdr_isos = re.findall(r"\b(?:1[789]|20)\d\d-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])\b", "\n".join(hdr))
        is_range = bool(re.search(r"\bto\b|\d{4}\s*[-\u2013\u2014]\s*\d{4}", out["date"] or ""))
        if len(hdr_isos) == 1 and not is_range and out["date"] != hdr_isos[0]:
            out["date"] = hdr_isos[0]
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


def _box_overlap_area(a, b):
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))


def _picture_crop_box(db, doc, page, coords, status):
    x0, y0, x1, y1 = with_legend(db, doc, page, coords)
    b = list(coords)
    rows = db.execute(
        "SELECT kind, box, text FROM passages WHERE doc = ? AND page = ? AND kind IN ('text', 'table')",
        (doc, page),
    ).fetchall()
    for tk, tb_s, ttxt in rows:
        try:
            tb = json.loads(tb_s)
        except ValueError:
            continue
        if len(tb) != 4 or tb[2] <= tb[0] or tb[3] <= tb[1]:
            continue
        if _box_overlap_area(b, tb) > 1.0:
            continue
        if _box_overlap_area((x0, y0, x1, y1), tb) <= 1.0:
            continue
        if status != "text" and tk == "text":
            stripped = (ttxt or "").strip()
            if len(stripped) < 48 and "\n" not in stripped:
                continue
        h_ov_b = min(b[2], tb[2]) - max(b[0], tb[0]) > 2.0
        v_ov_b = min(b[3], tb[3]) - max(b[1], tb[1]) > 2.0
        h_ov = min(x1, tb[2]) - max(x0, tb[0]) > 2.0
        v_ov = min(y1, tb[3]) - max(y0, tb[1]) > 2.0
        if tb[1] >= b[3] - 2.0 and h_ov_b and h_ov:
            y1 = max(b[3], min(y1, tb[1] - 2.0))
        elif tb[3] <= b[1] + 2.0 and h_ov_b and h_ov:
            y0 = min(b[1], max(y0, tb[3] + 2.0))
        elif tb[0] >= b[2] - 2.0 and v_ov_b and v_ov:
            x1 = max(b[2], min(x1, tb[0] - 2.0))
        elif tb[2] <= b[0] + 2.0 and v_ov_b and v_ov:
            x0 = min(b[0], max(x0, tb[2] + 2.0))
        else:
            trims = []
            if tb[1] >= b[3] - 2.0 and h_ov:
                ny1 = max(b[3], min(y1, tb[1] - 2.0))
                trims.append((y1 - ny1, "y1", ny1))
            if tb[3] <= b[1] + 2.0 and h_ov:
                ny0 = min(b[1], max(y0, tb[3] + 2.0))
                trims.append((ny0 - y0, "y0", ny0))
            if tb[0] >= b[2] - 2.0 and v_ov:
                nx1 = max(b[2], min(x1, tb[0] - 2.0))
                trims.append((x1 - nx1, "x1", nx1))
            if tb[2] <= b[0] + 2.0 and v_ov:
                nx0 = min(b[0], max(x0, tb[2] + 2.0))
                trims.append((nx0 - x0, "x0", nx0))
            if trims:
                _, side, val = min(trims, key=lambda t: t[0])
                if side == "y1":
                    y1 = val
                elif side == "y0":
                    y0 = val
                elif side == "x1":
                    x1 = val
                else:
                    x0 = val
    return [x0, y0, x1, y1]


def pictures(store, embedder, chat, doc, progress=lambda done, total, what: None):
    """Give each picture a description that can be searched like text."""
    (title,) = store.db.execute("SELECT title FROM docs WHERE id = ?", (doc,)).fetchone()
    todo = store.db.execute("SELECT page, section, box FROM passages WHERE doc = ? AND kind = 'picture' ORDER BY id", (doc,)).fetchall()
    if not todo:
        return
    page_info = {pg: (st, w, h) for pg, st, w, h in store.db.execute("SELECT page, status, width, height FROM pages WHERE doc = ?", (doc,))}
    had = store.finished(doc, "picture")
    pic_ocr = store.finished(doc, "pic_ocr")
    with opened(store, doc) as (reader, same):
        for n, (page, section, box) in enumerate(todo, 1):
            if f"{page} {box}" in had:
                continue
            old = store.db.execute("SELECT text FROM passages WHERE doc = ? AND page = ? AND kind = 'figure' AND box = ?", (doc, page, box)).fetchone()
            status, pw, ph = page_info.get(page, ("text", 612.0, 792.0))
            clean_old = _clean_figure_text(old[0] if old else "", status)
            coords = json.loads(box)
            # On scanned pages, captions are OCR'd in rescan() after ingest() created the picture box; attach an adjacent short caption line if present.
            if status != "text" and not clean_old:
                for psec, ptxt, pbox_s in store.db.execute("SELECT section, text, box FROM passages WHERE doc = ? AND page = ? AND kind = 'text' ORDER BY id", (doc, page)):
                    cands = [psec.rpartition(" > ")[2].strip(), (ptxt.strip().splitlines() or [""])[0].strip()]
                    try:
                        pb = json.loads(pbox_s)
                    except ValueError:
                        pb = [0, 0, 0, 0]
                    near_y = pb[3] > 0 and (-18.0 <= pb[1] - coords[3] <= 54.0 or -18.0 <= coords[1] - pb[3] <= 42.0 or pb[1] <= coords[3] <= pb[3])
                    hit = next((c for c in cands if c and len(c) <= 240 and _CAPTION_LEAD.match(c)), "")
                    if hit and (near_y or pb[3] == 0):
                        clean_old = hit
                        break
            ocr_lbl = (pic_ocr.get(f"{page} {box}") or "").strip()
            # Only pass coded/numeric/ALL-CAPS OCR labels into the picture prompt ahead of time; plain prose labels (which can be
            # invented captions or lone words on textless pictures) wait for independent quote corroboration after the description.
            deferred_lbl = ocr_lbl if (ocr_lbl and not _PIC_CODE_SIG.search(ocr_lbl)) else ""
            if ocr_lbl and not deferred_lbl and ocr_lbl.casefold() not in clean_old.casefold():
                if len(ocr_lbl) >= 14:
                    clean_old = f"{clean_old}\n{ocr_lbl}" if clean_old else ocr_lbl
                else:
                    deferred_lbl = ocr_lbl
            leg_box = _picture_crop_box(store.db, doc, page, coords, status)
            try:
                png, _ = reader.crop(page - 1, leg_box, False, 1800)  # with 1,000 a brown ladle with an orange handle was an orange ladle
            except ReaderError:
                continue
            png_view = _smooth_figure_png(png) if status != "text" else png
            known = f"It is in \"{title}\"" + (f", section \"{section}\"" if section else "") + (
                f". Caption or nearby printed text: {clean_old}. Trust what you see in the picture if anything differs" if clean_old else "") + "."
            words = (chat.ask([{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png_view).decode()}},
                {"type": "text", "text": f"{PICTURE_ASK}\n\n{known}"}]}], max_tokens=500, check=lambda t, _n: stuck(t)) or "").strip()
            words = _strip_absence_boilerplate(words) or words
            words = _reconcile_pic_ocr_labels(words, clean_old)
            # Localize, confirm and geometrically verify analog clock/watch faces: stores only "H:MM" or "not certain" (or drops line on NO CLOCK).
            if _CLOCK_CUE.search(words):
                clk = clock.read_picture_clock(reader, page - 1, coords, chat, pw, ph, check=lambda t, _n: stuck(t))
                words = _reconcile_clock(words, clk)
            # Selective radial-progression check on numbered radial/co-tidal charts (0 h .. 11 h) so clockwise vs anticlockwise is verified.
            if _RADIAL_CUE.search(f"{clean_old}\n{words}"):
                rad = (chat.ask([{"role": "user", "content": [
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png_view).decode()}},
                    {"type": "text", "text": RADIAL_ASK}]}], max_tokens=140, check=lambda t, _n: stuck(t)) or "").strip()
                rad_fmt = _format_radial_reading(rad)
                if rad_fmt:
                    words = f"{words}\nRadial progression: {rad_fmt}"
            # Selective zoomed facial-mark check on character turnaround/expression sheets (4 tight overlapping quadrants for full facial zoom).
            if _CHARACTER_CUE.search(f"{clean_old}\n{words}"):
                try:
                    tight_png, _ = reader.crop(page - 1, coords, False, 1800)
                except ReaderError:
                    tight_png = png_view
                quads = _split_quads(_smooth_figure_png(tight_png) if status != "text" else tight_png)
                mark = _strip_absence_boilerplate(chat.ask([{"role": "user", "content": [
                    *({"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(q).decode()}} for q in quads),
                    {"type": "text", "text": CHARACTER_MARK_ASK}]}], max_tokens=150, check=lambda t, _n: stuck(t)) or "")
                if mark and not re.fullmatch(r"\W*none\W*", mark, re.I):
                    words = f"{words}\nClose-up facial marks: {mark}"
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
            if deferred_lbl and _confirm_pic_ocr(deferred_lbl, words) and deferred_lbl.casefold() not in clean_old.casefold():
                clean_old = f"{clean_old}\n{deferred_lbl}" if clean_old else deferred_lbl
            text = (clean_old + "\n" if clean_old else "") + words
            same()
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
