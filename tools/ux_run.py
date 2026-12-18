"""Real tasks in the running app, recorded for the UX graders: every step, click, time and screenshot.

  tools/ux_run.py URL OUTDIR [--only technician,tenant] [--corpus DIR]      (the library must hold technical, legal, academic and finance; better all eleven)
Writes OUTDIR/<task>/NN-name.png and OUTDIR/log.json.
"""
import argparse
import glob
import json
import os
import pathlib
import time

from playwright.sync_api import expect, sync_playwright


class Task:
    """One person's task. Every method is one thing that the person does, and is counted."""

    def __init__(self, page, out, name, who, goal):
        self.page, self.dir, self.n = page, out / name, 0
        self.log = {"task": name, "who": who, "goal": goal, "clicks": 0, "keys": 0, "steps": []}
        self.dir.mkdir(parents=True, exist_ok=True)
        self.start = time.time()

    def step(self, what, shot=None):
        s = {"at": round(time.time() - self.start, 2), "what": what}
        if shot:
            self.n += 1
            s["picture"] = f"{self.n:02}-{shot}.png"
            self.page.screenshot(path=self.dir / s["picture"])
        self.log["steps"].append(s)

    def click(self, target, what, shot=None, wait=250):
        (self.page.locator(target).first if isinstance(target, str) else target).click()
        self.log["clicks"] += 1
        self.page.wait_for_timeout(wait)
        try:  # a page that is opened is photographed once it is drawn, as the person sees it a moment later (ux-1 caught pages half loaded)
            self.until("() => { const v = document.getElementById('viewer'), i = document.getElementById('page'); return !v || v.hidden || (i.complete && !i.classList.contains('waits')); }", 20)
        except TimeoutError:
            pass
        self.step(what, shot)

    def until(self, js, seconds):
        """The page's security policy forbids Playwright's own waiting, which needs eval."""
        end = time.time() + seconds
        while not self.page.evaluate(js):
            if time.time() > end:
                raise TimeoutError(js[:80])
            self.page.wait_for_timeout(20)

    def key(self, keys, what, shot=None, wait=200):
        for k in keys.split(" "):
            self.page.keyboard.press(k)
            self.log["keys"] += 1
        self.page.wait_for_timeout(wait)
        self.step(what, shot)

    def ask(self, q, shot="answer", enter=True, wait=True, writing=False):
        """Type a question and wait for the answer; notes when the results, the first words and the whole answer came."""
        p = self.page
        p.fill("#q", q)
        t = time.time()
        p.keyboard.press("Enter") if enter else p.click("#form button[type=submit]")
        self.until("() => document.querySelector('#results:not(.waits) h2')", 20)
        found = time.time() - t
        self.step(f"Asked: {q}. Matching pages after {found:.2f} s", f"{shot}-results")
        if not wait:
            return None
        item = p.locator("#turns > li")
        expect(item.locator(".answer")).not_to_be_empty(timeout=90000)
        first = time.time() - t
        if writing:
            p.wait_for_timeout(700)
            self.step("The answer is being written", f"{shot}-writing")
        expect(p.locator("#stop")).to_be_hidden(timeout=90000)
        self.step(f"Answer complete after {time.time() - t:.1f} s, first words after {first:.1f} s: {item.locator('.answer').inner_text()[:600]}", shot)
        return item


def technician(t, _):
    item = t.ask("caliper bracket bolt torque t350", writing=True)
    t.click(item.locator(".cite, ul.sources button.link").first, "Opened the cited page", "cited-page", 1500)
    t.click("#bigger", "Made the page larger", "larger")
    t.click("#copy-page", "Copied the text of the page", "copied")
    item = t.ask("part number for the new ones and how many", "follow-up")
    t.click(item.get_by_role("button", name="Copy with sources"), "Copied the answer with its sources", "answer-copied")


def tenant(t, _):
    item = t.ask("how much notise does the landlord have to give befor comming in", "typos")
    t.click(item.locator(".cite, ul.sources button.link").first, "Opened the clause", "clause", 1500)
    t.click("#next", "Turned to the next page", "next-page", 1200)
    t.click("#fresh", "Started a new conversation")
    t.ask("can my landlord put up the rent for the parking space in 2027", "not-in-documents")


def researcher(t, _):
    t.click("#tab-library", "Opened the library", "library")
    t.click("th[data-sort=date] button", "Sorted by date", "sorted")
    t.page.fill("#filter", "priming")
    t.step("Filtered the list by a word", "filtered")
    t.click("#all", "Selected the documents shown")
    t.click("#mark-unread", "Left them out until they are read", "marked-unread", 900)
    t.click("#tab-ask", "Went back to asking")
    t.ask("did the replication find priming in the subsoil", "unread-left-out")
    t.click("#tab-library", "Opened the library")
    t.click("#mark-read", "Used them in answers again", "marked-read", 900)
    t.click("#tab-ask", "Went back to asking")
    item = t.ask("did the replication find priming in the subsoil, and how does that compare with the first study", "comparison")
    t.click(item.get_by_role("button", name="Ask again"), "Asked the same question again", "ask-again", 600)
    t.click("#stop", "Stopped the answer", "stopped", 600)
    t.page.select_option("#kind", "1")
    t.page.wait_for_timeout(800)
    t.step("Showed only pages with a matching picture", "picture-results")


def bookkeeper(t, a):
    t.click("#tab-library", "Opened the library")
    t.page.set_input_files("#files", [str(a.extra / "broken.pdf"), str(a.extra / "locked.pdf"), str(a.extra / "receipt.pdf")])
    t.step("Chose three PDFs: a damaged one, one with a password and a scanned receipt", "adding")
    t.until("() => [...document.querySelectorAll('#docs tr')].filter(r => /broken|locked|receipt/i.test(r.textContent) && !/Being added|% added|Waiting/.test(r.textContent)).length >= 3", 120)
    t.page.select_option("#which", "trouble")
    t.page.wait_for_function("document.querySelectorAll('#docs tr').length >= 2", timeout=60000)  # both files with problems are listed (ux-3: Select all came first)
    t.page.wait_for_timeout(300)
    t.step("Showed only documents with problems", "problems")
    t.click("#all", "Selected them")
    t.page.once("dialog", lambda d: (t.step(f"The app asked: {d.message}"), d.accept()))
    t.click("#remove", "Removed them from the library", "removed", 1200)
    t.page.select_option("#which", "")
    t.page.wait_for_timeout(300)
    t.step("Showed the whole library again")
    scan = t.page.locator("#docs tr", has_text="scanned").first
    t.click(scan.get_by_role("button", name="Pages"), "Looked at which pages were not read normally", "page-notes", 700)
    t.click("#tab-ask", "Went to asking")
    item = t.ask("when did we pay invoice F-2291", "scan-answer")
    t.click(item.locator(".cite, ul.sources button.link").first, "Opened the bank statement", "statement", 1500)


def student(t, a):
    import base64
    t.click("#tab-library", "Opened the library", "library")
    t.page.evaluate("""([name, data]) => { const files = new DataTransfer(), bytes = Uint8Array.from(atob(data), c => c.charCodeAt(0));
        files.items.add(new File([bytes], name, { type: "application/pdf" }));
        dispatchEvent(new DragEvent("dragenter", { bubbles: true, dataTransfer: files })); window.dropped = files; }""",
                    ["reading list.pdf", base64.b64encode((a.extra / "reading list.pdf").read_bytes()).decode()])
    t.step("Dragged a file over the window", "dragging")
    t.page.evaluate("() => document.getElementById('drop').dispatchEvent(new DragEvent('drop', { bubbles: true, dataTransfer: window.dropped }))")
    t.page.wait_for_timeout(700)
    t.step("Dropped it", "dropped")
    t.until("() => [...document.querySelectorAll('#docs tr')].some(r => /reading list/i.test(r.textContent) && !/Being added|% added|Waiting/.test(r.textContent))", 120)
    t.step("It can be searched", "added")
    t.page.set_input_files("#files", [str(a.extra / "reading list.pdf")])
    t.until("() => /already in the library/.test(document.getElementById('notice').textContent)", 60)
    t.step("Added the same file once more by mistake", "same-again")
    t.click("#as-covers", "Switched to covers", "covers", 2500)
    t.click(t.page.locator("#covers .cover").first, "Opened a document by its cover", "opened", 1500)
    t.click("#close", "Closed it again, back in the library", "back", 500)
    t.click("#as-list", "Switched to the list")
    row = t.page.locator("#docs tr", has_text="reading list")
    t.click(row.get_by_role("switch", name="in answers"), "Left the new document out of answers", "one-unread", 900)
    t.page.select_option("#which", "unread")
    t.page.wait_for_timeout(300)
    t.step("Showed only the documents that are left out", "only-unread")
    t.click(row.get_by_role("checkbox", name="Select"), "Selected it")
    t.click("#again", "Had it indexed again", "index-again", 900)
    t.page.select_option("#which", "")
    t.click("#tab-ask", "Went to asking")
    t.ask("zxqv blorptang", "nothing-found", wait=False)
    t.ask("what is a limiting reagent" if a.education else "what does the lease say about pets")
    with t.page.expect_download() as d:
        t.click("#save", "Saved the conversation to a file")
    t.step("The file: " + pathlib.Path(d.value.path()).read_text()[:900])


def screen_reader(t, _):
    """What a screen reader says, taken from the browser's accessibility tree."""
    t.step("The question page as a screen reader reads it:\n" + t.page.locator("body").aria_snapshot()[:1800])
    t.ask("hsr-22 oil change interval")
    t.step("The page with an answer:\n" + t.page.locator("main#ask").aria_snapshot()[:2600])
    t.click("#tab-library", "Opened the library")
    t.step("The library:\n" + t.page.locator("main#library").aria_snapshot()[:2200])


def keyboard(t, _):
    t.key("/", "Pressed / to reach the question box", "focus")
    t.page.keyboard.type("hsr-22 oil change interval")
    t.key("Enter", "Asked with Enter")
    expect(t.page.locator("#turns .answer").last).not_to_be_empty(timeout=90000)
    expect(t.page.locator("#stop")).to_be_hidden(timeout=90000)
    t.step("Answer complete", "answer")
    for _ in range(30):
        t.page.keyboard.press("Tab")
        t.log["keys"] += 1
        if t.page.evaluate("document.activeElement.className") == "cite":
            break
    t.step("Moved to the first source with Tab", "source-focused")
    t.key("Enter", "Opened it with Enter", "opened", 1500)
    t.key("ArrowRight", "Turned the page with the right arrow key", "turned", 1200)
    t.key("Escape", "Closed the page with Escape", "closed")


def model_ready(page, most=300):
    """Wait until the app's language model is loaded (or answers are off). evaluate awaits the fetch; wait_for_function did not (ux-2: technician)."""
    for _ in range(most // 2):
        if page.evaluate("async () => { const s = await (await fetch('api/state')).json(); return s.search_only || (s.ready.answers && !s.loading); }"):
            return
        page.wait_for_timeout(2000)
    raise TimeoutError("the language model did not start")


def settings(t, _):
    t.click("#tab-settings", "Opened settings and help", "settings")
    t.page.mouse.wheel(0, 900)
    t.page.wait_for_timeout(300)
    t.step("Read about privacy and the help", "help")
    t.page.mouse.wheel(0, -900)
    t.click("input[name=answers][value='0']", "Turned answers off", "answers-off", 1500)
    t.click("#tab-ask", "Went to asking")
    t.ask("security deposit", "search-only", wait=False)
    t.click("#tab-settings", "Back to settings")
    t.click("input[name=answers][value='1']", "Turned answers on again", "answers-on", 1500)
    t.page.wait_for_timeout(3000)  # the switch takes effect in the background
    model_ready(t.page)  # the next task asks
    t.step("The language model is running again", "answers-ready")


def big_library(t, _):
    """The large library (the eleven domains among some 300 documents, 48,000 pages): the library view and an answer still work at that size."""
    t.click("#tab-library", "Opened the library", "library", 2500)
    t.step("How many documents: " + t.page.locator("#docs tr").count().__str__())
    t.click("th[data-sort=date] button", "Sorted by date", "sorted", 1500)
    t.page.fill("#filter", "tide")
    t.page.wait_for_timeout(800)
    t.step("Filtered the list by a word", "filtered")
    t.click("#as-covers", "Switched to covers", "covers", 3000)
    t.page.mouse.wheel(0, 4000)
    t.page.wait_for_timeout(1500)
    t.step("Scrolled down the covers", "covers-scrolled")
    t.click("#as-list", "Switched back to the list")
    t.click("#tab-ask", "Went to asking")
    item = t.ask("harrowmere gauge plot spring and neap range", "answer")
    t.click(item.locator(".cite, ul.sources button.link").first, "Opened the first source of the answer", "page", 1500)
    t.click("#close", "Went back to the answer", "back", 400)


def desktop(t, a):
    """The installed program on the Windows desktop, driven through its own window (WebView2's debugging port), recorded on that desktop by
    tools/win_desktop.ps1, which also answers the folder dialog. The models come from the real download site."""
    p = t.page
    t.click("#setup-go", "Started the download of the models", "downloading", 5000)
    expect(p.locator("#setup")).to_be_hidden(timeout=3600000)
    p.wait_for_timeout(2500)
    t.step("The download is done and the app asks for documents", "welcome")
    t.click("#welcome-folder", "Chose to add a folder: the system's folder dialog opens", None, 8000)
    expect(p.locator("#docs tr", has_text="Searchable").first).to_be_visible(timeout=600000)
    t.step("The first documents can be searched while the others are still being indexed", "first-ready")
    expect(p.locator("#docs tr", has_text="Searchable")).to_have_count(p.locator("#docs tr").count(), timeout=1800000)
    t.step("All documents are indexed", "indexed")
    t.click("#tab-ask", "Went to asking")
    item = t.ask("how much notice before the landlord comes in", "answer")
    t.click(item.locator(".cite, ul.sources button.link").first, "Opened the first source of the answer", "page", 1500)
    t.click("#close", "Went back to the answer", "back", 400)
    item = t.ask("what does the lease say about pets and is there a deposit for them", "second")
    t.click(item.locator(".cite").last, "Opened the last source of the answer", "page2", 1500)
    t.click("#close", "Went back to the answer", "back2", 400)
    t.click("#tab-settings", "Opened settings and help", "settings", 800)
    t.click("#tab-library", "Opened the library", "library", 800)


def first_run(t, a):
    """Needs tools/ux_first.py, where the download site is a stand-in on this computer that can be told to fail."""
    import urllib.request
    site = lambda mode: urllib.request.urlopen(f"http://127.0.0.1:{a.site}/mode/{mode}").read()
    p = t.page
    t.click("#setup-go", "Started the download", "downloading", 2500)
    t.click("#setup-stop", "Paused it", "paused", 2200)
    t.click("#setup-go", "Went on with it", None, 1500)
    site("broken")
    t.step("(The connection to the download site breaks here)")
    t.until("() => /Trying again/.test(document.getElementById('setup-state').textContent)", 30)
    t.step("The app says that it is trying again", "trying-again")
    t.until("() => document.getElementById('setup-state').textContent.includes('stopped')", 180)
    t.step("The app says that the download stopped", "failed")
    site("fine")
    t.click("#setup-go", "Went on with it", "going-on", 1500)
    expect(p.locator("#setup")).to_be_hidden(timeout=300000)
    p.wait_for_timeout(2500)
    t.step("The download is done and the app asks for documents", "welcome")
    t.click("#welcome-folder", "Chose to add a folder", "add-folder")
    p.fill("#path", str(a.corpus / "legal"))
    t.step("Typed the folder (in the desktop window this is a file dialog)")
    t.click("#path-form button", "Added it", "indexing", 5000)
    expect(p.locator("#docs tr", has_text="Searchable").first).to_be_visible(timeout=180000)
    t.step("The first documents can be searched while the others are still being indexed", "first-ready")
    t.click("#tab-ask", "Went to asking", "ask-page")
    t.ask("parking bays for visitors", "search", wait=False)
    t.click(".hit", "Opened the best page", "page", 1500)
    t.click("#tab-library", "Opened the library", "library", 600)
    t.click("#folders button", "Stopped watching the folder", "not-watching", 2500)


def follows(**questions):
    """Somebody who checks each answer on the page that it comes from and goes back to it."""
    def run(t, _):
        for name, q in questions.items():
            item = t.ask(q, name)
            t.click(item.locator(".cite, ul.sources button.link").first, "Opened the first source of the answer", f"{name}-page", 1500)
            t.click("#close", "Went back to the answer", f"{name}-back", 400)
    return run


TASKS = {
    "first-run": (first_run, "Someone who has just installed the app", "Download the models in spite of a bad connection, add a folder, find something", {}),
    "big-library": (big_library, "Someone with a large library", "Find their way in some 300 documents and get an answer as fast as in a small one", {}),
    "desktop": (desktop, "Someone who has just installed the program on Windows", "Download the models, add a folder, ask, check the page", {}),
    "technician": (technician, "A workshop technician with a truck on the lift", "Find the torque for a bolt, check it on the page, get the part number", {}),
    "tenant": (tenant, "A tenant who types fast and makes mistakes", "Find what the lease says about the landlord's visits; ask something the papers don't answer", {}),
    "researcher": (researcher, "A researcher who compares papers", "Keep unread papers out of an answer, then compare two studies", {}),
    "bookkeeper": (bookkeeper, "A bookkeeper with scans and some bad files", "Add files that have problems, clean up, find a payment date in the bank statements", {}),
    "student": (student, "A student who adds files as they come", "Drop a file, look through the covers, keep it out of answers until it is read, save the answers", {}),
    "screen-reader": (screen_reader, "Someone who is blind and uses a screen reader", "Ask, hear the answer and its sources, check the library", {}),
    "keyboard": (keyboard, "Someone who can't use a mouse, on a small laptop in dark mode", "Ask, open a source, turn the page and close it with keys only",
                 {"viewport": {"width": 1100, "height": 680}, "color_scheme": "dark"}),
    "settings": (settings, "A careful user on a large monitor", "Check what the app does with the documents, turn answers off and on",
                 {"viewport": {"width": 1920, "height": 1080}, "device_scale_factor": 2}),
    "cook": (follows(amount="red lentil soup how much stock", photo="blue pot photo what colour was the ladle"), "Someone who cooks from old booklets and family recipes", "Find an amount and something seen in a photo, and check both on the page", {}),
    "nurse": (follows(dose="halvorine max mg per 24h", picture="halverine sachet colour"), "A nurse on a ward, in a hurry", "Find a maximum dose in a table and the look of a packet, and check both on the page", {}),
    "historian": (follows(pay="weavers hourly pay when mill reopened", plan="what's the mill labelled as on the plat map"), "A local historian with scans of old papers", "Find a wage in a scanned newspaper and a name on a scanned plan, and check both on the page", {}),
    "learner": (follows(exam="when is the final exam and how much is it worth", chart="harrowmere gauge plot spring and neap range"), "A student before an exam", "Find the date of the exam and read a chart, and check both on the page", {}),
    "trader": (follows(fine="fine for trading without permit first offense", hours="how late can i trade in zone b"), "Someone with a market stall who reads official rules", "Find a fine and the hours in a zone, and check both on the page", {}),
    "collector": (follows(printer="who printed the tidemill hall posters", clock="time on the clock in the lighthouse"), "Someone who collects comics and posters", "Find a name and something seen in a comic without words, and check both on the page", {}),
    "game-master": (follows(monster="fen king husk cr ac hp + the drowning grab dc", poster="haskett poster sketch what tattoo"), "A game master in the middle of a game", "Find the numbers of a monster and a detail of a drawing, and check both on the page", {}),
}


def extras(folder):
    """A damaged file, one with a password and a scan, to add during the run."""
    import io

    import pikepdf
    from PIL import Image, ImageDraw, ImageFont
    from reportlab.pdfgen import canvas
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "broken.pdf").write_bytes(b"%PDF-1.7\nthis is not really a PDF")
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.drawString(72, 720, "Payslip, private")
    c.save()
    with pikepdf.open(buf) as pdf:
        pdf.save(folder / "locked.pdf", encryption=pikepdf.Encryption(user="secret", owner="secret"))
    im = Image.new("L", (1240, 1754), 245)
    d, font = ImageDraw.Draw(im), ImageFont.load_default(44)
    for k, line in enumerate(["HARTLEY TOOLS", "Receipt 5512", "3 November 2024", "2 x clamp 14.50", "Total 29.00"]):
        d.text((160, 200 + 80 * k), line, fill=30, font=font)
    im.rotate(0.8, fillcolor=245).save(folder / "receipt.pdf", resolution=150)
    c = canvas.Canvas(str(folder / "reading list.pdf"))
    for k, line in enumerate(["Reading list, autumn term", "Week 1: Tides and coasts, chapters 1 and 2", "Week 2: Reaction rates, pages 14 to 30", "Week 3: no reading, hand in the lab report by Friday"]):
        c.drawString(72, 720 - 24 * k, line)
    c.save()
    return folder


def browser(pw):
    exe = sorted(glob.glob(os.path.expanduser("~/Library/Caches/ms-playwright/chromium_headless_shell-*/*/chrome-headless-shell")))
    return pw.chromium.launch(executable_path=exe[-1] if exe else None)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("url")
    p.add_argument("out", type=pathlib.Path)
    p.add_argument("--only", default=",".join(t for t in TASKS if t not in ("first-run", "big-library", "desktop")))
    p.add_argument("--cdp", help="drive the window of an installed program through this debugging address instead of a fresh browser (the video is the desktop's)")
    p.add_argument("--education", action="store_true", help="the library also holds the education documents")
    p.add_argument("--site", type=int, help="port of the stand-in download site, for first-run")
    local = pathlib.Path(__file__).resolve().parents[1] / "corpus/llm.local"
    corpus = json.loads(local.read_text())["corpus"] if local.exists() else "corpus"
    p.add_argument("--corpus", type=pathlib.Path, default=os.path.expanduser(os.environ.get("PDFRAG_CORPUS", corpus)))
    p.add_argument("--video", action="store_true", help="record each task as a video, OUTDIR/video/<task>.webm (Playwright's own recorder, at the window's size)")
    a = p.parse_args()
    a.extra = extras(a.out / "files")
    logs, trouble = [], []
    with sync_playwright() as pw:
        b = pw.chromium.connect_over_cdp(a.cdp) if a.cdp else browser(pw)
        for name in a.only.split(","):
            if a.cdp:
                page = b.contexts[0].pages[0]
                t = Task(page, a.out, name, *TASKS[name][1:3])
                t.step("The program's window", "start")
                try:
                    TASKS[name][0](t, a)
                    t.log["finished"] = True
                except Exception as e:
                    t.step(f"The task could not be finished: {type(e).__name__}: {str(e)[:300]}", "stuck")
                    t.log["finished"] = False
                t.log["seconds"] = round(time.time() - t.start, 1)
                logs.append(t.log)
                print(f"{name:12} {'finished' if t.log['finished'] else 'STUCK   '} {t.log['seconds']:6.1f} s", flush=True)
                continue
            run, who, goal, look = TASKS[name]
            opts = {"viewport": {"width": 1366, "height": 768}, **look}
            if a.video:
                opts |= {"record_video_dir": str(a.out / "video" / name), "record_video_size": opts["viewport"]}
            ctx = b.new_context(**opts)
            ctx.grant_permissions(["clipboard-read", "clipboard-write"])
            page = ctx.new_page()
            page.on("console", lambda m, n=name: trouble.append(f"{n}: {m.type} {m.text[:200]}") if m.type == "error" else None)
            page.on("pageerror", lambda e, n=name: trouble.append(f"{n}: {str(e)[:300]}"))
            page.goto(a.url)
            if name not in ("first-run", "desktop"):  # each task starts with the language model running and loaded (ux-2: cook asked while it restarted)
                model_ready(page)
            if name == "student":  # the file that the student drops is not in the library yet, also after an earlier recording
                page.evaluate(r"""async () => { const s = await (await fetch('api/state')).json(), ids = s.docs.filter(d => /^reading list(?: \(\d+\))?\.pdf$/.test(d.file)).map(d => d.id);
                    if (ids.length) await fetch('api/remove', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ids }) }); }""")
                page.reload()
            page.wait_for_timeout(600)
            t = Task(page, a.out, name, who, goal)
            t.step("Opened the app", "start")
            try:
                run(t, a)
                t.log["finished"] = True
            except Exception as e:
                t.step(f"The task could not be finished: {type(e).__name__}: {str(e)[:300]}", "stuck")
                t.log["finished"] = False
            t.log["seconds"] = round(time.time() - t.start, 1)
            logs.append(t.log)
            print(f"{name:12} {'finished' if t.log['finished'] else 'STUCK   '} {t.log['seconds']:6.1f} s  {t.log['clicks']} clicks  {t.log['keys']} keys  {t.n} pictures", flush=True)
            ctx.close()
            if a.video and page.video:
                made = pathlib.Path(page.video.path())
                t.log["video"] = f"video/{name}.webm"
                made.replace(a.out / t.log["video"])
                made.parent.rmdir()
        b.close()
    (a.out / "log.json").write_text(json.dumps({"tasks": logs, "browser_errors": trouble}, indent=1, ensure_ascii=False))
    print("browser errors:", trouble or "none")


if __name__ == "__main__":
    main()
