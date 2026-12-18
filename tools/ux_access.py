"""Check every view for nameless controls, weak contrast and small targets, light and dark:  tools/ux_access.py URL

Plain checks on the page as the browser shows it; nothing is loaded into the app and its security policy stays on."""
import glob
import os
import sys

from playwright.sync_api import sync_playwright

LOOK = """() => {
  const out = [], seen = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e); return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && !e.closest('[hidden]'); };
  const rgb = c => (c.match(/[\\d.]+/g) || [0, 0, 0, 0]).map(Number), solid = c => c.length < 4 || c[3] > 0;
  const light = c => { const [r, g, b] = c.slice(0, 3).map(v => (v /= 255) <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4); return .2126 * r + .7152 * g + .0722 * b; };
  const behind = e => { for (; e; e = e.parentElement) { const c = rgb(getComputedStyle(e).backgroundColor); if (solid(c)) return c; } return [255, 255, 255]; };
  const what = e => e.tagName.toLowerCase() + (e.id ? '#' + e.id : e.className ? '.' + e.className : '') + ' "' + (e.innerText || e.value || '').trim().slice(0, 40) + '"';
  for (const e of document.querySelectorAll('button, input, select, a, [tabindex]')) {
    if (!seen(e)) continue;
    const name = (e.ariaLabel || e.getAttribute('aria-labelledby') || e.innerText || [...(e.labels || [])].map(l => l.innerText || l.textContent).join(' ')).trim();
    if (!name) out.push('no name: ' + what(e));
    const r = e.getBoundingClientRect();
    if ((r.width < 24 || r.height < 24) && !e.matches('.cite, .link, .sources button, input[type=checkbox], input[type=radio], th button')) out.push(`small target ${Math.round(r.width)}x${Math.round(r.height)}: ` + what(e));
  }
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT), done = new Set();
  for (let n; n = walk.nextNode();) {
    const e = n.parentElement;
    if (!n.textContent.trim() || done.has(e) || !seen(e) || e.disabled || e.matches('script, option')) continue;
    done.add(e);
    const a = light(rgb(getComputedStyle(e).color)), b = light(behind(e)), ratio = (Math.max(a, b) + .05) / (Math.min(a, b) + .05), size = parseFloat(getComputedStyle(e).fontSize);
    if (ratio < (size >= 24 ? 3 : 4.5)) out.push(`contrast ${ratio.toFixed(1)}: ` + what(e));
  }
  for (const i of document.images) if (i.getAttribute('alt') === null) out.push('picture without alt: ' + i.src.slice(-40));
  const heads = [...document.querySelectorAll('h1, h2, h3')].filter(seen).map(h => +h.tagName[1]);
  if (!document.querySelector('h1')) out.push('the page has no main heading');
  if (heads.some((h, i) => i && h > heads[i - 1] + 1)) out.push('a heading level is skipped');
  if (document.documentElement.scrollWidth > innerWidth + 1) out.push(`wider than the window: ${document.documentElement.scrollWidth} > ${innerWidth}`);
  return out;
}"""
exe = sorted(glob.glob(os.path.expanduser("~/Library/Caches/ms-playwright/chromium_headless_shell-*/*/chrome-headless-shell")))
found = {}
with sync_playwright() as pw:
    b = pw.chromium.launch(executable_path=exe[-1] if exe else None)
    for scheme, width in (("light", 1280), ("dark", 1280), ("light", 720), ("light", 420)):
        page = b.new_page(color_scheme=scheme, viewport={"width": width, "height": 800})
        page.goto(sys.argv[1])
        page.wait_for_timeout(800)

        def check(view):
            for p in page.evaluate(LOOK):
                found.setdefault(p, []).append(f"{view}/{scheme}/{width}")
        check("start")
        page.fill("#q", "parking bays")
        page.press("#q", "Enter")
        page.wait_for_selector(".hit")
        page.click(".hit")
        page.wait_for_timeout(1200)
        check("results")
        for tab in ("library", "settings"):
            page.click(f"#tab-{tab}")
            page.wait_for_timeout(400)
            check(tab)
    b.close()
for p, where in found.items():
    print(f"{p}   [{', '.join(where)}]")
print(f"{len(found)} problems")
