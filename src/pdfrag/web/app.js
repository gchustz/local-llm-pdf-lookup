"use strict";
const $ = id => document.getElementById(id);
const make = (tag, props = {}, ...kids) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e; };
const post = (url, body) => fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
  .then(async r => { const d = await r.json(); if (!r.ok) throw new Error(d.error || r.statusText); return d; });
let state = { docs: [], waiting: [], working: {}, tries: [], log: [], folders: [] }, talk = [], running = null, shown = null;
const picked = new Set();
async function copy(text) {
  try { await navigator.clipboard.writeText(text); } catch {  // some windows don't offer the clipboard to pages
    const area = make("textarea", { value: text, className: "sr" });
    document.body.append(area); area.select(); document.execCommand("copy"); area.remove();
  }
}

// --- answers. Text from documents and from the model is only ever added as text, never as HTML.
const day = d => {  // 2025-09-22, 2025-09 or 2025; a span such as 1921-1924 stays as it is
  const span = /^(\d{4}(?:-\d\d){0,2})\s*(?:to|–|-)\s*(\d{4}(?:-\d\d){0,2})$/.exec(d || "");
  if (span) return `${day(span[1]).replace(/^\d+ /, "")} – ${day(span[2]).replace(/^\d+ /, "")}`;  // Sep 1919 – Jun 1925: fits the column at 1366 px (ux-1: researcher)
  if (d && !/^\d{4}(-\d\d){0,2}$/.test(d)) return d.replace(/(\d)-(?=\d{4}\b)/g, "$1–");
  const [y, m, n] = (d || "").split("-");
  return y ? [n && +n, m && "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" ")[m - 1], y].filter(Boolean).join(" ") : "";
};
const source = c => `${c.title}${c.dated ? ` (${day(c.dated)})` : ""}, p. ${c.page}`;
function inline(text, cites, into) {
  for (const part of text.split(/(\*\*[^*]+\*\*|\[\d+\](?:\s*\[\d+\])*)/)) {
    if (/^\*\*/.test(part)) inline(part.slice(2, -2), cites, into.appendChild(make("strong")));
    else if (/^\[\d+\]/.test(part)) for (const [, n] of part.matchAll(/\[(\d+)\]/g)) {
      const c = cites[n], mark = cites.marks?.[cites.next++];
      if (c) into.append(make("button", { className: "cite", textContent: `[${n}]`, title: source(c), ariaLabel: `Source ${n}: ${source(c)}`, onclick: () => { view(c.doc, c.page, { ...mark, best: c.box }); to_viewer(); } }));
      else into.append(make("span", { className: "cite", textContent: `[${n}]` }));
    } else into.append(part);
  }
  return into;
}
const ALSO = /^\W*also in (?:your|the) documents\W*$/i;
function render(text, cites, into) {
  into.replaceChildren();
  const lines = text.split("\n");
  let also = false;  // past the heading of the second part
  for (let i = 0; i < lines.length;) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }
    if (/^\s*\|/.test(line)) {
      const table = make("table");
      for (; i < lines.length && /^\s*\|/.test(lines[i]); i++) {
        if (/^[\s|:-]+$/.test(lines[i])) continue;
        const row = table.appendChild(make("tr"));
        for (const c of lines[i].trim().replace(/^\||\|$/g, "").split("|")) row.append(inline(c.trim(), cites, make(table.rows.length === 1 ? "th" : "td")));
      }
      into.append(table);
    } else if (/^\s*([-*•]|\d+[.)])\s/.test(line)) {
      const list = make(/^\s*\d/.test(line) ? "ol" : "ul");
      if (list.tagName === "OL") list.start = parseInt(line.trim(), 10);
      for (; i < lines.length && /^\s*([-*•]|\d+[.)])\s/.test(lines[i]); i++) {
        const li = list.appendChild(inline(lines[i].replace(/^\s*([-*•]|\d+[.)])\s+/, ""), cites, make("li")));
        const old = also && [...lines[i].matchAll(/\[(\d+)/g)].map(m => cites[m[1]] && aged(cites[m[1]].doc)).find(Boolean);
        if (old) li.prepend(make("span", { className: "aged-tag", textContent: `${old[0].startsWith("Older edition") ? "Older, replaced by" : "Older value, changed by"} ${old[1].title}: ` }));  // ux-1: technician's 115 N·m stood unlabelled
      }
      into.append(list);
    } else if (ALSO.test(line)) { also = true; into.append(make("h3", { className: "also", textContent: "Also in your documents" })); i++; }  // the second part: other sources, one line each
    else { into.append(inline(line.replace(/^#+\s*/, ""), cites, make("p"))); i++; }
  }
}

let seek = 0;
function seeking(q) {  // the pages of the last question must not pass for the answer to this one; a quick search replaces them at once
  const box = $("results");
  clearTimeout(seek); box.classList.add("waits");
  seek = setTimeout(() => {
    const head = make("h2", { textContent: `Searching for “${q}”…` });
    box.classList.add("stale"); box.querySelector("h2") ? box.querySelector("h2").replaceWith(head) : box.prepend(head);
  }, 150);
}
async function ask(q) {
  $("hint").hidden = true;
  running?.abort(); seeking(q);
  origin = ""; $("cols").classList.remove("alone");
  if (!$("viewer").hidden && $("viewer").parentElement === $("cols")) { $("viewer").hidden = true; if (history.state === "page") history.replaceState(null, ""); }  // the old answer's page goes with it (ux-2: technician)
  if (!state.ready.answers) await refresh().catch(() => {});  // the window's state may be a moment old, as right after it opened (ux-2 recording: technician)
  if (!state.ready.answers && state.loading && !state.search_only) {  // the model is being loaded: wait for it in view rather than answer with pages only
    const wait = make("p", { className: "step", role: "status" }), began = Date.now();
    $("turns").replaceChildren(make("li", {}, make("h2", { textContent: q }), wait));
    for (let k = 0; k < 90 && !state.ready.answers && state.loading && !state.search_only; k++) {
      wait.textContent = `Starting the language model… ${Math.round((Date.now() - began) / 1000)} s`;
      await new Promise(r => setTimeout(r, 2000));
      await refresh().catch(() => {});
    }
  }
  if (!state.ready.answers) {  // no language model (yet): the matching pages are the answer, and the window says why (ux-2 recording: cook asked while it restarted)
    $("turns").replaceChildren(...(state.search_only || state.problem ? [] : [make("li", {}, make("p", { className: "step", role: "status", textContent: "The language model is still starting, so here are the matching pages. Ask again in a moment for a written answer." }))]));
    return search_(q).then(r => results(r, q)).catch(e => { $("results").textContent = e.message; });
  }
  const stop = running = new AbortController(), all = !$("only-read").checked;
  const body = make("div", { className: "answer" }), step = make("p", { className: "step", textContent: "Searching…" });
  const item = make("li", {}, make("h2", { textContent: q }), body, step);
  item.dataset.pending = JSON.stringify(coming());  // what could not be searched yet: the answer says so (ux-3: bookkeeper took a flat denial as final)
  for (const l of state.log) if (l.good === "answers") gone.add(l.at);  // used by now
  $("earlier").prepend(...$("turns").children); $("past").hidden = !$("earlier").children.length;
  $("past-title").textContent = `Earlier in this conversation (${$("earlier").children.length})`;  // the answer to this question leads, the ones before it follow below
  $("turns").replaceChildren(item); scrollTo(0, 0);
  $("stop").hidden = false; $("fresh").hidden = false;
  let text = "", finished = false;
  const began = Date.now(), ticking = setInterval(() => { if (step.dataset.say && step.textContent) step.textContent = `${step.dataset.say}… ${Math.round((Date.now() - began) / 1000)} s`; }, 1000);
  const leans = talk.length && (q.trim().split(/\s+/).length <= 3 || /^\W*(?:and|but|what about|how about|it|its|that|this|they|them|those|which one)\b/i.test(q));  // only a follow-up that leans on the question before searches with it (ux-1: game master, trader)
  try {
    post("api/search", { q: leans ? `${talk.at(-1)[0]} ${q}` : q, all, pictures: !!$("kind").value }).then(r => { results(r, q); if (/^Searching/.test(step.textContent)) step.textContent = r.hits.length ? `Found ${r.hits.length} matching ${r.hits.length === 1 ? "page" : "pages"}; reading them…` : "Reading the closest passages…"; }).catch(e => { $("results").textContent = e.message; });
    const r = await fetch("api/ask", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ q, all, history: talk.slice(-3) }), signal: stop.signal });
    if (!r.ok) throw new Error((await r.json()).error);
    const reader = r.body.pipeThrough(new TextDecoderStream()).getReader();
    for (let buffer = ""; ;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += value;
      const events = buffer.split("\n\n");
      buffer = events.pop();
      for (const e of events.map(x => JSON.parse(x.slice(6)))) {
        if (e.searches) step.textContent = "Reading the pages…";
        if (e.reading) step.textContent = "Going through the whole document…";
        if (e.thinking) step.dataset.say = e.notes ? `Noting what each document says: ${e.notes} ${e.notes === 1 ? "line" : "lines"} so far` : "Noting what each document says";
        if (e.checking) step.dataset.say = "Checking the answer against the pages";
        if (e.thinking || e.checking) step.textContent = `${step.dataset.say}… ${Math.round((Date.now() - began) / 1000)} s`;
        if (e.evidence) {
          const pages = new Set(e.evidence.map(x => x[0])).size;
          const n = shown_pages, more = pages - n, word = k => k === 1 ? "page" : "pages";
          step.textContent = !pages ? "Writing the answer…" : n && more > 0 ? `Reading the ${n === 1 ? "matching page" : `${n} matching pages`} below and ${more} more ${word(more)} that came close…` : `Reading ${pages === 1 ? "the matching page" : `the ${pages} matching pages`}…`;
        }
        if (e.text) { text += e.text; step.textContent = ""; render(text, {}, body); }
        if (e.error) throw new Error(e.error);
        if (e.done) { finished = true; finish(q, e.done, body, item); }
      }
    }
    step.textContent = finished ? "" : "The answer stopped early.";
  } catch (e) {
    step.textContent = e.name === "AbortError" ? "Stopped." : `No answer: ${e.message}`;
  }
  clearInterval(ticking);
  if (running === stop) { running = null; $("stop").hidden = true; }
}
const told = (marks, n, c) => {  // in the list of sources a page stands for all that the answer took from it
  const all = (marks || []).filter(m => m.n === +n);
  return { parts: [...new Set(all.flatMap(m => m.parts))], keys: [...new Set(all.flatMap(m => m.keys || []))], boxes: all.flatMap(m => m.boxes), best: c.box };
};
function finish(q, done, body, item) {
  render(done.text, { ...done.citations, marks: done.marks, next: 0 }, body);
  const list = make("ul", { className: "sources" });
  for (const [n, c] of Object.entries(done.citations)) {  // each with the passage itself, so that the answer can be checked at a glance
    const go = () => { view(c.doc, c.page, told(done.marks, n, c)); to_viewer(); };
    list.append(make("li", {}, make("button", { className: "link", textContent: `[${n}] ${source(c)}`, onclick: go }), ...old_note(c.doc),
      ...((c.pictures || []).length && !(c.quotes || []).length ? [make("small", { className: "aged", textContent: "Read from the picture by the app: check it on the page." })] : []),  // ux-2: collector
      ...(c.quotes || []).map(x => make("q", { textContent: x })),
      ...(c.pictures || []).map(b => make("button", { className: "cut", title: `Open ${source(c)}`, onclick: go }, make("img", { src: `api/page?doc=${c.doc}&page=${c.page}&box=${b}`, loading: "eager", alt: `Picture on page ${c.page}` })))));
  }
  const denied = /^\W*(?:your |the )?documents? (?:do|does|did)(?: not|n't)|^\W*none of (?:your|the) documents/i.test(done.text);
  if (denied) for (const q of list.querySelectorAll("q")) q.remove();  // closest pages, not evidence (ux-2: student, bookkeeper)
  const pending = JSON.parse(item.dataset.pending || "[]"), one = pending.length === 1;
  const unsearched = pending.length ? `${one ? pending[0] : either(pending.slice(0, 3)) + (pending.length > 3 ? ` and ${pending.length - 3} more` : "")} ${one ? "was" : "were"} still being added when you asked, so ${one ? "it was" : "they were"} not searched. Ask again when ${one ? "it is" : "they are"} done.` : "";
  if (unsearched) body.after(make("p", { className: "step unsearched", role: "note", textContent: unsearched }));
  if (list.children.length) item.append(make("h3", { textContent: denied ? "Closest pages (they don't answer this)" : "What the documents say" }), list);
  if ((done.closest || []).length) {  // a denial: where to look next, beside the answer and not in it
    item.append(make("h3", { textContent: "Closest pages (they don't answer this)" }), make("ul", { className: "sources" }, ...done.closest.map(c =>
      make("li", {}, make("button", { className: "link", textContent: source(c), onclick: () => { view(c.doc, c.page, { best: c.box }); to_viewer(); } }), ...old_note(c.doc)))));
    if (done.searched) item.append(make("p", { className: "step", textContent: done.searched }));
  }
  const sources = Object.entries(done.citations).map(([n, c]) => `[${n}] ${source(c)}`);
  const take = make("button", { className: "link", textContent: "Copy with sources", onclick: async () => {
    await copy(`${done.text}\n\n${sources.join("\n")}`.trim());
    take.textContent = "Copied";
    setTimeout(() => { take.textContent = "Copy with sources"; }, 1500);
  } });
  item.append(make("p", { className: "acts" }, take, make("button", { className: "link", textContent: "Ask again", onclick: () => ask(q) })));
  talk.push([q, done.text]);
  saved.push(`## ${q}\n\n${done.text}\n${unsearched ? `\n${unsearched}\n` : ""}${sources.length ? `\nSources:\n${sources.map(s => `- ${s}`).join("\n")}\n` : ""}`);
  $("save").hidden = false;
  ahead(done);
}
const saved = [];
async function save() {
  const text = `# Questions to my library, ${new Date().toLocaleString()}\n\n${saved.join("\n")}`, name = `answers-${new Date().toISOString().slice(0, 10)}.md`;
  if (state.desktop) return void post("api/save", { name, text }).catch(e => { $("busy").textContent = e.message; });
  const a = make("a", { href: URL.createObjectURL(new Blob([text], { type: "text/markdown" })), download: name });
  a.click();
  URL.revokeObjectURL(a.href);
}

// --- matching pages
function wanted(q) {  // finds the words of the question, whole and with the usual endings
  const words = [...new Set(q.toLowerCase().match(/[\p{L}\p{N}]{2,}/gu) || [])].filter(w => !FILLER.has(w)).map(stem);
  return words.length ? new RegExp(`(?<![\\p{L}\\p{N}])(?:(${[...new Set(words)].join(")|(")}))(?:e|s|es|d|ed|ing|y|ies)?(?![\\p{L}\\p{N}])`, "giu") : null;
}
const stem = w => [/(?<=.{3})(?:ies|y)$/, /(?<=.{2}(?:s|x|z|ch|sh))es$/, /(?<=.{2}[^s])s$/, /(?<=.{4})(?:ing|ed)$/].reduce((v, e) => v === w ? w.replace(e, "") : v, w);  // so that one and many are marked alike
function fitting(h, at, seen) {  // how much of the question a page has: rare words count more than common ones
  const text = `${h.title} ${h.passages.map(p => `${p.section} ${p.text}`).join(" ")}`;
  h.has = new Set([...text.matchAll(at)].map(m => m.slice(1).findIndex(Boolean)));
  for (const k of h.has) seen[k] = (seen[k] || 0) + 1;
}
function marked(text, q, into) {
  const at = wanted(q);
  if (!at) { into.append(text); return into; }
  let end = 0;
  for (const m of text.matchAll(at)) { into.append(text.slice(end, m.index), make("mark", { textContent: m[0] })); end = m.index + m[0].length; }
  into.append(text.slice(end));
  return into;
}
const FILLER = new Set("a an and any are as at be been by can could did do does for from get had has have how i if in into is it its me my no not of on or our should so than that the their them then there these they this to was we were what when where which who why will with would you your".split(" "));
function aged(doc) {  // [what to say about an old edition or a document that was changed later, the newer document]
  const [by, whole] = state.docs.find(d => d.id === doc)?.newer || [], newer = state.docs.find(d => d.id === by);
  return newer ? [whole ? "Older edition, replaced by " : "Older in parts, changed by ", newer] : null;
}
const old_note = doc => { const a = aged(doc); return a ? [make("small", { className: "aged", textContent: a[0] + a[1].title })] : []; };
const short = (text, n) => text.length <= n ? text : `${text.slice(0, n).replace(/\s+\S*$/, "").replace(/[\s.,;:]+$/, "")}…`;
const bullet = /^\s*(?:[-*•–]|\d+[.)])\s/;
function extract(lines, at, n) {  // the part of a passage that has the words, each point of a list on a line of its own
  let from = 0;
  if (at) { const hit = lines.findIndex(l => l.match(at)); if (hit > 0 && lines.slice(0, hit).join(" ").length > n / 2) from = hit; }
  const text = lines.slice(from).map((l, k) => (k ? bullet.test(l) ? "\n" : " " : "") + l.replace(/[|\n]+/g, " ").trim()).join("");
  return (from ? "… " : "") + short(text, n);
}
let shown_pages = 0;
let last = "", searched = 0, none = false;  // the last search, how many documents it could look through, whether it found nothing
const able = () => state.docs.filter(d => d.status !== "working").length, coming = () => [...new Set([...(state.working.file && !state.working.later ? [state.working] : []), ...state.docs.filter(d => d.status === "working"), ...state.waiting].map(d => d.file))];
function late() {  // while documents are being added a search may miss them
  const p = $("late"), names = coming(), grown = able() > searched;
  if (!p) return;
  const reading = scrollY > 60 || $("turns").children.length || !$("viewer").hidden;  // then nothing moves under the reader's eyes
  if (grown && last && (none || !reading)) { results_again(); return; }
  const w = state.working;
  p.hidden = !names.length && !grown;
  const which = names.length === 1 ? names[0] : `${names.length} documents`, one = names.length === 1;
  const text = !names.length ? "More documents can be searched now. " : none && !searched ? `It runs by itself as soon as ${one ? which : "the first document"} can be searched. `
    : `${which} ${one ? "is" : "are"} ${state.disk ? "waiting for disk space" : "still being added"} and can't be searched yet.${none ? " This search runs again by itself when that is done." : ""} `;
  const now = none && w.file && !w.later && !state.disk ? share(w) : null;
  const how = [stage(w), remaining(w)].filter(Boolean).map(sentence).join(" ");
  if (p.dataset.text === text + grown + now + how) return;
  p.dataset.text = text + grown + now + how;
  p.replaceChildren(text, ...(grown ? [make("button", { className: "link", textContent: "Search again", onclick: results_again })] : []), ...(now === null ? [] : [make("span", { className: "line" }, make("progress", { max: 100, ...(now ? { value: now } : {}), ariaLabel: `Adding ${w.file}` }), ` ${how}`)]));
}
const pictured = h => ["picture", "figure"].includes(h.passages[0].kind);
const search_ = q => post("api/search", { q, all: !$("only-read").checked, pictures: !!$("kind").value });
const results_again = () => seeking(last) || search_(last).then(r => results(r, last)).catch(e => { $("results").textContent = e.message; });
function results({ hits, unread, words }, q) {
  if (words) setTimeout(() => { if (last === q && $("viewer").hidden) search_(q).then(r => last === q && results(r, q)).catch(() => {}); }, 1500);  // the search by meaning was not there for a moment
  last = q; searched = able(); none = !hits.length;
  const box = $("results");
  const alone = !$("turns").children.length;  // without a written answer nothing else on the screen says what was asked
  clearTimeout(seek); box.classList.remove("stale", "waits"); $("soon").hidden = true;
  const at = wanted(q), far = at && hits.length && !hits.some(h => `${h.title} ${h.passages.map(p => `${p.section} ${p.text}`).join(" ")}`.match(at));
  const seen = {}, worth = h => [...h.has || []].reduce((sum, k) => sum + Math.log(1 + hits.length / seen[k]), 0);
  if (at) for (const h of hits) fitting(h, at, seen);
  const most = Math.max(...hits.map(worth)), weak = (h, k) => at && !far && most > 0 && k > 1 && worth(h) < 0.5 * most && (worth(h) > 0 || k > 2);  // the search knows best what leads; further down, a page with only a common word is a weak one
  const good = hits.filter((h, k) => !weak(h, k)), rest = hits.filter(weak), pages = n => n === 1 ? "1 matching page" : `${n} matching pages`;
  shown_pages = good.length;  // the progress line counts the same pages (ux-3: "Reading 40 passages on 14 pages" over a list of 6)
  box.replaceChildren(make("h2", { className: none && !searched ? "loud" : "", textContent: none && !searched ? `Your search for “${q}” is waiting` : `${none ? "No matching pages" : good.length >= 12 ? "The 12 best matching pages" : pages(good.length)}${alone ? ` for “${q}”` : ""}` }));
  const left_out = $("only-read").checked ? state.docs.filter(d => !d.read).length : 0;
  if (far) box.append(make("p", { className: "step", textContent: "Your words don't stand in any of these passages. They are only the closest in meaning, and may be about something else." }));
  box.append(make("p", { id: "late", className: none ? "" : "step", hidden: true }));
  late();
  if (none && coming().length) refresh();  // the progress stands here now, and no longer at the top
  if (none && searched) box.append(make("p", { textContent: `${searched === 1 ? "One document was" : `${searched - left_out} documents were`} searched. Try other or fewer words.` }));
  if (none && left_out) box.append(make("p", {}, `${left_out === 1 ? "One document that you left out of answers was" : `${left_out} documents that you left out of answers were`} skipped. `, make("button", { className: "link", textContent: "Search everything", onclick: () => { $("only-read").checked = false; results_again(); } })));
  if (unread.length) {  // a warning that stays and offers the way out (ux-2: researcher, whose answer named the wrong paper)
    const ids = state.docs.filter(d => !d.read && unread.includes(d.title)).map(d => d.id);
    box.append(make("p", { className: "left-warn", role: "note" }, `${unread.length === 1 ? "A document that you left out of answers may fit better" : "Documents that you left out of answers may fit better"}: ${unread.join("; ")}. The answer below does not use ${unread.length === 1 ? "it" : "them"}. `,
      ...(ids.length ? [make("button", { className: "link", textContent: unread.length === 1 ? "Use it and ask again" : "Use them and ask again", onclick: () => post("api/read", { ids, read: true }).then(refresh).then(() => ask(q)) })] : [])));
  }
  const one = new Set(hits.map(h => h.doc)).size === 1;  // then the title tells nothing, and the heading comes first
  let into = box;
  for (const [k, h] of [...good, ...rest].entries()) {
    if (k === good.length) {
      const name = `${rest.length === 1 ? "1 weaker match" : `${rest.length} weaker matches`}`;
      into = make("details", { open: good.length < 2 }, make("summary", { textContent: `${name}: only some of your words, or a similar meaning` })); box.append(into);
    }
    const count = p => at ? new Set([...`${p.text} ${p.text ? "" : p.section}`.matchAll(at)].map(m => m.slice(1).findIndex(Boolean))).size : 0, pic = pictured(h);
    const best = (pic ? h.passages : [...h.passages].sort((a, b) => count(b) - count(a))).find(p => p.text) || h.passages[0];
    const src = `api/page?doc=${h.doc}&page=${h.page}` + (pic ? `&box=${h.passages[0].box}` : "") + "&small=1";
    const caption = pic && (best.text.split("\n")[0].trim().match(/^(?:fig(?:ure)?\.?|exhibit|plate|map|chart|diagram|photo(?:graph)?|illustration|drawing|sketch)\b.{3,120}$/i) || [])[0];
    const path = best.section.replace(h.title, "").replace(/^ > /, "").split(" > ").filter(Boolean), head = caption || (one && path.length ? path.pop() : h.title);
    const lines = best.text.split("\n").slice(caption ? 1 : 0), sentences = lines.filter(l => /[.!?]$/.test(l.trim()));  // a drawing's loose labels make no sentence
    const said = best.kind !== "figure" ? lines : !caption ? lines.filter((l, i) => !i || sentences.includes(l)) : sentences.length ? sentences : [lines.map(l => l.trim()).filter(Boolean).join(" · ")];
    const only_head = at && !far && h.passages.every(p => !p.text.match(at)) && h.passages.some(p => p.section.match(at));
    const tell_id = `hit-${k}-${Math.random().toString(36).slice(2, 7)}`;
    into.append(make("button", { className: `hit${pic ? " pic" : ""}`, ariaLabel: `${pic ? "Picture: " : ""}${head}, page ${h.page}${head === h.title ? "" : `, in ${h.title.slice(0, 80)}`}`, onclick: () => view(h.doc, h.page, { parts: pic || !best.text ? [] : lines, best: h.passages[0].box }) },
      make("img", { src, loading: k < 4 ? "eager" : "lazy", alt: "", className: "waits", onload: e => e.target.classList.remove("waits") }),
      make("div", {}, marked(`${head}, p. ${h.page}`, q, make("strong")), ...old_note(h.doc), marked([head === h.title ? "" : h.title, ...path].filter(Boolean).join(" > "), q, make("small", {}, ...(pic ? [make("span", { className: "tag", textContent: "Picture" })] : []))),
        marked(extract(said, at, 290), q, make("p", { id: tell_id }, ...(only_head ? [make("span", { className: "only-head", textContent: "Only the heading has your words. " })] : []))))));
    into.lastElementChild.setAttribute("aria-describedby", tell_id);  // the name is short; the passage is read after it (ux-2: screen reader)
  }
}

// --- page viewer
let place = () => {}, zoom = 1;
const sharp = () => zoom * devicePixelRatio > 1.3;
const address = (doc, page) => `api/page?doc=${doc}&page=${page}${sharp() ? "&large=1" : ""}`;
const zoomed = by => {
  zoom = Math.min(4, Math.max(1, zoom * by));
  $("sheet").style.setProperty("--zoom", zoom); place();
  aimed?.isConnected && aimed.scrollIntoView({ block: "center", inline: "center" });  // zooming stays on the marked line (ux-2: technician)
  const want = address(shown.doc, shown.page), next = new Image();  // a sharper picture, swapped in when it is there
  if ($("page").getAttribute("src") !== want && sharp()) { next.onload = () => { if (want === address(shown.doc, shown.page)) { $("page").onload = null; $("page").src = want; } }; next.src = want; }
};
let aimed = null, opener = null;  // the mark that the page view points at; what opened the page, for the way back
let origin = "", left = 0;  // left: how far the answers were scrolled when the page was opened
const places = new Map();  // where the parts of a page stand, asked for once
const place_of = (doc, page, parts, keys = []) => {
  const key = JSON.stringify([doc, page, parts, keys]);
  if (!places.has(key)) places.set(key, post("api/place", { doc, page, parts, keys }).catch(() => { places.delete(key); return {}; }));
  return places.get(key);
};
async function ahead(done) {  // the cited pages are made ready while the answer is being read
  for (const m of (done.marks || []).slice(0, 12)) {
    const c = done.citations[m.n];
    if (!c) continue;
    await place_of(c.doc, c.page, m.parts, m.keys || []);
    await new Promise(r => { const i = new Image(); i.onload = i.onerror = r; i.src = address(c.doc, c.page); });
  }
}
const to_viewer = () => { $("viewer-title").tabIndex = -1; $("viewer-title").focus({ preventScroll: true }); };  // keyboard and screen reader land on the opened page (ux-1: keyboard)
function from_library(doc) {  // the page opens over the library, which stays where it was (ux-1: student, a cover switched to Ask)
  $("library").prepend($("viewer"));
  view(doc, 1); origin = `open-${doc}`;
  $("close").textContent = "← Back to library"; $("close").ariaLabel = "Back to the library";
  $("close").focus();
}
history.scrollRestoration = "manual";
const shut = () => history.state === "page" ? history.back() : shut_now();  // the browser's Back button does the same as the cross
addEventListener("popstate", () => { if (!$("viewer").hidden) shut_now(); });
function shut_now() {
  $("viewer").hidden = true; $("cols").classList.remove("alone");
  if (!origin) { scrollTo(0, left); opener?.isConnected && opener.focus({ preventScroll: true }); }  // back where the page was opened from (ux-2: keyboard)
  if (origin) {
    const key = origin; origin = "";
    $("cols").append($("viewer")); $("close").textContent = "×"; $("close").ariaLabel = "Close page";
    library(); document.querySelector(`[data-key="${key}"]`)?.focus();
  }
}
function view(doc, page, where) {  // where: {parts of the page's text, boxes of pictures, best: the box to fall back on}
  const d = state.docs.find(x => x.id === doc);
  if (!d || page < 1 || page > d.pages) return;
  const now = shown = { doc, page }, wanted = where ? place_of(doc, page, where.parts || [], where.keys || []) : null;
  if ($("viewer").hidden) { left = scrollY; opener = document.activeElement; if (history.state !== "page") history.pushState("page", ""); }
  aimed = null;
  $("viewer").hidden = false;
  $("viewer-title").textContent = d.title;
  $("viewer-page").textContent = `page ${page} of ${d.pages}`;
  const a = aged(doc);
  $("viewer-aged").hidden = !a;
  if (a) $("viewer-aged").replaceChildren(a[0], make("button", { className: "link", textContent: a[1].title, onclick: () => view(a[1].id, 1) }));
  $("prev").disabled = page === 1; $("next").disabled = page === d.pages;
  const img = $("page"), marks = $("marks");
  marks.replaceChildren();
  img.alt = `${d.title}, page ${page}`;
  const show = async () => {
    img.onload = img.onerror = null;
    img.classList.remove("waits");
    if ($("viewer-note").textContent === "Loading the page…") $("viewer-note").textContent = "";
    if (!where) return;
    const { width, height, boxes, strong = [] } = await wanted;
    if (!width || shown !== now) return;
    const all = [...boxes, ...(where.boxes || [])];
    if (!all.length && where.best) all.push(where.best);
    const some = [...all.filter(b => b[2] > b[0]).sort((a, b) => a[1] - b[1]), ...strong.filter(b => b[2] > b[0]).sort((a, b) => a[1] - b[1])];
    const first = strong.length ? all.length : 0;  // the line that holds the claimed value, marked more strongly and scrolled to (ux-1: historian, technician)
    marks.replaceChildren(...some.map((_, k) => make("div", { className: k >= all.length ? "line" : "" })));
    place = () => some.forEach((b, k) => [b[0] - 3, b[1] - 2, b[2] - b[0] + 6, b[3] - b[1] + 4].forEach((v, i) => {
      marks.children[k]?.style.setProperty(["left", "top", "width", "height"][i], `${v * (i % 2 ? img.clientHeight / height : img.clientWidth / width)}px`);
    }));
    place();
    const to = aimed = marks.children[first];
    if (to) { $("sheet").scrollTop = to.offsetTop - $("sheet").clientHeight / 2; $("sheet").scrollLeft = to.offsetLeft - 20; to.scrollIntoView({ block: "center", inline: "nearest" }); }  // in the middle, not at an edge (ux-2)  // the window too, if the place is below its edge
  };
  $("viewer-note").textContent = "";
  const want = address(doc, page);
  if (img.getAttribute("src") === want && img.complete && img.naturalWidth) show();  // another place on the page that is open already
  else {  // a page that is still coming in is not shown half drawn, and the place is marked only once it is all there (ux-1: tenant, Astra and Opus)
    img.classList.add("waits"); $("viewer-note").textContent = "Loading the page…";
    img.onload = show; img.onerror = () => { img.onerror = null; img.classList.remove("waits"); $("viewer-note").textContent = "This page could not be shown. Open the PDF to read it."; };
    img.src = want;
  }
}

// --- library
const sort = { by: "title", way: 1 }, fresh = new Set();  // fresh: added while the window was open; on top until the list is sorted
for (const th of document.querySelectorAll("th[data-sort]")) th.firstElementChild.onclick = () => {
  sort.way = sort.by === th.dataset.sort ? -sort.way : 1;
  fresh.clear();
  sort.by = th.dataset.sort;
  for (const x of document.querySelectorAll("th[data-sort]")) x === th ? x.setAttribute("aria-sort", sort.way > 0 ? "ascending" : "descending") : x.removeAttribute("aria-sort");
  library();
};
async function why(d, cell) {
  const list = make("ul", { className: "why" });
  for (const p of await (await fetch(`api/problems?doc=${d.id}`)).json()) list.append(make("li", { textContent: `Page ${p.page}: ${p.status === "image-only" ? "no text, only a picture" : p.status === "failed" ? "could not be read" : "a scan"}${p.note === "read closely" ? ", read a second time for its tables and numbers" : p.note ? ` (${p.note})` : ""}` }));
  cell.append(list.children.length ? list : make("p", { className: "step", textContent: "Every page was read." }));
}
function listed() {
  const words = $("filter").value.toLowerCase().split(/\s+/), which = $("which").value;
  const key = d => sort.by === "read" ? +d.read : d[sort.by] || "";
  for (const d of state.docs) if (d.status === "working") fresh.add(d.id);
  const blank = d => ["date", "kind"].includes(sort.by) && !d[sort.by];  // undated and undescribed documents go last, whichever way (ux-1: big library)
  return [...state.docs].sort((a, b) => (b.status === "working") - (a.status === "working") || fresh.has(b.id) - fresh.has(a.id) || blank(a) - blank(b) || sort.way * (typeof key(a) === "number" && typeof key(b) === "number" ? key(a) - key(b) : String(key(a)).localeCompare(String(key(b)), undefined, { numeric: true }))).filter(d => words.every(w => `${d.title} ${d.kind} ${d.folder} ${d.file}`.toLowerCase().includes(w))
    && (!which || (d.status === "working" && which !== "trouble") || (which === "read" && d.read) || (which === "unread" && !d.read) || (which === "trouble" && trouble(d))));
}
const being = w => `${[share(w) ? `${share(w)}% added` : "Being added", remaining(w)].filter(Boolean).join(", ")}.\n${sentence(stage(w))}`;  // always two lines, so that nothing below them moves
const ready = d => d.status === "working" ? state.working.file === d.file ? being(state.working) : "Being added" : `${d.described ? "Ready" : "Searchable"}${d.page_status.ocr ? `, ${d.page_status.ocr} scanned` : ""}`;
let covers = false;
function cover(d) {
  const item = make("li", { className: [picked.has(d.id) && "on", !d.read && "out"].filter(Boolean).join(" ") });
  const box = make("input", { type: "checkbox", checked: picked.has(d.id), ariaLabel: `Select ${d.title}`, onchange: e => { e.target.checked ? picked.add(d.id) : picked.delete(d.id); item.className = e.target.checked ? "on" : ""; counted(); } });
  const read = use_switch(d);
  box.dataset.key = `pick-${d.id}`; read.dataset.key = `read-${d.id}`;
  const open = make("button", { className: "cover", title: d.about, disabled: d.status !== "done", onclick: () => from_library(d.id) },
    d.status === "done" ? make("img", { src: `api/cover?doc=${d.id}`, loading: "lazy", alt: "" }) : make("span", { className: "none", textContent: d.status === "failed" ? "Not readable" : "Being added" }), make("strong", { textContent: d.title }));
  open.dataset.key = `open-${d.id}`;
  const bad = trouble(d);
  item.append(open, make("small", { className: bad ? "bad" : "", textContent: bad || [d.kind, d.pages && `${d.pages} pages`, d.status === "working" && "being added"].filter(Boolean).join(", ") }),
    ...(d.status === "working" ? [] : [make("span", { className: "marks" }, make("label", {}, box, " Select"), read)]));
  return item;
}
const look = on => { covers = on; $("as-covers").ariaPressed = String(on); $("as-list").ariaPressed = String(!on); $("covers").hidden = !on; $("list").hidden = on; library(); };
const trouble = d => d.status === "failed" ? `Could not be read: ${d.note}` : d.page_status.failed ? `${d.page_status.failed} of ${d.pages} pages could not be read` : "";
function library() {
  const docs = listed(), held = document.activeElement?.dataset?.key;
  const words = $("filter").value.toLowerCase().split(/\s+/), queued = $("which").value === "trouble" ? [] : state.waiting.filter(f => words.every(w => f.file.toLowerCase().includes(w)));
  const waits = f => f.path === state.working.path ? being(state.working) : state.disk ? "Paused until there is disk space." : "Waiting";
  const drop = f => make("button", { className: "link", textContent: dropped.has(f.path) ? "Stopping…" : "Cancel adding", disabled: dropped.has(f.path), ariaLabel: `Cancel adding ${f.file}`, onclick: () => { dropped.add(f.path); library(); post("api/cancel", { path: f.path }).then(refresh); } });
  for (const p of dropped) if (p !== state.working.path && !state.waiting.some(f => f.path === p)) dropped.delete(p);
  const first = docs.filter(d => d.status === "working").length, at = (all, more) => [...all.slice(0, first), ...more, ...all.slice(first)];  // what is being added stands on top until it is done
  $("covers").replaceChildren(...(covers ? at(docs.map(cover), queued.map(f => make("li", { className: "queued" }, make("span", { className: "none", textContent: waits(f) }), make("strong", { textContent: f.again || f.file }), drop(f)))) : []));
  for (const k of ["kind", "date"]) $("list").classList.toggle(`no-${k}`, !docs.some(d => d[k]));  // an empty column only takes room
  $("docs").replaceChildren(...at((covers ? [] : docs).map(d => {
    const box = make("input", { type: "checkbox", checked: picked.has(d.id), ariaLabel: `Select ${d.title}`, onchange: e => { e.target.checked ? picked.add(d.id) : picked.delete(d.id); counted(); } });
    const busy = d.status === "working", use = use_switch(d);
    box.dataset.key = `pick-${d.id}`; use.dataset.key = `read-${d.id}`;
    const bad = trouble(d), name = make("button", { className: "name", textContent: d.status === "working" ? d.again || d.file : d.title, disabled: d.status !== "done", onclick: () => from_library(d.id) });
    name.dataset.key = `open-${d.id}`;
    return make("tr", { className: d.read ? "" : "out" }, make("td", {}, busy ? not_yet() : box), make("td", { title: d.about }, name, ...old_note(d.id), make("small", { textContent: `${d.folder.split(/[\\/]/).filter(Boolean).at(-1) || ""} / ${d.file}`, title: `${d.folder}/${d.file}` })), make("td", { textContent: d.kind || (d.status === "done" && !d.described ? "Not described yet" : ""), className: d.kind ? "" : "none" }), make("td", { textContent: day(d.date) || (d.status === "done" ? "No date" : ""), className: d.date ? "" : "none" }),
      make("td", { className: "num", textContent: d.pages || (state.working.file === d.file && state.working.pages) || "" }), busy ? dash(d.read) : d.status === "failed" ? make("td") : make("td", {}, use),
      busy ? make("td", {}, `${d.again ? "Reading again: " : ""}${ready(d)} `, ...(state.working.file === d.file ? [drop(state.working)] : [])) : state_(d, bad, bad || ready(d)));
  }), (covers ? [] : queued).map(f => make("tr", { className: "queued" }, make("td", {}, not_yet()), make("td", { textContent: f.again ? `${f.again} (to be read again)` : f.file }, make("small", { textContent: `${f.path.split(/[\\/]/).at(-2) || ""} / ${f.file}` })), make("td"), make("td"), make("td"), dash(f.read), make("td", { className: state.disk ? "paused" : "" }, `${waits(f)} `, drop(f))))));
  if (held) document.querySelector(`[data-key="${held}"]`)?.focus({ preventScroll: true });  // the list was drawn anew
  const any = state.docs.length + state.waiting.length;
  $("empty").hidden = docs.length + queued.length > 0;
  $("empty").textContent = !any ? "No documents yet. Add a folder of PDFs to start. Everything stays on this computer." : $("which").value === "trouble" && !words[0] ? "No document has problems." : "No document fits this filter.";
  $("folders").replaceChildren(...state.folders.map(f => make("li", {}, `Watching ${f} `, make("button", { className: "link", textContent: "Stop watching", onclick: () => post("api/unwatch", { folder: f }).then(refresh) }))));
  counted();
}
function state_(d, bad, text) {
  const cell = make("td", { className: bad ? "bad" : "", textContent: text });
  if (d.status === "done" && (bad || d.page_status.ocr || d.page_status["image-only"])) {
    const more = make("button", { className: "link", textContent: "Pages", ariaLabel: `Pages of ${d.title} that were not read normally`, onclick: () => { more.remove(); open_.add(d.id); why(d, cell); } });
    if (open_.has(d.id)) why(d, cell); else cell.append(" ", more);
  }
  return cell;
}
const use_switch = d => {  // a switch, not a second checkbox: one meaning per box in a row (ux-1: student, researcher, first run)
  const b = make("button", { className: `use${d.read ? " on" : ""}`, role: "switch", ariaChecked: String(!!d.read), ariaLabel: `Use ${d.title} in answers`,
    title: d.read ? "Used in answers. Click to leave it out, for a book that you haven't read yet." : "Left out of answers. Click to use it.",
    textContent: d.read ? "In answers" : "Left out", onclick: () => post("api/read", { ids: [d.id], read: !d.read }).then(refresh) });
  b.dataset.key = `read-${d.id}`;
  return b;
};
const not_yet = () => make("input", { type: "checkbox", disabled: true, ariaLabel: "Can be selected when it has been added", title: "Can be selected when it has been added" });
const dash = read => make("td", {}, make("small", { textContent: read === false ? "No, left out" : "Yes, once added" }));
const open_ = new Set(), dropped = new Set();  // documents whose pages are listed; files that the user doesn't want after all
function counted() {
  for (const id of [...picked]) if (!state.docs.some(d => d.id === id)) picked.delete(id);
  $("picked").textContent = picked.size ? `${picked.size} selected` : [coming().length && able() && `${able()} can be searched, ${coming().length} ${state.disk ? "paused" : "being added"}.`, state.docs.length && "Tick documents to select them, then use them in answers, leave them out or remove them together."].filter(Boolean).join(" ");
  for (const b of ["mark-read", "mark-unread", "again", "remove"]) $(b).hidden = !picked.size;
  const docs = listed();
  $("all").checked = docs.length > 0 && docs.every(d => picked.has(d.id));
}
// --- what is wrong and what to do about it: every problem in a row of its own, always in the same place
let drawn_notice = "", pressed = 0;
const seen_at = { n: 0 };
let mac = navigator.platform.startsWith("Mac");  // the machine that runs the app, once its state is known (ux-2: trouble told Windows users about Applications)
const either = names => names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} or ${names.at(-1)}`;
const clock = t => new Date(t * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
const gb = n => n < 0.95e9 ? `${Math.max(1, Math.round(n / 1e8)) * 100} MB` : `${(n / 1e9).toFixed(n < 9.5e9 && n % 1e9 > 5e7 ? 1 : 0)} GB`;
const gone = new Set(), unfolded = new Set(), opened = Date.now() / 1000;  // good news that was closed, messages whose details are shown
// Every message has a line that says what is the matter and a line that says what to do, always in the same order, so that nothing moves while one of them changes.
function problems() {
  const rows = [], p = state.problem, t = state.trouble || {}, trying = state.loading || Date.now() - pressed < 1200;
  if (state.disk) {
    const n = state.waiting.length, what = n === 1 ? state.waiting[0].file : `${n} documents`, drive = state.drive ? `drive ${state.drive.replace(":", "")}` : "the disk with your library", need = gb(Math.max(1e8, state.disk.need - state.disk.free));
    const one = n === 1 && $("library").hidden && state.waiting[0];  // a single file can be given up from here; in the library its row has the button
    rows.push({ topic: "disk", about: "Disk", storage: true, cancel: one && { path: one.path, file: one.file, stopping: dropped.has(one.path) }, list: n > 1 && $("library").hidden, title: n ? `Adding ${what} is paused: ${drive} is nearly full` : `${drive[0].toUpperCase()}${drive.slice(1)} is nearly full`, act: `Free about ${need} on ${drive}.${n ? " Adding then goes on by itself." : ""}`,
      more: `Delete files that you don't need, or move them to another drive. ${gb(state.disk.need)} must be free, and ${gb(state.disk.free)} is free now. Deleted files only make room when they are gone from the ${mac ? "trash" : "Recycle Bin"}, too: look through it before you empty it. Searching goes on working.` });
  }
  if (p === "server") rows.push({ topic: "answers", title: "This installation is not complete", act: "Install PDF Library again. Your documents are kept.", more: "The part that runs the language model (llama-server) is missing." });
  else if (p === "gpu") rows.push({ topic: "answers", about: "Graphics card", title: t.title, act: t.do, more: t.why });
  else if (p === "search") rows.push({ topic: "answers", title: "Searching doesn't work at the moment", act: t.do, more: t.why });
  else if (trying && (p === "answers" || state.tries.length)) rows.push({ topic: "answers", busy: true, title: "Getting ready to write answers…", act: "This can take a minute or two. You can go on searching." });
  else if (p === "answers") {
    const card = t.free != null && t.retry, at = state.tries.length > 1 && Date.now() / 1000 - state.tries.at(-1) < 20 && clock(state.tries.at(-1)), kind = card ? "graphics memory" : "memory";
    const users = t.users || [], enough = users.length && t.need && users[0][1] >= t.need - (t.free || 0);  // closing the first one is enough
    const first = users.length ? enough ? users[0][0] : either(users.map(u => u[0])) : "", how = first ? `Close ${first}` : `Close a game or another program that uses ${card ? "the graphics card" : "much memory"}`;
    rows.push({ topic: "answers", about: "Memory", retry: t.retry, title: !t.need ? "The app can't write answers right now" : users.length && enough ? `${users[0][0]} is using the ${kind} that written answers need` : `Not enough ${kind} to write answers`,
      checked: at && (t.need ? `Checked at ${at}: still not enough.` : `Tried again at ${at}: it didn't work.`), act: t.need ? `${how}, and you can get written answers again.${able() && !at ? " Searching works without it." : ""}` : t.do,
      more: t.need ? `Writing needs about ${Math.round(t.need / 1e9)} GB of ${kind}${t.free != null ? `, and ${gb(t.free)} is free now` : ""}.${users.length ? ` ${users.map(([name, size]) => `${name} uses ${gb(size)}`).join(", ")}.` : ""} If no other program is open, save your work and restart the computer.` : t.why });
  }
  const same = state.log.filter(l => l.good === "same" && l.at > opened - 15 && !gone.has(l.at));
  if (same.length) rows.push({ topic: "same", good: same.at(-1).at, info: true, title: same.length === 1 ? same[0].text.replace(": already", " is already") : `${same.length} files are already in the library`, act: "The content is the same, so nothing was added again." });
  for (const l of state.log) if (l.good === "answers" && l.at > opened - 15 && !gone.has(l.at) && !rows.some(r => r.topic === l.good)) rows.push({ topic: l.good, good: l.at, title: l.text.replace(/\.$/, ""), act: !(last && !none && !$("turns").children.length) ? "You can ask a question now." : `You can get an answer to “${short(last, 60)}” now.` });
  for (const k of unfolded) if (!rows.some(r => r.topic === k && r.more)) unfolded.delete(k);
  for (const r of rows) seen_at[r.topic] ??= ++seen_at.n;  // a new message goes below the others, so that no button moves away under the pointer
  for (const k in seen_at) if (k !== "n" && !rows.some(r => r.topic === k)) delete seen_at[k];
  const last_of = topic => Math.max(...rows.filter(r => r.topic === topic).map(r => r.good || Infinity));
  return rows.filter(r => !r.good || r.good === last_of(r.topic)).sort((a, b) => !$("library").hidden && (b.topic === "disk") - (a.topic === "disk") || seen_at[a.topic] - seen_at[b.topic]).map(r => ({ ...r, all: unfolded.has(r.topic) }));
}
function tell(rows, bad) {
  const offer = last && state.ready.answers && !$("turns").children.length && !none ? last : "";
  const now = JSON.stringify([rows, bad, offer]);
  if (now === drawn_notice) return;
  drawn_notice = now;
  const held = $("notice").contains(document.activeElement) && (document.activeElement.id || "notice");
  $("notice").hidden = !rows.length; $("notice").className = bad ? "bad" : rows.length > 1 ? "several" : "";
  $("notice").replaceChildren(...rows.map(r => {
    const again = () => { pressed = Date.now(); post("api/retry", {}).then(refresh); tell(problems()); setTimeout(refresh, 1300); };
    const more = () => { r.all ? unfolded.delete(r.topic) : unfolded.add(r.topic); bad ? tell(closing(), true) : tell(problems()); };
    return make("div", { className: `row ${r.info ? "info" : r.good ? "good" : r.busy ? "busy" : ""}` }, make("span", { className: "sign", ariaHidden: "true", textContent: r.info ? "i" : r.good ? "✓" : r.busy ? "" : "!" }),
      make("div", {}, make("strong", { textContent: r.title }), make("p", {}, ...(r.checked ? [make("b", { className: "checked", textContent: r.checked }), " "] : []), r.act), ...(r.all && r.more ? [make("p", { className: "more", textContent: r.more })] : [])),
      make("span", { className: "acts" }, ...(r.more ? [make("button", { id: `more-${r.topic}`, className: "link", textContent: r.all ? "Less" : r.about ? `${r.about} details` : "Details", ariaLabel: `${r.all ? "Less" : "Details"}: ${r.title}`, ariaExpanded: String(r.all), onclick: more })] : []),
        ...(r.good && r.topic === "answers" && offer ? [make("button", { id: "offer", textContent: "Get answer", ariaLabel: `Get an answer to “${offer}”`, onclick: () => { tab("ask"); $("q").value = offer; ask(offer); } })] : []),
        ...(r.storage && state.storage ? [make("button", { id: "storage", textContent: "Open storage settings", onclick: () => post("api/storage", {}).catch(() => {}) })] : []),
        ...(r.cancel ? [make("button", { id: "cancel-paused", className: "link", textContent: r.cancel.stopping ? "Stopping…" : "Cancel adding", disabled: r.cancel.stopping, ariaLabel: `Cancel adding ${r.cancel.file}`,
          onclick: () => { dropped.add(r.cancel.path); tell(problems()); post("api/cancel", { path: r.cancel.path }).then(refresh); } })] : []),
        ...(r.list ? [make("button", { id: "show-paused", className: "link", textContent: "Show in library", onclick: () => tab("library") })] : []),
        ...(r.retry ? [make("button", { id: "retry", textContent: r.about === "Memory" ? "Check memory again" : "Try again now", onclick: again })] : []),
        ...(r.good ? [make("button", { id: `close-${r.topic}`, className: "x", textContent: "×", ariaLabel: `Close the message: ${r.title}`, onclick: () => { for (const l of state.log) if (l.good === r.topic) gone.add(l.at); tell(problems()); } })] : [])));
  }));
  if (held) ($(held) || $("notice")).focus();
}

const STAGES = { reading: [0, 50], indexing: [50, 35], pictures: [85, 15] };  // one figure for the whole document, which only goes up
const share = w => { const [from, part] = STAGES[w.what] || [0, w.later ? 100 : 0]; return w.total ? Math.round(from + part * w.done / w.total) : from; };
const stage = w => w.what === "reading" && w.done === w.total ? "second step: preparing it for search" : ({ opening: `opening ${w.file}`, reading: `first step: reading page ${w.done} of ${w.total}`, indexing: "second step: preparing it for search", pictures: `last step: looking at picture ${w.done} of ${w.total}` })[w.what] || "";
const sentence = s => s && `${s[0].toUpperCase()}${s.slice(1)}.`;
let pace = {};  // when the document that is being added was first seen, and how far it was
function remaining(w) {  // what is left, judged by how fast it went so far
  if (!w.file || w.later || !w.total) return "";
  const now = share(w), at = Date.now() / 1000;
  if (pace.path !== w.path || now < pace.from) pace = { path: w.path, from: now, at, text: "" };
  if (now - pace.from >= 10 && at - pace.at > 6 && now !== pace.now) { const left = (at - pace.at) * (100 - now) / (now - pace.from); pace.now = now; pace.text = left < 50 ? "less than a minute left" : left < 100 ? "about a minute left" : left < 5400 ? `about ${Math.round(left / 60)} minutes left` : `about ${Math.round(left / 3600)} hours left`; }
  return pace.text;
}
const doing = w => `${w.later ? "Looking more closely at" : "Adding"} ${w.file}${share(w) ? `, ${share(w)}%` : "…"}`;
function stopped(on) {  // nothing in the window works any more, and it must not look as if it did
  document.body.classList.toggle("stopped", on);
  for (const e of document.querySelectorAll("header, main")) e.inert = on;
}
const closing = () => {
  const left = coming(), what = left.length === 1 ? left[0] : `${left.length} documents`;
  return [{ topic: "stopped", all: unfolded.has("stopped"), title: "The app has stopped", act: `Close this window and open PDF Library again ${mac ? "from Applications" : "from the Start menu"}. Your library is safe${left.length ? `, and adding ${what} continues then` : ""}.`,
    more: `You can still read this window, but no page can be opened from it. The program behind this window has been closed or has ended because of a fault. If it stops again, restart the computer. What it did last is written in the files ending in .log in ${state.home || "the library folder"}.` }];
};
async function refresh() {
  try { state = await (await fetch("api/state")).json(); } catch {
    if (document.body.classList.contains("stopped")) return;
    $("busy").textContent = ""; unfolded.clear(); stopped(true);
    tell(closing(), true);
    $("notice").focus(); scrollTo(0, 0);
    return;
  }
  if (document.body.classList.contains("stopped")) stopped(false);
  if (state.platform) mac = state.platform === "darwin";
  if (!$("settings").hidden) settings_state();  // the settings tab follows the model's state while it is open (ux-2: settings stayed on "starting")
  $("count").textContent = able(); $("count").hidden = !able();  // those that can be searched
  $("read-filter").hidden = state.docs.every(d => d.read);  // it would change nothing
  late();
  const w = state.working, last = state.log.at(-1), more = state.queue ? `, ${state.queue} more waiting` : "";
  const waits = state.waiting.length;
  const told = !$("ask").hidden && !!$("late")?.querySelector("progress");  // the same bar stands below already
  $("busy-bar").hidden = !w.file || !!state.disk || told; if (w.file) share(w) ? $("busy-bar").value = share(w) : $("busy-bar").removeAttribute("value");
  const paused = !!state.disk && waits > 0; $("busy").className = paused ? "paused" : "";
  $("busy").textContent = paused ? `‖ ${waits === 1 ? `${state.waiting[0].file} is` : `${waits} documents are`} paused` : told ? "" : w.file ? doing(w) + more
    : !state.ready.search && !state.problem ? "Starting…" : !state.ready.answers && !state.problem && !state.search_only && !state.tries.length ? "Loading the language model…" : last && !last.good && Date.now() / 1000 - last.at < 20 ? last.text : "";
  const only_search = !state.ready.answers;
  $("go").textContent = only_search ? "Search" : "Get answer"; $("q").placeholder = only_search ? "Type a few words to search your PDFs" : "Ask your PDFs, or type a few words to search";
  $("soon").hidden = able() > 0 || !coming().length || !!$("late");
  $("soon").textContent = `${coming().length === 1 ? `${coming()[0]} is` : `${coming().length} documents are`} being added. You can type your ${only_search ? "search" : "question"} now. It runs as soon as the first document can be searched.`;
  $("show").hidden = !able();
  setup(); tell(problems());
  $("hint").hidden = !able() || $("turns").children.length > 0 || $("results").children.length > 0 || !$("viewer").hidden;
  $("hint").textContent = only_search ? `${able() === 1 ? "1 document" : `${able()} documents`} can be searched. A few words are enough.`
    : `Ask in your own words. The answer comes only from your ${able() === 1 ? "document" : `${able()} documents`}, and every statement in it leads to its page.`;
  $("welcome").hidden = state.problem === "models" || state.problem === "gpu" || state.docs.length > 0 || state.queue > 0 || !!w.file;
  const now = JSON.stringify([state.docs, state.folders, state.waiting, !!state.disk, w.later ? 0 : [w.file, share(w), stage(w)]]);
  if (!$("library").hidden && now !== drawn) library();  // only when something changed, so that the focus stays where it is
  drawn = now;
}
let drawn = "";
const size = n => `${(n / 1e9).toFixed(1)} GB`;
function setup() {
  const d = state.download, going = d && ["starting", "downloading", "checking", "waiting"].includes(d.what);
  $("setup").hidden = state.problem !== "models";
  $("form").hidden = !$("setup").hidden || state.problem === "gpu";  // a card or driver that can't run the models: the message is the one thing to read; nothing can be asked before the models are there: Download is the one thing to do (ux-2: first run)
  if ($("setup").hidden) { setup.focused = false; return; }
  if (!setup.focused && !$("setup-go").hidden) { setup.focused = true; $("setup-go").focus(); }
  $("setup-size").textContent = size(state.size);
  $("setup-bar").hidden = !d;
  $("setup-go").hidden = going; $("setup-stop").hidden = !going;
  $("setup-go").textContent = d ? "Go on with the download" : "Download";
  if (!d) return;
  $("setup-bar").value = d.have / d.total;
  const left = d.seconds_left > 90 ? `, about ${Math.round(d.seconds_left / 60)} minutes left` : d.seconds_left ? ", about a minute left" : "";
  $("setup-state").textContent = d.what === "failed" ? `The download stopped: ${d.error}. What has arrived is kept, so you can go on later.` : d.what === "stopped" ? `Paused at ${size(d.have)} of ${size(d.total)}.`
    : d.what === "checking" ? `Checking ${d.file}…` : d.what === "waiting" ? `The connection was lost at ${size(d.have)} of ${size(d.total)}. Trying again…` : `${size(d.have)} of ${size(d.total)}${left}`;
}
const choose = r => { $("set-state").textContent = "Changing…"; post("api/set", { name: r.name, value: r.value }).then(refresh).then(settings); };
function settings() {
  const models = Object.entries(state.chat_models || {});  // every model that has been tested; the one chosen runs
  $("set-model").replaceChildren(make("legend", { textContent: "Language model" }), ...models.map(([id, m]) => make("label", {},
    make("input", { type: "radio", name: "chat model", value: id, onchange: e => choose(e.target) }), ` ${m.name}`, make("small", { className: "measured", textContent: m.measured + (id === state.chat_model && state.lighter
      ? (state.smaller_file
        ? " It runs a smaller version of this model now, which answers a little less well: there was less memory free when it started. Close other large programs and restart the app for the full version."
        : " It runs lighter now, with pictures read at a smaller size: the graphics card had less room free when it started. Close other large programs and restart the app for the full size.") : "") }))));
  for (const r of document.querySelectorAll("#settings input")) r.checked = r.value === (r.name === "ctx" ? state.ctx : r.name === "chat model" ? state.chat_model : state.search_only ? "0" : "1");
  $("set-home").textContent = state.home; $("set-models").textContent = state.models;
  settings_state();
}
function settings_state() {
  $("set-state").textContent = state.problem === "models" ? "The models have not been downloaded yet." : state.problem ? `${state.trouble.why || ""} ${state.trouble.do || ""}`.trim() || "The installation is not complete." : state.search_only ? "The language model is off." : state.ready.answers ? "The language model is running." : "The language model is starting…";
}
for (const r of document.querySelectorAll("#settings input")) r.onchange = () => choose(r);
$("setup-go").onclick = () => post("api/download", {}).then(refresh); $("setup-stop").onclick = () => post("api/download", { stop: true }).then(refresh);
const tab = name => {
  if (name !== "library" && $("viewer").parentElement === $("library")) {  // a page opened over the library goes back to its place beside the answers
    origin = ""; $("viewer").hidden = true; $("cols").append($("viewer")); $("close").textContent = "×"; $("close").ariaLabel = "Close page";
  }
  for (const l of state.log) if (l.good === "same" || l.good === "disk" && Date.now() / 1000 - l.at > 10) gone.add(l.at);  // read by then
  for (const n of ["ask", "library", "settings"]) { $(n).hidden = n !== name; n === name ? $(`tab-${n}`).setAttribute("aria-current", "page") : $(`tab-${n}`).removeAttribute("aria-current"); }
  if (name === "library") library(); else if (name === "settings") settings(); else $("q").focus();
  tell(problems());
};
async function upload(files) {
  const bad = [];
  let n = 0;
  for (const f of files) {
    if (!/\.pdf$/i.test(f.name)) { bad.push(`${f.name} is not a PDF.`); continue; }
    $("picked").textContent = `Adding ${f.name}…`;
    try {
      const r = await fetch(`api/upload?name=${encodeURIComponent(f.name)}`, { method: "POST", body: f });
      if (r.ok) n++; else bad.push((await r.json()).error);
    } catch { bad.push(`${f.name} could not be added.`); }
  }
  tab("library");
  $("picked").textContent = [n && `${n} file${n > 1 ? "s" : ""} added to the queue.`, ...bad].filter(Boolean).join(" ");
  refresh();
}
async function pick(folder) {
  if (state.desktop) {
    const r = await post("api/pick", { folder });
    if (r.chosen) { tab("library"); $("picked").textContent = r.queued ? `${r.queued} PDF file${r.queued > 1 ? "s" : ""} added to the queue.` : "There are no PDF files in that folder."; }
    refresh();
  }
  else if (folder) { $("path-form").hidden = false; $("path").focus(); } else $("files").click();
}

$("form").onsubmit = e => { e.preventDefault(); const q = $("q").value.trim(); if (q) { ask(q); } };  // the words stay, so that they can be corrected
$("stop").onclick = () => running?.abort(); $("save").onclick = save;
$("as-list").onclick = () => look(false); $("as-covers").onclick = () => look(true);
$("fresh").onclick = () => { running?.abort(); talk = []; saved.length = 0; $("save").hidden = true; $("turns").replaceChildren(); $("results").replaceChildren(); $("earlier").replaceChildren(); $("past").hidden = true; if (!$("viewer").hidden) shut(); $("fresh").hidden = true; $("q").focus(); };
$("tab-ask").onclick = () => tab("ask"); $("tab-library").onclick = () => tab("library"); $("tab-settings").onclick = () => tab("settings");
$("welcome-files").onclick = () => pick(false); $("welcome-folder").onclick = () => { tab("library"); pick(true); };
addEventListener("keydown", e => {
  if (e.key === "/" && e.target === $("q") && !$("q").value) return void e.preventDefault();  // it only leads to this field
  const typing = e.target.matches("input:not([type=checkbox], [type=radio]), select");
  if (e.key === "Escape") { if (running) running.abort(); else if (!$("viewer").hidden && !$("ask").hidden) shut(); }
  else if (typing || e.ctrlKey || e.metaKey || e.altKey) return;
  else if (e.key === "/") { e.preventDefault(); tab("ask"); $("q").select(); }
  else if (!$("viewer").hidden && !$("ask").hidden && e.target.type !== "radio" && (e.key === "ArrowLeft" || e.key === "ArrowRight")) turn(e.key === "ArrowLeft" ? -1 : 1);
});
history.replaceState(null, "", "/");  // the launch token needn't stay in the address bar
const turn = by => { view(shown.doc, shown.page + by); $("sheet").scrollTop = 0; };  // a new page starts at its top (ux-1: keyboard)
$("prev").onclick = () => turn(-1); $("next").onclick = () => turn(1); $("close").onclick = shut;
$("pick-files").onclick = () => pick(false); $("pick-folder").onclick = () => pick(true);
$("files").onchange = e => upload(e.target.files);
$("path-form").onsubmit = e => { e.preventDefault(); post("api/add", { paths: [$("path").value.trim()], watch: $("watch").checked }).then(r => { $("picked").textContent = r.not_found.length ? "That path doesn't exist." : `${r.queued} files queued`; if (!r.not_found.length) { $("path-form").hidden = true; $("path").value = ""; } refresh(); }); };
$("filter").oninput = $("which").onchange = library;
$("all").onchange = e => { for (const d of listed()) e.target.checked ? picked.add(d.id) : picked.delete(d.id); library(); };
$("mark-read").onclick = () => post("api/read", { ids: [...picked], read: true }).then(refresh); $("mark-unread").onclick = () => post("api/read", { ids: [...picked], read: false }).then(refresh);
$("again").onclick = () => post("api/again", { ids: [...picked] }).then(refresh);
$("smaller").onclick = () => zoomed(1 / 1.4); $("bigger").onclick = () => zoomed(1.4); addEventListener("resize", () => place());
$("open").onclick = () => post("api/open", { doc: shown.doc }).catch(e => { $("viewer-note").textContent = e.message; });
$("copy-page").onclick = async () => {
  const { text } = await (await fetch(`api/text?doc=${shown.doc}&page=${shown.page}`)).json();
  await copy(text);
  $("viewer-note").textContent = "Copied";
};
$("kind").onchange = () => { const q = last || $("q").value.trim(); if (q) { last = q; results_again(); } };  // also before anything was searched (ux-2: researcher)
$("remove").onclick = () => { if (confirm(`Remove ${picked.size === 1 ? "1 document" : `${picked.size} documents`} from the library? Your PDF files stay where they are. Only the app's own copies of files that you dropped on the window are deleted.`)) post("api/remove", { ids: [...picked] }).then(refresh); };
addEventListener("dragenter", e => { e.preventDefault(); $("drop").hidden = false; }); addEventListener("dragover", e => e.preventDefault());
$("drop").ondragleave = () => { $("drop").hidden = true; };
addEventListener("drop", e => { e.preventDefault(); $("drop").hidden = true; upload(e.dataTransfer.files); });
refresh(); setInterval(refresh, 2000);
