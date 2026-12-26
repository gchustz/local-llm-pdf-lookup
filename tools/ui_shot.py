"""Drive the running app in a browser and save screenshots:  tools/ui_shot.py URL OUTDIR [--dark] [--size WxH]"""
import argparse
import glob
import os
import pathlib
import time

from playwright.sync_api import sync_playwright

p = argparse.ArgumentParser()
p.add_argument("url")
p.add_argument("out", type=pathlib.Path)
p.add_argument("--dark", action="store_true")
p.add_argument("--size", default="1280x860")
p.add_argument("--ask", action="append", default=[])
p.add_argument("--search", action="store_true", help="search only, no answers")
p.add_argument("--wait", type=int, default=90, help="seconds an answer may take; a 16 GB Mac beside other work took 166")
a = p.parse_args()
a.out.mkdir(parents=True, exist_ok=True)
exe = sorted(glob.glob(os.path.expanduser("~/Library/Caches/ms-playwright/chromium_headless_shell-*/*/chrome-headless-shell")))
w, h = map(int, a.size.split("x"))
with sync_playwright() as pw:
    b = pw.chromium.launch(executable_path=exe[-1] if exe else None)
    page = b.new_page(viewport={"width": w, "height": h}, color_scheme="dark" if a.dark else "light")
    page.on("console", lambda m: print("console", m.type, m.text[:300]))
    page.on("pageerror", lambda e: print("page error", str(e)[:400]))
    page.on("requestfailed", lambda r: print("failed", r.url.split("?")[0], r.failure))
    page.goto(a.url)
    page.wait_for_timeout(700)
    page.screenshot(path=a.out / "1-start.png")
    for n, q in enumerate(a.ask, 1):
        t = time.time()
        page.fill("#q", q)
        page.press("#q", "Enter")
        page.wait_for_selector(".hit", timeout=60000)
        print(f"results {time.time() - t:.2f} s")
        if not a.search:
            page.wait_for_selector("#turns > li .sources, #turns > li .step:not(:empty)", timeout=a.wait * 1000)
            page.wait_for_selector("#stop", state="hidden", timeout=a.wait * 1000)  # not a script in the page: the app's script policy refuses that
            print(f"answer {time.time() - t:.2f} s:", page.inner_text("#turns > li .answer")[:400].replace("\n", " / "))
        page.wait_for_timeout(400)
        page.screenshot(path=a.out / f"2-answer-{n}.png")
        cite = page.query_selector(".hit" if a.search else "#turns > li .cite")
        if cite:
            cite.click()
            page.wait_for_timeout(1500)
            page.screenshot(path=a.out / f"3-cited-{n}.png")
    page.click("#tab-library")
    page.wait_for_timeout(600)
    page.screenshot(path=a.out / "4-library.png")
    page.click("#tab-settings")
    page.wait_for_timeout(400)
    page.screenshot(path=a.out / "5-settings.png", full_page=True)
    b.close()
