"""Does every marker of an answer lead to its place? Asks real questions in the real app in a browser and clicks every marker.

The text of the answers comes from a stand-in for the chat model: it restates the known facts from the pages that the app gave it. Everything else is the app.
  uv run python tools/ux_marks.py --home DIR --corpus DIR --truth DIR --out DIR DOMAIN=DATABASE ...   (PDFRAG_LLAMA and PDFRAG_MODELS as for the app)"""
import argparse
import json
import pathlib
import re
import shutil
import statistics
import sys
import threading
import time

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from pdfrag.app import App  # noqa: E402
from pdfrag.server import Server  # noqa: E402
from pdfrag.store import Store  # noqa: E402
from eval_evidence import ROOT, marks  # noqa: E402


def until(page, what, seconds):
    """Waits from outside: the page's own rules allow no evaluated scripts in it, and that stays so."""
    end = time.time() + seconds
    while not page.evaluate(what):
        if time.time() > end:
            raise TimeoutError(what)
        page.wait_for_timeout(50)


class Stand:
    """Writes the facts of a question, each with the number of its page."""
    ctx, sees, think, proc = 16384, False, False, None

    def __init__(self, facts, titles):
        self.facts, self.titles = facts, titles

    def stream(self, talk):
        given = talk[-1]["content"]
        question = re.search(r"answer this question by the rules: (.*)", given)[1]
        for f in self.facts.get(question, []):
            for page in f["pages"]:
                at = re.search(rf"^\[(\d+)\] \"{re.escape(self.titles[f['doc']])}\"[^\n]*?, page {page}\b", given, re.M)
                if at:
                    yield f"{f['statement'].rstrip('.')} [{at[1]}].\n\n"
                    break

    def close(self):
        pass


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--home", required=True, type=pathlib.Path)
    a.add_argument("--corpus", required=True, type=pathlib.Path)
    a.add_argument("--out", required=True, type=pathlib.Path)
    a.add_argument("--limit", type=int, default=12, help="questions a domain")
    a.add_argument("--read", type=float, default=2, help="seconds between the answer and the first click")
    a.add_argument("--size", default="1280x860")
    a.add_argument("domains", nargs="+")
    a = a.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    w, h = map(int, a.size.split("x"))
    rows = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for item in a.domains:
            domain, db = item.split("=")
            home = a.home / domain
            home.mkdir(parents=True, exist_ok=True)
            shutil.copy(db, home / "library.db")
            store = Store(home / "library.db")
            titles = {}
            for i, path, title in store.db.execute("SELECT id, path, title FROM docs").fetchall():
                name = path.replace("\\", "/").rsplit("/", 1)[1]
                store.db.execute("UPDATE docs SET path = ? WHERE id = ?", (str(a.corpus / domain / name), i))
                titles[name[:-4]] = title
            store.db.execute("INSERT OR REPLACE INTO settings VALUES ('answers', '0')")
            store.db.commit()
            truth = json.loads((a.corpus / domain / "truth.json").read_text(encoding="utf-8"))
            qs = [q for q in json.loads((ROOT / f"eval/queries/{domain}/tune-1.json").read_text(encoding="utf-8"))["queries"] if q["facts"] and not q["before"]][:a.limit]
            app = App(home)
            app._enrich_one = lambda: None
            app.start()
            while app.embedder is None:
                time.sleep(0.2)
            app.chat = Stand({q["query"]: [truth[f] for f in q["facts"]] for q in qs}, titles)
            server = Server(app)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            page = browser.new_page(viewport={"width": w, "height": h})
            page.on("pageerror", lambda e: print("page error", str(e)[:300]))
            page.goto(server.url)
            page.wait_for_timeout(1500)
            for n, q in enumerate(qs, 1):
                page.fill("#q", q["query"])
                page.press("#q", "Enter")
                until(page, f"document.querySelectorAll(':is(#turns, #earlier) > li').length === {n} && document.getElementById('stop').hidden", 30)
                turn = "#turns > li"
                before = page.inner_text(turn)
                page.wait_for_timeout(a.read * 1000)  # the app uses the time in which the answer is read
                for k, cite in enumerate(page.query_selector_all(f"{turn} .cite")):
                    claim = cite.evaluate("e => { let t = '', p = e.previousSibling; while (p && p.nodeType === 3) { t = p.textContent + t; p = p.previousSibling; } return t; }")
                    title, at = cite.get_attribute("title").rsplit(", page ", 1)
                    if not cite.is_visible():  # a narrow window shows either the page or the answer
                        page.click("#close")
                        until(page, "document.getElementById('viewer').hidden", 3)
                        if not cite.evaluate("e => { const r = e.getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight; }"):
                            print(q["id"], k, "going back did not return to the answer")
                    cite.click()
                    t, seen = time.time(), {}
                    while time.time() - t < 8 and len(seen) < 2:
                        if "page" not in seen and page.evaluate("(() => { const i = document.getElementById('page'); return i.complete && i.naturalWidth > 0 })()"):
                            seen["page"] = time.time() - t
                        if page.evaluate("document.querySelectorAll('#marks div').length > 0"):
                            seen["marks"] = time.time() - t
                        page.wait_for_timeout(15)
                    page.wait_for_timeout(60)
                    got = page.evaluate("""() => { const s = document.getElementById('sheet').getBoundingClientRect(), i = document.getElementById('page').getBoundingClientRect();
                        const m = [...document.querySelectorAll('#marks div')].map(e => e.getBoundingClientRect());
                        const shown = m.filter(r => r.bottom > Math.max(s.top, 0) && r.top < Math.min(s.bottom, innerHeight));
                        return {page: document.getElementById('viewer-page').textContent, title: document.getElementById('viewer-title').textContent, tabs: 1,
                                boxes: m.map(r => [(r.left - i.left) / i.width, (r.top - i.top) / i.height, (r.right - i.left) / i.width, (r.bottom - i.top) / i.height]), shown: shown.length}; }""")
                    doc = store.db.execute("SELECT id, path FROM docs WHERE title = ?", (title,)).fetchone()
                    width, height, text, runs = store.db.execute("SELECT p.width, p.height, p.text, l.runs FROM pages p LEFT JOIN lines l ON l.doc = p.doc AND l.page = p.page WHERE p.doc = ? AND p.page = ?", (doc[0], int(at))).fetchone()
                    runs = [(r[:4], r[4]) for r in json.loads(runs)] if runs else app.readers.use(doc[1], lambda r: r.runs(int(at) - 1))
                    inside = lambda b: any(x0 * width - 2 <= (b[0] + b[2]) / 2 <= x1 * width + 2 and y0 * height - 2 <= (b[1] + b[3]) / 2 <= y1 * height + 2 for x0, y0, x1, y1 in got["boxes"])
                    want = marks(claim) & marks(text)
                    have = marks(" ".join(t for b, t in runs if inside(b)))
                    figure = [json.loads(b) for (b,) in store.db.execute("SELECT box FROM passages WHERE doc = ? AND page = ? AND kind = 'figure'", (doc[0], int(at)))]
                    area = sum((x1 - x0) * (y1 - y0) for x0, y0, x1, y1 in got["boxes"])
                    rows.append({"id": q["id"], "marker": k, "claim": claim, "right page": got["title"] == title and got["page"].startswith(f"page {at} of"), "marked": bool(got["boxes"]), "visible": got["shown"] > 0,
                                 "holds": len(want & have) / len(want) if want else None, "scan": store.db.execute("SELECT status FROM pages WHERE doc = ? AND page = ?", (doc[0], int(at))).fetchone()[0] == "ocr",
                                 "picture": bool(figure) and any(abs(b[0] - x[0] * width) < 8 and abs(b[1] - x[1] * height) < 8 for b in figure for x in got["boxes"]), "area": area, "seconds": seen, "missing": sorted(want - have)[:6]})
                    r = rows[-1]
                    if not (r["right page"] and r["marked"] and r["visible"]) or (r["holds"] or 1) < 0.7 or area > 0.4 or k == 0 and n % 4 == 1:
                        page.screenshot(path=a.out / f"{q['id']}-{k}.png")
                if page.is_visible("#close"):
                    page.go_back() if n % 2 else page.click("#close")  # both ways lead back to the answer
                    until(page, "document.getElementById('viewer').hidden", 3)
                    if not page.is_visible(turn):
                        print(q["id"], "no way back to the answer")
                if page.inner_text(turn) != before:
                    print(q["id"], "the answer changed after going back")
            page.close()
            server.shutdown()
            app.close()
        browser.close()
    (a.out / "marks.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    for name, rs in (("text pages", [r for r in rows if not r["scan"]]), ("scans", [r for r in rows if r["scan"]])):
        if rs:
            held = [r["holds"] for r in rs if r["holds"] is not None and not r["picture"]]
            print(f"{name:10} {len(rs):4} markers  right page {statistics.mean(r['right page'] for r in rs):.2f}  marked {statistics.mean(r['marked'] for r in rs):.2f}  visible {statistics.mean(r['visible'] for r in rs):.2f}"
                  f"  marked lines hold the claim's numbers and names {statistics.mean(held) if held else 0:.2f}  pictures {sum(r['picture'] for r in rs)}  share of the page p50 {statistics.median(r['area'] for r in rs):.3f}")
            for what in ("page", "marks"):
                ts = sorted(r["seconds"].get(what, 8) for r in rs)
                print(f"           {what} there after p50 {ts[len(ts) // 2]:.2f} s  p95 {ts[int(len(ts) * .95)]:.2f} s")
    for r in rows:
        if not (r["right page"] and r["marked"] and r["visible"]) or (r["holds"] if r["holds"] is not None else 1) < 0.7 and not r["picture"] or r["area"] > 0.4:
            print("  ", r["id"], r["marker"], {k: r[k] for k in ("right page", "marked", "visible", "holds", "missing")}, f"area {r['area']:.2f}", "|", r["claim"][:130])


if __name__ == "__main__":
    main()
