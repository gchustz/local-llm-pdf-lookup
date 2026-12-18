"""Turn corpus content into PDFs and record the page where each fact was really printed.

  uv run python corpus/render.py DOMAIN [--doc ID] --fonts DIR --out DIR

Writes OUT/DOMAIN/DOC.pdf and OUT/DOMAIN/truth.json (fact id -> document, pages, kind).
"""
import argparse
import functools
import html
import io
import json
import pathlib
import random
import re
import tomllib

import numpy as np
import pypdfium2 as pdfium
import resvg_py
from fontTools.ttLib import TTFont as FT
from fontTools.varLib import instancer
from PIL import Image, ImageFilter
from reportlab.lib import colors
from reportlab.lib.enums import TA_JUSTIFY
from reportlab.lib.pagesizes import A4, landscape, letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.platypus import (BaseDocTemplate, Flowable, Frame, FrameBreak, Image as RLImage, KeepTogether, PageBreak,
                                PageTemplate, Paragraph, Spacer, Table, TableStyle)

HERE = pathlib.Path(__file__).parent
CONTENT = HERE / "content"
BASE = dict(size=A4, cols=1, body="Text", head="Sans", pt=10, accent="#20486b", margin=20, justify=False, header=True,
            grid="lines", scan=None, fig=1.0)
LOOKS = {
    "manual-single": dict(body="Sans", pt=9.5, accent="#b5341c", grid="full"),
    "manual-two-column": dict(cols=2, body="Condensed", head="Condensed", pt=9.5, accent="#1d3f72", grid="bands"),
    "datasheet": dict(size=letter, cols=2, body="Sans", pt=8, accent="#006b5f", grid="bands", margin=15),
    "fax-scan": dict(size=letter, body="Mono", head="Mono", pt=9.5, accent="#000000", grid="full",
                     scan=dict(dpi=150, skew=0.9, noise=26, mode="1")),
    "full-page-art": dict(body="Text", head="Display", pt=10.5, accent="#5a2a27", margin=14),
    "two-column-art": dict(cols=2, body="Serif", head="Display", pt=10.5, accent="#6d1f1f", justify=True),
    "two-column-statblocks": dict(size=letter, cols=2, body="Serif", head="Display", pt=10, accent="#4b2e12", justify=True),
    "sidebars": dict(cols=2, body="Text", head="Display", pt=9.5, accent="#214f4b"),
    "zine-scan": dict(size=(140 * mm, 216 * mm), body="Typewriter", head="Typewriter", pt=9, accent="#000000",
                      grid="full", margin=13, scan=dict(dpi=170, skew=0.7, noise=18, mode="L")),
    "handwritten-scan": dict(body="Hand", head="Hand", pt=15, accent="#1a2f6b", header=False,
                             scan=dict(dpi=160, skew=1.2, noise=12, mode="RGB", paper="#f3ecd9")),
    "single-column": dict(body="Text", pt=10.5),
    "paper-two-column": dict(size=letter, cols=2, body="Serif", head="Serif", pt=9.5, accent="#000000", justify=True, margin=17),
    "paper-math": dict(size=letter, body="Serif", head="Serif", pt=10.5, accent="#000000", justify=True, margin=28),
    "paper-single": dict(size=letter, body="Serif", head="Sans", pt=10.5, accent="#000000", justify=True, margin=26),
    "thesis": dict(body="Serif", head="Serif", pt=12, accent="#000000", justify=True, margin=32),
    "contract": dict(body="Serif", head="Serif", pt=11, accent="#000000", margin=25),
    "signed-scan": dict(body="Typewriter", head="Typewriter", pt=10.5, accent="#000000", scan=dict(dpi=200, skew=0.6, noise=10, mode="L")),
    "two-column-fine-print": dict(cols=2, body="Condensed", head="Condensed", pt=7.8, accent="#222222", margin=14, justify=True),
    "web-print": dict(size=letter, body="Sans", head="Sans", pt=10.5, accent="#1155cc"),
    "report": dict(body="Sans", pt=9, accent="#0b3d62"),
    "report-landscape": dict(size=landscape(A4), cols=2, body="Sans", pt=8.5, accent="#7a2048"),
    "statement": dict(body="Condensed", head="Condensed", pt=8.5, accent="#003b2f"),
    "mixed-scan": dict(body="Sans", pt=9.5, scan=dict(dpi=150, skew=0.8, noise=14, mode="RGB", every=2)),
    "two-column-boxes": dict(cols=2, body="Sans", pt=8.5, accent="#005b96", grid="bands"),
    "leaflet-three-column": dict(size=landscape(A4), cols=3, body="Condensed", head="Condensed", pt=8, accent="#8a1c5b", margin=10),
    "dense-table": dict(body="Condensed", head="Condensed", pt=8, grid="full", margin=13),
    "textbook": dict(body="Text", pt=10.5, accent="#0a5c7a"),
    "slides": dict(size=(254 * mm, 143 * mm), body="Sans", pt=15, accent="#0a5c7a", margin=12, slides=True, fig=0.62),
    "magazine": dict(size=letter, cols=2, body="Text", head="Display", pt=10, accent="#93405b"),
    "typewriter-scan": dict(body="Typewriter", head="Typewriter", pt=10.5, accent="#000000",
                            scan=dict(dpi=150, skew=1.0, noise=30, mode="L", paper="#efe6cf")),
    "newspaper-scan": dict(size=(279 * mm, 400 * mm), cols=4, body="Serif", head="Blackletter", pt=8.5, accent="#000000",
                           justify=True, margin=10, scan=dict(dpi=130, skew=0.5, noise=34, mode="L", paper="#e9dfc6")),
    "degraded-scan": dict(body="Typewriter", head="Typewriter", pt=10, accent="#000000",
                          scan=dict(dpi=100, skew=1.8, noise=55, mode="1")),
    "acroform": dict(body="Sans", pt=9, grid="full", fields=True),
    "comic": dict(body="Comic", head="Comic", pt=11, margin=10, header=False),
    "catalogue": dict(cols=2, body="Sans", pt=8.5, accent="#8c5a1e"),
}


@functools.cache
def font(name, folder):
    """Register a font and its bold cut; returns their names."""
    reg = pathlib.Path(folder) / f"{name}.ttf"
    bold = pathlib.Path(folder) / "static" / f"{name}-Bold.ttf"
    plain = pathlib.Path(folder) / "static" / f"{name}.ttf"
    src = FT(reg)
    if "fvar" in src:
        axes = {a.axisTag: a.defaultValue for a in src["fvar"].axes}
        for path, weight in ((plain, 400), (bold, 700)):
            if not path.exists():
                path.parent.mkdir(exist_ok=True)
                lim = {a.axisTag: (a.minValue, a.maxValue) for a in src["fvar"].axes}
                at = {**axes, "wght": max(lim["wght"][0], min(lim["wght"][1], weight))}
                cut = instancer.instantiateVariableFont(FT(reg), at)
                # ReportLab keys embedded fonts by this name, so two cuts with one name would share one font file.
                ps = cut["name"].getDebugName(6).split("-")[0] + ("-Bold" if weight == 700 else "-Regular")
                for rec in [r for r in cut["name"].names if r.nameID in (4, 6)]:
                    cut["name"].setName(ps, rec.nameID, rec.platformID, rec.platEncID, rec.langID)
                cut.save(path)
    else:
        plain = bold = reg
    pdfmetrics.registerFont(TTFont(name, str(plain)))
    pdfmetrics.registerFont(TTFont(name + "-Bold", str(bold)))
    pdfmetrics.registerFontFamily(name, normal=name, bold=name + "-Bold", italic=name, boldItalic=name + "-Bold")
    return name, name + "-Bold"


class Mark(Flowable):
    """Takes no space; notes the page it was drawn on."""

    def __init__(self, sink, key):
        super().__init__()
        self.sink, self.key = sink, key

    def wrap(self, *_):
        return 0, 0

    def draw(self):
        self.sink.setdefault(self.key, set()).add(self.canv.getPageNumber())


class Field(Flowable):
    """A form box. The value sits in an AcroForm field, or is drawn as text when the look has no live fields."""
    count = 0

    def __init__(self, label, value, look, fonts):
        super().__init__()
        self.label, self.value, self.look, self.fonts = label, value, look, fonts

    def wrap(self, width, _):
        self.width = width
        return width, 30

    def draw(self):
        c = self.canv
        c.setFont(self.fonts[0], 7.5)
        c.drawString(2, 20, self.label[:120])
        c.rect(0, 1, self.width, 16, stroke=1, fill=0)
        if self.look.get("fields") and all(ord(ch) < 256 for ch in self.value):
            Field.count += 1
            c.acroForm.textfield(name=f"box{Field.count}", value=self.value, x=1, y=2, width=self.width - 2, height=14,
                                 relative=True, borderWidth=0, fontName="Helvetica", fontSize=9, tooltip=self.label[:80])
        else:
            c.setFont(self.fonts[0], 9.5)
            c.drawString(4, 5, self.value[:110])


def words(s):
    return set(re.findall(r"[^\W_]+(?:[.,][0-9]+)?", s.casefold()))


class Builder:
    def __init__(self, look, fonts_dir, lang, facts, marks, part_dir):
        self.look, self.facts, self.marks, self.dir = look, facts, marks, part_dir
        self.lang = lang
        body, head = look["body"], look["head"]
        if lang.split(",")[0] == "ja":
            body = head = "JP"
        self.body, self.head = font(body, fonts_dir), font(head, fonts_dir)
        self.fonts = fonts_dir
        self.jp = font("JP", fonts_dir) if "ja" in lang else None
        self.spare = [font(f, fonts_dir) for f in ("Sans", "Serif", "JP")]  # for characters that the look's own font lacks
        pt = look["pt"]
        cjk = {"wordWrap": "CJK"} if lang.split(",")[0] == "ja" else {}
        base = ParagraphStyle("body", fontName=self.body[0], fontSize=pt, leading=pt * 1.32, spaceAfter=pt * 0.55, **cjk)
        if look["justify"]:
            base.alignment = TA_JUSTIFY
        accent = colors.HexColor(look["accent"])
        mk = lambda name, **kw: ParagraphStyle(name, parent=base, alignment=0, **kw)
        self.st = {
            "para": base,
            "title": mk("title", fontName=self.head[1], fontSize=pt * 2.3, leading=pt * 2.7, textColor=accent, spaceAfter=pt),
            "heading": mk("heading", fontName=self.head[1], fontSize=pt * 1.55, leading=pt * 1.9, textColor=accent,
                          spaceBefore=pt, spaceAfter=pt * 0.5, keepWithNext=1),
            "subheading": mk("subheading", fontName=self.head[1], fontSize=pt * 1.15, leading=pt * 1.5, spaceBefore=pt * 0.6,
                             spaceAfter=pt * 0.3, keepWithNext=1),
            "quote": mk("quote", leftIndent=pt * 1.4, rightIndent=pt, textColor=colors.HexColor("#333333")),
            "cell": mk("cell", fontSize=pt * 0.88, leading=pt * 1.1, spaceAfter=0),
            "cellhead": mk("cellhead", fontName=self.body[1], fontSize=pt * 0.88, leading=pt * 1.1, spaceAfter=0),
            "caption": mk("caption", fontSize=pt * 0.85, leading=pt * 1.1, textColor=colors.HexColor("#444444")),
            "footnote": mk("footnote", fontSize=pt * 0.78, leading=pt),
        }
        self.accent = accent

    def text(self, s, style="para"):
        s = html.escape(s, quote=False)
        s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
        if self.jp and not self.lang.startswith("ja"):  # Latin text with some Japanese in it
            s = re.sub(r"[　-ヿ㐀-鿿＀-￯]+", rf'<font name="{self.jp[0]}">\g<0></font>', s)
        style = self.st[style] if isinstance(style, str) else style
        return Paragraph(self.fitted(s, style.fontName).replace("\n", "<br/>"), style)

    def fitted(self, s, name):
        """Raised and lowered figures and signs that the font doesn't have come from another one, as in a real typesetter's work."""
        has = lambda f, c: ord(c) in pdfmetrics.getFont(f).face.charToGlyph

        def other(m):
            run = m[0]
            if all(has(name, c) for c in run):
                return run
            f = next((x[0] for x in self.spare if all(has(x[0], c) for c in run)), None)
            return f'<font name="{f}">{run}</font>' if f else run
        return re.sub("[⁰¹²³⁴-ⁿ₀-ₜ]+|[^\\x00-\\xff]", other, s)

    def box(self, inner, width, tint):
        t = Table([[inner]], colWidths=[width], splitInRow=1)
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), tint), ("BOX", (0, 0), (-1, -1), 0.7, self.accent),
                               ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6)]))
        return t

    def table(self, b, width):
        rows = b["rows"]
        n = len(rows[0])
        longest = [max(min(len(r[i]), 42) for r in rows) + 3 for i in range(n)]
        # No column is narrower than its longest word; a table that can't fit that way is set in smaller type.
        size, bold = self.st["cell"].fontSize, self.body[1]
        need = [max(pdfmetrics.stringWidth(w, bold, size) for r in rows for w in (r[i].replace("*", "").split() or [""])) * 1.02 for i in range(n)]
        scale = min(1.0, (width - 7 * n) / sum(need))
        need = [x * scale + 7 for x in need]
        widths = [width * x / sum(longest) for x in longest]
        for _ in range(n):
            short = [i for i in range(n) if widths[i] <= need[i]]
            free = sum(longest[i] for i in range(n) if i not in short)
            if not free:
                widths = [width * x / sum(need) for x in need]
                break
            left = width - sum(need[i] for i in short)
            widths = [need[i] if i in short else left * longest[i] / free for i in range(n)]
        styles = {k: self.st[k] if scale == 1 else ParagraphStyle(k + "-small", parent=self.st[k], fontSize=size * scale, leading=self.st[k].leading * scale)
                  for k in ("cell", "cellhead")}
        # A fact belongs to the row that shares most words with it, rare words counting for more.
        where = {}
        for f in b["facts"]:
            want = words(self.facts[f]["statement"])
            freq = lambda w: sum(w in words(" ".join(r)) for r in rows)
            scores = [sum(1 / freq(w) for w in want & words(" ".join(r))) for r in rows[1:]] or [0]
            where.setdefault(scores.index(max(scores)) + 1, []).append(f)
        data = [[self.text(c, styles["cellhead"]) for c in rows[0]]]
        for i, r in enumerate(rows[1:], 1):
            cells = [self.text(c, styles["cell"]) for c in r]
            if i in where:
                cells[0] = [Mark(self.marks, f) for f in where[i]] + [cells[0]]
            data.append(cells)
        style = [("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
                 ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2), ("LINEBELOW", (0, 0), (-1, 0), 1, self.accent)]
        if self.look["grid"] == "full":
            style.append(("GRID", (0, 0), (-1, -1), 0.4, colors.grey))
        if self.look["grid"] == "bands":
            style.append(("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#eef1f5")]))
        # The header row is not repeated on later pages: that is how many real manuals print long tables.
        out = [self.text(b["title"], "caption")] if b["title"] else []
        out.append(Table(data, colWidths=widths, style=TableStyle(style)))
        if b["text"]:
            out.append(self.text(b["text"], "caption"))
        return out + [Spacer(1, self.look["pt"])]

    def figure(self, b, width, height, part, index):
        svg = self.dir / f"{part}-fig-{index:02}.svg"
        if not svg.exists():
            raise FileNotFoundError(f"figure not drawn yet: {svg.relative_to(HERE)}")
        png = draw(svg.read_text(), self.fonts, 1400)
        im = Image.open(io.BytesIO(png)).convert("RGB")
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=88)
        w = width * self.look["fig"]
        h = w * im.height / im.width
        if h > height * 0.82:
            w, h = w * height * 0.82 / h, height * 0.82
        out = [Mark(self.marks, f) for f in b["facts"]] + [RLImage(buf, w, h)]
        if b["title"]:
            out.append(self.text(b["title"], "caption"))
        return [KeepTogether(out), Spacer(1, self.look["pt"] * 0.8)]

    def block(self, b, width, height, part, index):
        kind = b["type"]
        if kind == "table":
            return self.table(b, width)
        if kind == "figure":
            return self.figure(b, width, height, part, index)
        marks = [Mark(self.marks, f) for f in b["facts"]]
        if kind == "aside":
            inner = ([self.text(b["title"], "subheading")] if b["title"] else []) + [self.text(b["text"])]
            return marks + [self.box(inner, width, colors.HexColor("#f3efe4")), Spacer(1, self.look["pt"])]
        if kind == "record":
            inner = [self.text(b["title"], "subheading")]
            for item in b["items"]:
                k, sep, v = item.partition(":")
                inner.append(self.text(f"**{k}:**{v}" if sep else item, "cell"))
            if b["text"]:
                inner += [Spacer(1, 3), self.text(b["text"])]
            return marks + [self.box(inner, width, colors.HexColor("#faf8f3")), Spacer(1, self.look["pt"])]
        if kind == "form":
            out = [self.text(b["title"], "subheading")] if b["title"] else []
            for item in b["items"]:
                k, _, v = item.partition("=")
                out += [Field(k.strip(), v.strip(), self.look, self.body), Spacer(1, 4)]
            return marks + out + [Spacer(1, self.look["pt"])]
        if kind == "list":
            bullets = "\n".join(("" if re.match(r"\s*(\d+[.)]|[-•])", x) else "• ") + x for x in b["items"])
            return marks + [self.text(bullets)]
        if kind == "equation":
            return marks + [self.text(b["text"] + ("     " + b["title"] if b["title"] else ""), "quote")]
        return marks + [self.text(b["text"], kind)] if b["text"].strip() else marks


def build(doc, spec, facts, fonts_dir, part_dir, marks):
    look = {**BASE, **LOOKS[spec["look"]]}
    look["spec"] = spec["look"]
    b = Builder(look, fonts_dir, spec.get("lang", "en"), facts, marks, part_dir)
    w, h = look["size"]
    m, gap = look["margin"] * mm, 6 * mm
    col = (w - 2 * m - gap * (look["cols"] - 1)) / look["cols"]
    frame_h = h - 2 * m
    frames = [Frame(m + i * (col + gap), m, col, frame_h, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
              for i in range(look["cols"])]

    def furniture(c, d):
        if look["header"]:
            c.setFont(b.body[0], 7.5)
            c.setFillColor(colors.HexColor("#555555"))
            c.drawString(m, m * 0.5, doc["title"][:90])
            c.drawRightString(w - m, m * 0.5, str(d.page))

    buf = io.BytesIO()
    tpl = BaseDocTemplate(buf, pagesize=(w, h), title=doc["title"], author=doc["author"])
    tpl.addPageTemplates(PageTemplate(id="p", frames=frames, onPage=furniture))
    story = [b.text(doc["title"], "title"), b.text(f"{doc['author']}  ·  {doc['date']}", "caption"), Spacer(1, look["pt"])]
    first = True
    for path in sorted(part_dir.glob("part-??.json")):
        for i, block in enumerate(json.loads(path.read_text().replace("☒", "[X]").replace("☐", "[ ]"))["blocks"]):
            if look.get("slides") and block["type"] in ("heading", "subheading") and not first:
                story.append(PageBreak())
            first = False
            story += b.block(block, col, frame_h, path.stem, i)
    tpl.build(story)
    return buf.getvalue(), look


def scan(data, opt, rng):
    """Print and scan: rasterise, tilt, speckle and store as an image with no text layer."""
    src = pdfium.PdfDocument(data)
    out = io.BytesIO()
    c = None
    for i in range(len(src)):
        page = src[i]
        w, h = page.get_size()
        c = c or canvas.Canvas(out)
        c.setPageSize((w, h))
        keep = opt.get("every", 1) > 1 and i % opt["every"] != 0
        im = page.render(scale=(200 if keep else opt["dpi"]) / 72).to_pil().convert("RGB")
        if not keep:
            paper = Image.new("RGB", im.size, opt.get("paper", "#ffffff"))
            im = Image.fromarray((np.asarray(im, np.float32) * np.asarray(paper, np.float32) / 255).astype(np.uint8))
            im = im.rotate(rng.uniform(-opt["skew"], opt["skew"]), Image.BICUBIC, fillcolor=opt.get("paper", "#ffffff"))
            im = im.filter(ImageFilter.GaussianBlur(0.5))
            px = np.asarray(im, np.float32)
            noise = np.random.default_rng(rng.randrange(2**32)).normal(0, opt["noise"], px.shape[:2])[..., None]
            im = Image.fromarray(np.clip(px + noise, 0, 255).astype(np.uint8))
        if opt["mode"] == "1" and not keep:
            im = im.convert("L").point(lambda v: 255 if v > 150 else 0).convert("1")
        elif opt["mode"] == "L":
            im = im.convert("L")
        b = io.BytesIO()
        im.save(b, "PNG" if im.mode == "1" else "JPEG", **({} if im.mode == "1" else {"quality": 70}))
        b.seek(0)
        c.drawImage(ImageReader(b), 0, 0, w, h)
        c.showPage()
    c.save()
    return out.getvalue()


def draw(svg, fonts, width):
    """An SVG as PNG bytes, with the corpus' own fonts only: a machine without system fonts would leave out every label and say nothing."""
    fonts = pathlib.Path(fonts)
    return bytes(resvg_py.svg_to_bytes(svg_string=svg, width=width, skip_system_fonts=True, font_files=[str(f) for f in sorted(fonts.glob("*.ttf")) + sorted(fonts.glob("static/*-Bold.ttf"))],
                                       sans_serif_family="Inter", serif_family="Source Serif 4", cursive_family="Kalam", fantasy_family="Cinzel", monospace_family="IBM Plex Mono", font_family="Inter"))


def check_labels(fonts):
    for family in ("sans-serif", "serif", "cursive", "monospace", "Helvetica, Arial, sans-serif", "Nothing Like It"):
        page = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 60 20"><rect width="60" height="20" fill="white"/><text x="2" y="15" font-size="14" font-family="%s">Peak</text></svg>' % family
        if Image.open(io.BytesIO(draw(page, fonts, 60))).convert("L").getextrema()[0] > 100:
            raise SystemExit(f"labels in drawings come out empty (font {family}): check {fonts}")


def main():
    a = argparse.ArgumentParser()
    a.add_argument("domain")
    a.add_argument("--doc")
    a.add_argument("--clean", action="store_true", help="only the documents that are scans, as they were before they were scanned: the truth for eval/scan_words.py")
    a.add_argument("--fonts", required=True)
    a.add_argument("--out", required=True, type=pathlib.Path)
    a = a.parse_args()
    check_labels(a.fonts)
    domain = next(d for d in tomllib.loads((HERE / "domains.toml").read_text())["domain"] if d["id"] == a.domain)
    plan = json.loads((CONTENT / a.domain / "plan.json").read_text())
    facts = {f["id"]: f for f in plan["facts"]}
    out = a.out / a.domain
    out.mkdir(parents=True, exist_ok=True)
    truth_path = out / "truth.json"
    truth = json.loads(truth_path.read_text()) if truth_path.exists() else {}
    for doc in plan["docs"]:
        if a.doc and doc["id"] != a.doc:
            continue
        spec = next(d for d in domain["docs"] if d["id"] == doc["id"])
        marks = {}
        try:
            data, look = build(doc, spec, facts, a.fonts, CONTENT / a.domain / doc["id"], marks)
        except FileNotFoundError as e:
            print(f"skip {doc['id']}: {e}", flush=True)
            continue
        if a.clean and not look["scan"]:
            continue
        if look["scan"] and not a.clean:
            data = scan(data, look["scan"], random.Random(doc["id"]))
        (out / f"{doc['id']}.pdf").write_bytes(data)
        for f, pages in marks.items():
            truth[f] = {"doc": doc["id"], "pages": sorted(pages), "where": facts[f]["where"], "statement": facts[f]["statement"]}
        lost = [f for s in doc["sections"] for f in s["facts"] if f not in marks]
        n = len(pdfium.PdfDocument(data))
        print(f"{doc['id']:16} {n:3} pages (planned {spec['pages']}) {len(data) // 1024:6} KB  facts {len(marks)}"
              + (f"  LOST {lost}" if lost else ""), flush=True)
    truth_path.write_text(json.dumps(truth, ensure_ascii=False, indent=1) + "\n")


if __name__ == "__main__":
    main()
