"""Real tasks in the running app, recorded for the UX graders: every step, click, time and screenshot.

  tools/ux_run.py URL OUTDIR [--only technician,tenant] [--corpus DIR]      (the library must hold technical, legal, academic and finance; better all eleven)
Writes OUTDIR/<task>/NN-name.png and OUTDIR/log.json.
"""
import argparse
import glob
import json
import os
import pathlib
import re
import time

from playwright.sync_api import expect, sync_playwright


LISTEN = """() => { window.heard = []; const live = '[role=status], [role=alert], [aria-live]';
  const start = () => new MutationObserver(list => { for (const m of list) { const e = (m.target.nodeType === 1 ? m.target : m.target.parentElement)?.closest(live);
      const text = e && e.getAttribute('aria-live') !== 'off' && !e.closest('[hidden]') && e.innerText.replace(/\\s+/g, ' ').trim(); if (text && window.heard.at(-1) !== text) window.heard.push(text); } })
    .observe(document.body, { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ['hidden'] });
  document.body ? start() : addEventListener('DOMContentLoaded', start); }"""  # what the page announces by itself; a status line that is switched off says nothing (until ux-9 it was written down all the same)


# Notes in the page when the first words of the next answer appear, in seconds after the question was sent (g34: the recorder's own check came up to a second late).
FIRST_WORDS = """() => {
  const turns = document.getElementById("turns"), old = turns.querySelector("li"); let sent = 0;
  window.recorder_first = 0; window.recorder_watch?.disconnect();
  document.getElementById("form").addEventListener("submit", () => { sent = performance.now(); }, { capture: true, once: true });
  const watch = window.recorder_watch = new MutationObserver(() => {
    const li = turns.querySelector("li");
    if (sent && li && li !== old && li.querySelector(".answer")?.textContent.trim()) { window.recorder_first = (performance.now() - sent) / 1000; watch.disconnect(); }
  });
  watch.observe(turns, { childList: true, subtree: true, characterData: true });
}"""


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

    def drawn(self, css):
        """Waits, 3 s at most, for the pictures of this kind that stand in the window, so that a picture of the window shows what a person sees and not the
        instant before they are drawn. The caller says how long it took (ux-9: grey boxes in seven tasks, which were there for a tenth of a second)."""
        try:
            self.until(f"() => ![...document.querySelectorAll('{css}')].some(e => e.getBoundingClientRect().top < innerHeight)", 3)
        except TimeoutError:
            pass  # then the picture shows them missing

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

    def focus(self):
        """What a screen reader says about the element that has the focus: name, role, state and description, from the browser's accessibility tree."""
        cdp = self.page.context.new_cdp_session(self.page)
        try:
            at = cdp.send("Runtime.evaluate", {"expression": "document.activeElement"})["result"]["objectId"]
            node = cdp.send("Accessibility.getPartialAXTree", {"objectId": at, "fetchRelatives": False})["nodes"][0]
        finally:
            cdp.detach()
        said = [node.get(k, {}).get("value", "") for k in ("name", "role", "description")]
        said[2:2] = [f"{p['name']}: {p['value'].get('value')}" for p in node.get("properties", []) if p["name"] in ("checked", "expanded", "pressed", "selected")]
        return ", ".join(str(x)[:260] for x in said if x)

    def heard(self):
        """What the page announced by itself since the last call."""
        return self.page.evaluate("() => (window.heard || []).splice(0)")

    def caption(self, text):
        """A line of the recorder, not of the app, at the lower edge of the picture and the video."""
        self.page.evaluate("""t => { let e = document.getElementById('recorder'); if (!t) return void e?.remove();
            if (!e) { e = document.createElement('div'); e.id = 'recorder'; e.ariaHidden = 'true'; document.body.append(e);
              Object.assign(e.style, { position: 'fixed', left: '0', right: '0', bottom: '0', zIndex: 99, background: '#000', color: '#fff', font: '14px/1.4 sans-serif', padding: '5px 12px', pointerEvents: 'none', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }); }
            e.textContent = t; }""", text)

    def press(self, keys, what, shot=None, wait=300):
        """Keys, with a caption that shows them and what a screen reader says then."""
        self.heard()
        for k in keys.split(" "):
            self.page.keyboard.press(k)
            self.log["keys"] += 1
        self.page.wait_for_timeout(wait)
        said, news = self.focus(), self.heard()
        self.caption(f"Recorder: key {keys}. Screen reader: {said}")
        self.page.wait_for_timeout(500)
        self.step(f"{what}. Key: {keys}. The focus is on: {said}" + (f". Announced: {' / '.join(news)[:300]}" if news else ""), shot)
        self.caption("")

    def tab_to(self, css, what, shot=None, most=40):
        for n in range(1, most + 1):
            self.page.keyboard.press("Tab")
            self.log["keys"] += 1
            if self.page.evaluate("css => document.activeElement.matches(css)", css):
                break
        else:
            raise AssertionError(f"{css} is not within {most} Tabs")
        said = self.focus()
        self.caption(f"Recorder: key Tab, {n} times. Screen reader: {said}")
        self.page.wait_for_timeout(500)
        self.step(f"{what}. Key: Tab, {n} times. The focus is on: {said}", shot)
        self.caption("")

    def ask(self, q, shot="answer", enter=True, wait=True, writing=False):
        """Type a question and wait for the answer; notes when the results, the first words and the whole answer came."""
        p = self.page
        p.fill("#q", q)
        p.evaluate(FIRST_WORDS)
        t = time.time()
        p.keyboard.press("Enter") if enter else p.click("#form button[type=submit]")
        self.until("() => document.querySelector('#results:not(.waits) h2')", 20)
        found = time.time() - t
        self.drawn("#results .hit img.waits")
        drawn = time.time() - t
        self.step(f"Asked: {q}. Matching pages after {found:.2f} s, their small pictures after {drawn:.2f} s", f"{shot}-results")
        if not wait:
            return None
        item = p.locator("#turns > li")
        expect(item.locator(".answer")).not_to_be_empty(timeout=90000)
        first = p.evaluate("() => window.recorder_first") or time.time() - t  # the page's own clock: the check above looks only once a second
        if writing:
            p.wait_for_timeout(700)
            self.step("The answer is being written", f"{shot}-writing")
        expect(p.locator("#stop")).to_be_hidden(timeout=90000)
        whole = time.time() - t
        self.drawn("#turns img.waits")
        late = time.time() - t - whole
        self.step(f"Answer complete after {whole:.1f} s, first words after {first:.1f} s{f', its picture {late:.1f} s later' if late > 0.15 else ''}: {item.locator('.answer').inner_text()[:600]}", shot)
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
    t.click(item.get_by_role("button", name="Ask again", exact=True), "Asked the same question again", "ask-again", 600)
    t.click("#stop", "Stopped the answer", "stopped", 600)
    t.page.locator("#kind").scroll_into_view_if_needed()
    t.page.select_option("#kind", "1")
    began = time.time()
    t.until("() => !document.querySelector('#results > h2')?.textContent.startsWith('Looking')", 20)
    took = time.time() - began
    t.drawn("#results .hit img.waits")
    t.step(f"Showed only pages with a matching picture. The list was there after {took:.1f} s", "picture-results")


def bookkeeper(t, a):
    t.click("#tab-library", "Opened the library")
    t.page.set_input_files("#files", [str(a.extra / "broken.pdf"), str(a.extra / "locked.pdf"), str(a.extra / "receipt.pdf")])
    t.step("Chose three PDFs: a damaged one, one with a password and a scanned receipt", "adding")
    t.until("() => [...document.querySelectorAll('#docs tr')].filter(r => /broken|locked|receipt/i.test(r.textContent) && !/Being added|% added|Waiting/.test(r.textContent)).length >= 3", 120)
    t.page.select_option("#which", "trouble")
    t.until("() => document.querySelectorAll('#docs tr').length >= 2", 60)  # both files with problems are listed (ux-3: Select all came first)
    t.page.wait_for_timeout(300)
    t.step("Showed only documents with problems", "problems")
    t.click(t.page.get_by_role("button", name="Enter the password of locked.pdf"), "Chose to enter the password of the locked file", "password")
    t.page.keyboard.type("secret", delay=60)
    t.press("Enter", "Typed the password and pressed Enter")
    t.until("() => !document.getElementById('unlock').open && ![...document.querySelectorAll('#docs tr')].some(r => /locked/.test(r.textContent))", 60)
    t.step("The file was unlocked and left the list of problems", "unlocked")
    t.click("#all", "Selected what is left")
    t.page.once("dialog", lambda d: (t.step(f"The app asked: {d.message}"), d.accept()))
    t.click("#remove", "Removed it from the library", "removed", 1200)
    t.page.select_option("#which", "")
    t.page.wait_for_timeout(300)
    t.step("Showed the whole library again")
    scan = t.page.locator("#docs tr", has_text="scanned").first
    t.click(scan.get_by_role("button", name=re.compile("scanned page|Which pages")), "Looked at which pages were not read normally", "page-notes", 700)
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
    t.click(t.page.locator("#covers .cover:not([disabled])").first, "Opened a document by its cover", "opened", 1500)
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
    t.heard()
    t.ask("hsr-22 oil change interval")
    t.step("Announced by itself while the answer was written: " + " / ".join(t.heard())[:700])
    t.step("The page with an answer:\n" + t.page.locator("main#ask").aria_snapshot()[:2600])
    t.press("ArrowDown", "Moved to the first source of the answer, as the announcement says", "source")
    t.press("Enter", "Opened the source", "source-page", 1500)
    t.press("Escape", "Went back to the answer", "back", 500)
    t.press("ArrowDown", "Moved on to the first matching page, as the announcement says", "matching-page")
    t.click("#tab-library", "Opened the library")
    t.step("The library:\n" + t.page.locator("main#library").aria_snapshot()[:2200])


def keyboard(t, _):
    t.key("/", "Pressed / to reach the question box", "focus")
    t.page.keyboard.type("hsr-22 oil change interval")
    t.key("Enter", "Asked with Enter")
    expect(t.page.locator("#turns .answer").last).not_to_be_empty(timeout=90000)
    expect(t.page.locator("#stop")).to_be_hidden(timeout=90000)
    t.step("Answer complete", "answer")
    t.tab_to("#turns .cite", "Moved to the first source", "source-focused")
    t.press("Enter", "Opened it", "opened", 1500)
    t.press("ArrowRight", "Turned the page", "turned", 1200)
    t.press("Escape", "Closed the page", "closed")


def model_ready(page, most=300):
    """Wait until the app's language model is loaded (or answers are off). evaluate awaits the fetch; wait_for_function did not (ux-2: technician)."""
    for _ in range(most // 2):
        if page.evaluate("async () => { const s = await (await fetch('api/state')).json(); return s.search_only || (s.ready.answers && !s.loading); }"):
            return
        page.wait_for_timeout(2000)
    raise TimeoutError("the language model did not start")


def settings(t, _):
    t.click("#tab-settings", "Opened settings and help", "settings")
    t.click("#set-sum", "Looked at the language models", "models")
    t.click("#set-sum", "Folded them away again")
    t.page.mouse.wheel(0, 900)
    t.page.wait_for_timeout(300)
    t.step("Read about privacy and the help", "help")
    t.page.mouse.wheel(0, -900)
    t.click("input[name=pack][value=ttrpg]", "Chose the library type for game books", "library-type")
    t.click("input[name=pack][value=generic]", "Set it back to any documents")
    t.click("input[name=answers][value='0']", "Turned answers off", "answers-off", 1500)
    t.click("#tab-ask", "Went to asking")
    t.ask("security deposit", "search-only", wait=False)
    t.click("#tab-settings", "Back to settings")
    t.click("input[name=answers][value='1']", "Turned answers on again", "answers-on", 1500)
    t.page.wait_for_timeout(3000)  # the switch takes effect in the background
    model_ready(t.page)  # the next task asks
    t.page.wait_for_function("() => document.querySelector('#set-state').textContent.includes('is running')", timeout=20000)  # the window looks every 2 s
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
    expect(p.locator("#docs tr", has_text=re.compile("Ready|Searchable")).first).to_be_visible(timeout=600000)
    t.step("The first documents can be searched while the others are still being indexed", "first-ready")
    expect(p.locator("#docs tr", has_text=re.compile("Ready|Searchable"))).to_have_count(p.locator("#docs tr").count(), timeout=1800000)
    t.step("All documents are indexed", "indexed")
    t.click("#tab-ask", "Went to asking")
    item = t.ask("how much notice before the landlord comes in", "answer")
    t.click(item.locator(".cite, ul.sources button.link").first, "Opened the first source of the answer", "page", 1500)
    t.click("#close", "Went back to the answer", "back", 400)
    item = t.ask("what does the lease say about pets and is there a deposit for them", "second")  # the leases have no pet clause
    near = item.locator(".cite, ul.sources button.link")  # a right "not in your documents" has no marker, maybe closest pages (install-1: the driver waited on a marker)
    if near.count():
        t.click(near.last, "Opened the last source or closest page of the answer", "page2", 1500)
        t.click("#close", "Went back to the answer", "back2", 400)
    else:
        t.step("The answer says the documents don't cover this and lists no page to open")
    t.click("#tab-settings", "Opened settings and help", "settings", 800)
    t.click("#tab-library", "Opened the library", "library", 800)


def desktop_ttrpg(t, a):
    """The beta as a game master installs it: the models, the library type, a folder of game books, three questions, each checked on its page.
    In a browser (rehearsal) the folder is typed, because there is no system dialog."""
    p = t.page
    if p.locator("#setup").is_visible():
        t.click("#setup-go", "Started the download of the models", "downloading", 5000)
        expect(p.locator("#setup")).to_be_hidden(timeout=3600000)
        p.wait_for_timeout(2500)
    t.step("The app is ready and asks for documents", "welcome")
    t.click("#tab-settings", "Opened settings and help", "settings", 800)
    if "(TTRPG)" not in p.locator("label", has=p.locator("input[name=pack][value=ttrpg]")).inner_text():
        raise AssertionError("Library type does not offer TTRPG sourcebooks")
    t.click("input[name=pack][value=ttrpg]", "Chose the library type TTRPG sourcebooks, before adding any book", "library-type", 1200)
    if not p.evaluate("async () => (await (await fetch('api/state')).json()).pack === 'ttrpg'"):
        raise AssertionError("the library type did not change")
    t.click("#tab-ask", "Went back")
    t.click("#welcome-folder", "Chose to add a folder", None, 1500)
    if p.locator("#path-form").is_visible():
        p.fill("#path", str(a.corpus / "ttrpg"))
        t.click("#path-form button", "Typed the folder and added it")
    expect(p.locator("#docs tr", has_text=re.compile("Ready|Searchable")).first).to_be_visible(timeout=600000)
    t.step("The first book can be searched while the others are still being added", "first-ready")
    t.until("async () => { const s = await (await fetch('api/state')).json(); return s.docs.length >= 8 && !s.waiting.length && s.docs.every(d => d.status !== 'working'); }", 1800)
    bad = p.evaluate("async () => (await (await fetch('api/state')).json()).docs.filter(d => d.status !== 'done').map(d => d.file + ': ' + d.note)")
    p.wait_for_timeout(2500)
    t.step("All books are added" + (f"; not readable: {bad}" if bad else ""), "added")
    if bad:
        raise AssertionError(f"could not be read: {bad}")
    t.click("#tab-ask", "Went to asking")
    wrong = []  # the beta must answer a stat block, a random table and a spell, each with a source (a release requirement, 2026-12-18); the facts are those of the synthetic books
    for name, q, facts in (("stat-block", "fen king husk cr ac hp + the drowning grab dc", (r"\b8\b", r"\b16\b", r"\b136\b", r"DC\W*(?:of |is )?16")),
                           ("random-table", "coastal crypt d20 encounter table, what shows up on a 17 or 18", (r"1d4", r"brine wight")),
                           ("spell", "mirecall spell casting range and how long the mud lasts", (r"\b120\b", r"\b1 minute|one minute"))):
        item = t.ask(q, name)
        said = item.locator(".answer").inner_text()
        missing = [f for f in facts if not re.search(f, said, re.I)]
        if missing or not item.locator(".answer .cite").count():
            wrong.append(f"{name}: " + (f"not in the answer: {missing}" if missing else "no source marker"))
            t.step(f"CHECK FAILED, {wrong[-1]}")
            if not item.locator(".cite").count():
                continue
        t.click(item.locator(".cite").first, "Opened the first source of the answer", f"{name}-page", 1500)
        t.step(f"The page view shows: {p.locator('#viewer-title').inner_text()}, {p.locator('#viewer-page').inner_text()}, {p.locator('#marks > div').count()} marks")
        t.click("#close", "Went back to the answer", f"{name}-back", 400)
    if wrong:
        raise AssertionError("; ".join(wrong))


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
    p.wait_for_timeout(20000)
    t.step("Twenty seconds later it is still trying", "still-trying")
    site("fine")
    t.step("(The connection is back)")
    t.click("#setup-now", "Pressed Try now", "going-on", 1500)
    expect(p.locator("#setup")).to_be_hidden(timeout=300000)
    p.wait_for_timeout(2500)
    t.step("The download is done and the app asks for documents", "welcome")
    t.click("#welcome-folder", "Chose to add a folder", "add-folder")
    p.fill("#path", str(a.corpus / "legal"))
    t.step("Typed the folder (in the desktop window this is a file dialog)")
    t.click("#path-form button", "Added it", "indexing", 5000)
    expect(p.locator("#docs tr", has_text=re.compile("Ready|Searchable")).first).to_be_visible(timeout=180000)
    t.step("The first documents can be searched while the others are still being indexed", "first-ready")
    t.click("#tab-ask", "Went to asking", "ask-page")
    t.ask("parking bays for visitors", "search", wait=False)
    t.click(".hit", "Opened the best page", "page", 1500)
    t.click("#tab-library", "Opened the library", "library", 600)
    t.click("#folders button", "Stopped watching the folder", "not-watching", 2500)


def follows(**questions):
    """Somebody who checks each answer on the page that it comes from and goes back to it."""
    def run(t, _):
        for k, (name, q) in enumerate(questions.items()):
            item = t.ask(q, name)
            if k:  # the same once more without the mouse: the panel could not judge keys, screen reader and the way back from clicks (ux-5: Astra, 14 tasks)
                t.tab_to("#turns .cite, #turns ul.sources button", "Moved to the first source of the answer", f"{name}-focus")
                t.press("Enter", "Opened it", f"{name}-page", 1500)
                t.press("Escape", "Went back to the answer", f"{name}-back", 500)
                continue
            t.click(item.locator(".cite, ul.sources button.link").first, "Opened the first source of the answer", f"{name}-page", 1500)
            t.click("#close", "Went back to the answer", f"{name}-back", 400)
    return run


TASKS = {
    "first-run": (first_run, "Someone who has just installed the app", "Download the models in spite of a bad connection, add a folder, find something", {}),
    "big-library": (big_library, "Someone with a large library", "Find their way in some 300 documents and get an answer as fast as in a small one", {}),
    "desktop": (desktop, "Someone who has just installed the program on Windows", "Download the models, add a folder, ask, check the page", {}),
    "desktop-ttrpg": (desktop_ttrpg, "A game master who has just installed the beta on Windows", "Download the models, set the library type, add the game books, ask three questions and check each on its page", {}),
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
    for k, line in enumerate(("Payslip, private", "Hollin Ridge Joinery Ltd, payslip for the month of May 2024", "Employee: bench joiner, full time, paid monthly by bank transfer",
                              "Gross pay for the month: 2,480.00", "Income tax and insurance taken off: 512.40", "Net pay sent to the bank on 31 May 2024: 1,967.60")):
        c.drawString(72, 720 - 22 * k, line)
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
    return pw.chromium.launch(executable_path=exe[-1] if exe else None, ignore_default_args=["--hide-scrollbars"])  # as a person sees the window (ux-7: a page wider than its frame looked cut off)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("url")
    p.add_argument("out", type=pathlib.Path)
    p.add_argument("--only", default=",".join(t for t in TASKS if t not in ("first-run", "big-library", "desktop", "desktop-ttrpg")))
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
            ctx.add_init_script(f"({LISTEN})()")
            page = ctx.new_page()
            page.on("console", lambda m, n=name: trouble.append(f"{n}: {m.type} {m.text[:200]}") if m.type == "error" else None)
            page.on("pageerror", lambda e, n=name: trouble.append(f"{n}: {str(e)[:300]}"))
            page.goto(a.url)
            if name not in ("first-run", "desktop", "desktop-ttrpg"):  # each task starts with the language model running and loaded (ux-2: cook asked while it restarted)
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
