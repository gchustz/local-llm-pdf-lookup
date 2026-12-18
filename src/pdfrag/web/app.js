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
const asking = { q: "" }, asked = () => { $("go").hidden = !!running && $("q").value === asking.q; };  // (ux-5: first run, big library)
const source = c => `${c.title}${c.dated ? ` (${day(c.dated)})` : ""}, p. ${c.page}`;
function inline(text, cites, into) {
  for (const part of text.split(/(\*\*[^*]+\*\*|\[\d+\](?:\s*\[\d+\])*)/)) {
    if (/^\*\*/.test(part)) inline(part.slice(2, -2), cites, into.appendChild(make("strong")));
    else if (/^\[\d+\]/.test(part)) for (const [, n] of part.matchAll(/\[(\d+)\]/g)) {
      const c = cites[n], mark = cites.marks?.[cites.next++];
      if (c) into.append(make("button", { className: "cite", textContent: `[${n}]`, title: source(c), ariaLabel: `source ${n}`, onclick: e => { view(c.doc, c.page, { ...mark, best: c.box, cited: true }); to_viewer(); e.target.setAttribute("aria-current", "true"); } }));
      else into.append(make("span", { className: "cite", textContent: `[${n}]` }));
    } else into.append(part);
  }
  return into;
}
const other_named = (line, doc) => {  // a line that opens with another document's name than the one it cites gets no label of the cited one (ux-5: tenant, all three)
  const plain = t => t.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim(), head = plain(line), opens = state.docs.filter(d => d.title.length > 5 && head.startsWith(plain(d.title).slice(0, 60)));
  return opens.length > 0 && !opens.some(d => d.id === doc);
};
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
        const old = also && [...lines[i].matchAll(/\[(\d+)/g)].filter(m => cites[m[1]] && !other_named(lines[i], cites[m[1]].doc)).map(m => aged(cites[m[1]].doc)).find(Boolean);
        if (old) li.prepend(make("span", { className: "aged-tag", textContent: `${old[0].startsWith("Older edition") ? "From an older edition (replaced by" : "From an older version (changed by"} ${short(old[1].title, 48)}): ` }));  // it says where the line comes from, not that it holds a value (ux-4: technician)  // ux-1: technician's 115 N·m stood unlabelled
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
async function ask(q, again = false) {  // again: the same question once more, so the answer may be worded differently
  $("hint").hidden = true;
  if (running) { running.superseded = true; running.abort(); }
  for (const d of state.docs) if (d.status === "failed") told_bad.add(d.id);
  tell(problems());
  seeking(q);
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
    $("turns").replaceChildren(...(state.problem ? [] : [make("li", {}, make("p", { className: "step", role: "status" }, ...(state.search_only
      ? ["Written answers are turned off in Settings, so here are the matching pages. ", make("button", { className: "link", textContent: "Turn written answers on", onclick: () => { choose({ name: "answers", value: "1" }); } })]
      : ["The language model is still starting, so here are the matching pages. Ask again in a moment for a written answer."])))]));
    return search_(q).then(r => results(r, q)).catch(e => { $("results").textContent = e.message; });
  }
  const stop = running = new AbortController(), all = !$("only-read").checked;
  const body = make("div", { className: "answer" }), step = make("p", { className: "step working", textContent: "Searching…" });  // moves while it waits (ux-4: a still line for 12 s looked stuck)
  const item = make("li", {}, make("h2", { textContent: q }), body, step);
  item.dataset.pending = JSON.stringify(coming());
  const out_n = state.docs.filter(d => d.status === "done" && !d.read).length;
  if (!all && out_n) item.dataset.out = `${out_n === 1 ? "1 document" : `${out_n} documents`} marked “Left out” not used`;  // what could not be searched yet: the answer says so (ux-3: bookkeeper took a flat denial as final)
  for (const l of state.log) if (l.good === "answers") gone.add(l.at);  // used by now
  $("earlier").prepend(...$("turns").children); $("past").hidden = !$("earlier").children.length;
  $("past-title").textContent = `Earlier in this conversation (${$("earlier").children.length})`;  // the answer to this question leads, the ones before it follow below
  $("turns").replaceChildren(item); scrollTo(0, 0); $("said").textContent = "Looking for the answer…";
  $("stop").hidden = false; $("fresh").hidden = false; asking.q = $("q").value; asked();
  let text = "", finished = false;
  if (state.speed) step.dataset.usual = `An answer usually takes about ${lasts(state.speed)} on this computer.`;
  const began = Date.now(), ticking = setInterval(() => { if (step.dataset.say && step.textContent) step.textContent = `${step.dataset.say}… ${Math.round((Date.now() - began) / 1000)} s`; }, 1000);
  const leans = talk.length && (q.trim().split(/\s+/).length <= 3 || /^\W*(?:and|but|what about|how about|it|its|that|this|they|them|those|which one)\b/i.test(q));  // only a follow-up that leans on the question before searches with it (ux-1: game master, trader)
  try {
    post("api/search", { q: leans ? `${talk.at(-1)[0]} ${q}` : q, all, pictures: !!$("kind").value }).then(r => { results(r, q); if (/^Searching/.test(step.textContent)) step.textContent = shown_pages ? "Reading the matching pages…" : "Reading the closest passages…"; }).catch(e => { $("results").textContent = e.message; });
    const r = await fetch("api/ask", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ q, all, history: talk.slice(-3), ...(again ? { again } : {}) }), signal: stop.signal });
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
          step.textContent = !pages ? "Writing the answer…" : !shown_pages ? "Reading the closest passages…" : pages > shown_pages ? "Reading the matching pages, and some that came close…" : "Reading the matching pages…";  // no count: the list may not be there yet (ux-4: researcher, tenant)
        }
        if (e.text) { text += e.text; step.textContent = ""; render(text, {}, body); }
        if (e.error) throw new Error(e.error);
        if (e.done) { finished = true; finish(q, e.done, body, item); $("said").textContent = "The answer is ready, below the question."; }
      }
    }
    step.textContent = finished ? "" : "The answer stopped early.";
  } catch (e) {
    step.textContent = e.name !== "AbortError" ? `No answer: ${e.message}` : stop.superseded ? "Not answered: you asked something else before it was done." : "Stopped.";
    const before = $("earlier").firstElementChild;
    if (e.name === "AbortError" && !stop.superseded && !text && before && before !== item && before.querySelector("h2")?.textContent === q && item.isConnected) {  // (ux-4: a question cut off by the next one was taken for a repeat and left out of the saved file)  // "ask again", then stop: the first answer comes back (ux-3: researcher lost it under "Stopped.")
      before.querySelector(".restored")?.remove();
      before.querySelector("h2").after(make("p", { className: "step restored", role: "status", textContent: "Stopped. This is the answer from before." }));  // (ux-4: researcher saw no sign of the stop)
      item.replaceWith(before); $("past").hidden = !$("earlier").children.length;
      $("past-title").textContent = `Earlier in this conversation (${$("earlier").children.length})`;
    } else if (!finished) { saved.push(`## ${q}\n\n${text ? `${text}\n\n` : ""}(${step.textContent})\n`); $("save").hidden = false; }
  }
  clearInterval(ticking); delete step.dataset.usual; step.classList.remove("working");
  if (running === stop) { running = null; $("stop").hidden = true; asked(); }
}
const told = (marks, n, c) => {  // in the list of sources a page stands for all that the answer took from it
  const all = (marks || []).filter(m => m.n === +n);
  return { parts: [...new Set(all.flatMap(m => m.parts))], keys: [...new Set(all.flatMap(m => m.keys || []))], boxes: all.flatMap(m => m.boxes), best: c.box, cited: true };
};
function ready_note(note) {  // "ask again" once what was missing can be searched
  const left = JSON.parse(note.dataset.pending).filter(f => coming().includes(f));
  if (note.dataset.ready === String(!left.length)) return;
  note.dataset.ready = String(!left.length);
  const bad = JSON.parse(note.dataset.pending).filter(f => state.docs.some(d => d.file === f && d.status === "failed")), good_ = JSON.parse(note.dataset.pending).filter(f => !bad.includes(f));
  if (!left.length && bad.length) {  // each file with what became of it (ux-5: bookkeeper)
    note.replaceChildren(`${sentence(`${both(bad)} could not be read`)} `, ...(good_.length ? [`${both(good_)} can be searched now. `, make("button", { className: "link", textContent: "Ask again", onclick: () => ask(note.dataset.q) })] : []));
    return;
  }
  note.replaceChildren(`${note.dataset.text} `, ...(left.length ? [`${JSON.parse(note.dataset.pending).length === 1 ? "It is" : "Some are"} still being added; ask again when that is done.`] : [`It can be searched now. `, make("button", { className: "link", textContent: "Ask again", onclick: () => ask(note.dataset.q) })]));
}
function finish(q, done, body, item) {
  render(done.text, { ...done.citations, marks: done.marks, next: 0 }, body);
  const list = make("ul", { className: "sources" });
  for (const [n, c] of Object.entries(done.citations)) {  // each with the passage itself, so that the answer can be checked at a glance
    const go = () => { view(c.doc, c.page, told(done.marks, n, c)); to_viewer(); };
    list.append(make("li", {}, make("button", { className: "link", textContent: `[${n}] ${source(c)}`, onclick: go }), ...old_note(c.doc),
      ...((c.pictures || []).length && !(c.quotes || []).length ? [make("small", { className: "aged", textContent: "Read from the picture by the app: check it on the page." })] : []),  // ux-2: collector
      ...(c.quotes || []).map(x => make("q", { textContent: x.replace(/\bField: ([^;]{1,60}); Value or effect: /g, "$1: ") })),  // a table row as the table says it (ux-3: game master)
      ...(c.pictures || []).map(b => make("button", { className: "cut", title: `Open ${source(c)}`, onclick: go }, make("img", { src: `api/page?doc=${c.doc}&page=${c.page}&box=${b}`, loading: "eager", alt: `Picture on page ${c.page}`, className: "waits", onload: e => e.target.classList.remove("waits") })))));
  }
  const denied = /^\W*(?:your |the )?documents? (?:do|does|did)(?: not|n't)|^\W*none of (?:your|the) documents/i.test(done.text);
  if (denied) for (const q of list.querySelectorAll("q")) q.remove();  // closest pages, not evidence (ux-2: student, bookkeeper)
  if (denied && last === q) { closest_for = q; const h = $("results").querySelector("h2"); if (h) h.textContent = h.textContent.replace(/\bbest matching pages\b/, "closest pages").replace(/\bmatching (pages?)\b/, "closest $1"); }
  const pending = JSON.parse(item.dataset.pending || "[]"), one = pending.length === 1;
  const unsearched = pending.length ? `${one ? pending[0] : both(pending.slice(0, 3)) + (pending.length > 3 ? ` and ${pending.length - 3} more` : "")} ${one ? "was" : "were"} still being added when you asked, so this answer does not use ${one ? "it" : "them"}.` : "";
  if (unsearched) {  // above the answer, where a flat "not in your documents" can't be read without it (ux-3: bookkeeper)
    const note = make("p", { className: "left-warn unsearched", role: "note" });
    note.dataset.pending = JSON.stringify(pending); note.dataset.q = q; note.dataset.text = unsearched;
    item.querySelector("h2").after(note); ready_note(note);
  }
  if (list.children.length) item.append(make("h3", { textContent: denied ? "Closest pages (they don't answer this)" : "What the documents say" }), list);
  if ((done.closest || []).length) {  // a denial: where to look next, beside the answer and not in it
    const by_doc = new Map(); for (const c of done.closest) by_doc.set(c.doc, [...(by_doc.get(c.doc) || []), c]);  // one line per document, its pages after it (ux-4: bookkeeper saw one long title three times, each with another date)
    const go = c => () => { view(c.doc, c.page, { best: c.box }); to_viewer(); };
    if (done.searched) {  // only descriptions of the pictures were searched: that comes first, and the pictures to look at (ux-5: collector, all three)
      body.prepend(make("p", {}, make("strong", { textContent: "The app could not find this in your documents. It may still be in a picture." })));
      item.append(make("p", { textContent: done.searched }), make("h3", { textContent: "Pictures to check yourself" }), make("ul", { className: "sources look" }, ...done.closest.slice(0, 4).map(c => make("li", {}, make("button", { className: "look-at", ariaLabel: `Look at ${source(c)}`, onclick: go(c) },
        make("img", { src: `api/page?doc=${c.doc}&page=${c.page}${c.box ? `&box=${c.box}` : ""}&small=1`, alt: "" }), make("span", { textContent: source(c) }))))));
    } else item.append(make("h3", { textContent: "Closest pages (they don't answer this)" }), make("ul", { className: "sources" }, ...[...by_doc.values()].map(cs => cs.length === 1
      ? make("li", {}, make("button", { className: "link", textContent: source(cs[0]), onclick: go(cs[0]) }), ...old_note(cs[0].doc))
      : make("li", {}, `${cs[0].title}: `, ...cs.flatMap((c, i) => [...(i ? [", "] : []), make("button", { className: "link", textContent: `p. ${c.page}`, ariaLabel: `${cs[0].title}, page ${c.page}`, onclick: go(c) })]), ...old_note(cs[0].doc)))));
    const under = $("results"), head = under.querySelector(":scope > h2");
    if (last === q && head) under.replaceChildren(make("details", {}, make("summary", { textContent: `More pages that came up (${under.querySelectorAll(".hit").length})` }), ...[...under.children].filter(e => e !== head)));  // one list of closest pages in view, not two (ux-5: student)
  }
  const sources = Object.entries(done.citations).map(([n, c]) => `[${n}] ${source(c)}`), sources_head = denied ? "Closest pages (they don't answer this)" : "Sources";
  const take = make("button", { className: "link", textContent: sources.length ? "Copy with sources" : "Copy", onclick: async () => {
    await copy(`${done.text}\n\n${done.searched ? `${done.searched}\n\n` : ""}${sources.length ? `${sources_head}:\n` : ""}${sources.join("\n")}`.trim());
    take.textContent = "Copied";
    setTimeout(() => { take.textContent = sources.length ? "Copy with sources" : "Copy"; }, 1500);
  } });
  item.append(make("p", { className: "acts" }, take, make("button", { className: "link", textContent: "Ask again", onclick: () => ask(q, true) })));
  talk.push([q, done.text]);
  const scope = item.dataset.out ? `\n(${item.dataset.out})\n` : "";  // the saved file says what the answer left out on purpose (ux-4: student)
  saved.push(`## ${q}\n\n${done.text}\n${done.searched ? `\n${done.searched}\n` : ""}${scope}${unsearched ? `\n${unsearched}\n` : ""}${sources.length ? `\n${sources_head}:\n${sources.map(s => `- ${s}`).join("\n")}\n` : ""}`);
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
let shown_pages = 0, closest_for = null;  // closest_for: the question whose answer said the documents don't answer it
let last = "", searched = 0, none = false;  // the last search, how many documents it could look through, whether it found nothing
const able = () => state.docs.filter(d => d.status === "done").length;
const coming = (every = false) => {  // files not searchable yet; for a search, not those that it would skip anyway (ux-3: student was told a left-out file was missing)
  const skip = !every && $("only-read").checked, out = f => skip && (f.read === false || state.docs.find(d => d.status === "working" && d.file === f.file)?.read === false || state.waiting.find(w => w.path === f.path || w.file === f.file)?.read === false);
  return [...new Set([...(state.working.file && !state.working.later ? [state.working] : []), ...state.docs.filter(d => d.status === "working"), ...state.waiting].filter(f => !out(f)).map(d => d.file))];
};
function late() {  // while documents are being added a search may miss them
  const p = $("late"), names = coming(), grown = able() > searched;
  for (const n of document.querySelectorAll("#turns .unsearched")) ready_note(n);
  if (!p) return;
  const reading = scrollY > 60 || $("turns").children.length || !$("viewer").hidden;  // then nothing moves under the reader's eyes
  if (grown && last && (none || !reading)) { results_again(); return; }
  const w = state.working;
  p.hidden = !names.length && (!grown || $("turns").children.length > 0);  // with an answer, its own note offers to ask again (ux-3: "Ask again" and "Search again" side by side)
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
  const good = hits.filter((h, k) => !weak(h, k)), rest = hits.filter(weak), words_n = at ? new RegExp(`${at.source}|`, "iu").exec("").length - 1 : 0,
    near = closest_for === q || words_n > 1 && !hits.some(h => h.has?.size >= 0.6 * words_n), pages = n => `${n} ${near ? "closest" : "matching"} page${n === 1 ? "" : "s"}`;  // the answer said they don't answer it: they are not called matching (ux-4: student; no score was found that can tell); nor are pages with only one of several words (ux-5: student)
  shown_pages = far ? 0 : good.length;  // the progress line counts the same pages (ux-3: "Reading 40 passages on 14 pages" over a list of 6)
  box.replaceChildren(make("h2", { className: none && !searched ? "loud" : "", textContent: none && !searched ? `Your search for “${q}” is waiting` : far ? `No page has your words${alone ? ` “${q}”` : ""}` : `${none ? "No matching pages" : good.length >= 12 ? `The 12 ${near ? "closest" : "best matching"} pages` : pages(good.length)}${$("kind").value ? " with a picture" : ""}${alone ? ` for “${q}”` : ""}` }));  // nonsense is not given "matching pages" (ux-3: student)
  const left_out = $("only-read").checked ? state.docs.filter(d => !d.read).length : 0;
  if (far) box.append(make("p", { className: "step", textContent: "Check the spelling, or try other words." }));
  box.append(make("p", { id: "late", className: none ? "" : "step", hidden: true }));
  late();
  if (none && coming().length) refresh();  // the progress stands here now, and no longer at the top
  if (none && searched) box.append(make("p", { textContent: `${searched === 1 ? "One document was" : `${searched - left_out} documents were`} searched. Try other or fewer words.` }));
  if (none && left_out) box.append(make("p", {}, `${left_out === 1 ? "One document that you left out of answers was" : `${left_out} documents that you left out of answers were`} skipped. `, make("button", { className: "link", textContent: "Search everything", onclick: () => { $("only-read").checked = false; results_again(); } })));
  if (unread.length) {  // a warning that stays and offers the way out (ux-2: researcher, whose answer named the wrong paper)
    const ids = state.docs.filter(d => !d.read && unread.includes(d.title)).map(d => d.id);
    const turn = [...$("turns").children].find(li => li.querySelector("h2")?.textContent === q), one_ = unread.length === 1;
    const warn = make("p", { className: "left-warn", role: "note" }, `${turn ? "This answer doesn't use" : "These pages don't include"} ${both(unread.map(t => `“${t}”`))}, which you marked “Left out”. ${one_ ? "It matches" : "They match"} your question closely${turn ? `, so the answer may be wrong without ${one_ ? "it" : "them"}` : ""}. `,  // by name: without it the answer passed for that paper's (ux-5: researcher, Astra and Opus)
     
      ...(ids.length ? [make("button", { className: "link", textContent: one_ ? "Use it and ask again" : "Use them and ask again", onclick: () => post("api/read", { ids, read: true }).then(refresh).then(() => ask(q)) })] : []));
    if (turn) { turn.querySelector(".left-warn")?.remove(); turn.querySelector("h2").after(warn); } else box.append(warn);  // inside the answer, above it, and still there when it is done (ux-3: researcher)
  }
  const one = new Set(hits.map(h => h.doc)).size === 1;  // then the title tells nothing, and the heading comes first
  let into = box;
  if (far) { into = make("details", {}, make("summary", { textContent: "Show the pages closest in meaning" })); box.append(into); }  // nonsense leads to a clear "no page", not to a screen of unrelated ones (ux-5: student)
  for (const [k, h] of [...good, ...rest].entries()) {
    if (k === good.length) {
      const name = `${rest.length === 1 ? "1 weaker match" : `${rest.length} weaker matches`}`;
      into = make("details", { open: good.length < 2 }, make("summary", { textContent: `${name}: only some of your words, or a similar meaning` })); box.append(into);
    }
    const count = p => at ? new Set([...`${p.text} ${p.text ? "" : p.section}`.matchAll(at)].map(m => m.slice(1).findIndex(Boolean))).size : 0, pic = pictured(h);
    const best = (pic ? h.passages : [...h.passages].sort((a, b) => count(b) - count(a))).find(p => p.text) || h.passages[0];
    const src = `api/page?doc=${h.doc}&page=${h.page}` + (pic ? `&box=${h.passages[0].box}` : "") + "&small=1";
    const caption = pic && (best.text.split("\n")[0].trim().match(/^(?:fig(?:ure)?\.?|exhibit|plate|map|chart|diagram|photo(?:graph)?|illustration|drawing|sketch)\b.{3,120}$/i) || [])[0];
    const low = h.title.toLowerCase(), path = best.section.replace(h.title, "").replace(/^ > /, "").split(" > ").filter(Boolean)
      .filter(x => !low.includes(x.toLowerCase()));  // no piece of the title again, also not a stray capitalised word of it (ux-4: cook saw "Table > TABLE > Everyday Cooking in Colour")
    const named = path.length && !/^(?:table|figure|page|contents|notes?|section)?[\s\d.]*$/i.test(path.at(-1)), head = caption || (named ? path.pop() : h.title);  // the same card looks the same however many documents there are (ux-5: trouble, all three)
    const lines = best.text.split("\n").slice(caption ? 1 : 0), sentences = lines.filter(l => /[.!?]$/.test(l.trim()));  // a drawing's loose labels make no sentence
    const said = best.kind !== "figure" ? lines : !caption ? lines.filter((l, i) => !i || sentences.includes(l)) : sentences.length ? sentences : lines.some(l => l.trim()) ? [`Words in the picture: ${lines.map(l => l.trim()).filter(Boolean).join(" · ")}`] : [];
    const only_head = at && !far && h.passages.every(p => !p.text.match(at)) && h.passages.some(p => p.section.match(at));
    const tell_id = `hit-${k}-${Math.random().toString(36).slice(2, 7)}`;
    into.append(make("button", { className: `hit${pic ? " pic" : ""}`, ariaLabel: `${pic ? "Picture: " : ""}${head}, page ${h.page}${head === h.title ? "" : `, in ${h.title.slice(0, 80)}`}`, onclick: e => { view(h.doc, h.page, { parts: pic || !best.text ? [] : lines, best: h.passages[0].box }); open_hit(e.currentTarget); } },
      make("img", { src, loading: k < 4 ? "eager" : "lazy", alt: "", className: "waits", onload: e => e.target.classList.remove("waits") }),
      make("div", {}, marked(`${head}, p. ${h.page}`, q, make("strong")), ...old_note(h.doc), marked([head === h.title ? "" : h.title, ...path].filter(Boolean).join(" > "), q, make("small", {}, ...(pic ? [make("span", { className: "tag", textContent: "Picture" })] : []))),
        marked(extract(said.map(l => l.replace(/\*\*([^*]+)\*\*/g, "$1").replace(/^\s*(?:#{1,6}|[•·*-])\s+/, "")), at, 290), q, make("p", { id: tell_id }, ...(only_head ? [make("span", { className: "only-head", textContent: "Only the heading has your words. " })] : []))))));
    into.lastElementChild.setAttribute("aria-describedby", tell_id);  // the name is short; the passage is read after it (ux-2: screen reader)
  }
}

// --- page viewer
let place = () => {}, zoom = 1;
// the page is drawn exactly as wide as it stands here: one that is stretched or shrunk has soft letters (ux-5: student, trader)
const address = (doc, page) => `api/page?doc=${doc}&page=${page}&width=${Math.round(($("sheet").clientWidth || $("cols").clientWidth * .55 - 22) * zoom * devicePixelRatio)}`;
const closing_text = () => { $("close").textContent = "× Close"; $("close").ariaLabel = "Close the page and go back to the answer"; };
const rect_of = t => {  // t: one mark, or "all" of them
  const els = t === "all" ? [...$("marks").children] : t?.isConnected ? [t] : [];
  if (!els.length) return null;
  const top = Math.min(...els.map(e => e.offsetTop)), left = Math.min(...els.map(e => e.offsetLeft));
  return { top, left, height: Math.max(...els.map(e => e.offsetTop + e.offsetHeight)) - top, width: Math.max(...els.map(e => e.offsetLeft + e.offsetWidth)) - left };
};
function pane() {  // the page view ends where the window ends, also while it stands below the question box: its lower part was out of sight, and with it the marked line (ux-5: cook, historian)
  const v = $("viewer");
  if (v.hidden || v.parentElement !== $("cols")) return void v.style.removeProperty("--pane");
  v.style.setProperty("--pane", `${Math.max(320, innerHeight - Math.max(v.getBoundingClientRect().top, document.querySelector("header").offsetHeight + 10) - 10)}px`);
}
addEventListener("scroll", pane, { passive: true }); addEventListener("resize", pane);
function center(t) {  // only the page moves, never the window: the answer and the page's own header stay where they are (ux-3: nine tasks lost both)
  const sheet = $("sheet"), r = rect_of(t), w = rect_of("all");
  if (!r) return;
  const seen = Math.max(120, Math.min(sheet.clientHeight, innerHeight - sheet.getBoundingClientRect().top));  // what of the pane is in the window
  sheet.scrollTop = r.height > seen - 40 ? r.top - 20 : r.top + r.height / 2 - seen / 2;
  const h = w && w.width <= sheet.clientWidth ? w : r;  // sideways the whole marked passage when it fits, so a row keeps its label (ux-4: nurse, trader)
  sheet.scrollLeft = h.width > sheet.clientWidth - 40 ? h.left - 20 : h.left + h.width / 2 - sheet.clientWidth / 2;
}
const zoomed = by => zoom_to(zoom * by);
let main_mark = null;  // the longest marked passage: where the view goes when not every mark fits any more (ux-5: technician's torque left the view at "+")
for (const e of ["wheel", "pointerdown", "touchmove"]) $("sheet").addEventListener(e, () => { aimed = null; }, { passive: true });  // moved by hand: from then on zooming keeps what is in the middle
const zoom_to = z => {
  const sheet = $("sheet"), mid = [(sheet.scrollLeft + sheet.clientWidth / 2) / Math.max(1, sheet.scrollWidth), (sheet.scrollTop + sheet.clientHeight / 2) / Math.max(1, sheet.scrollHeight)];
  zoom = Math.round(Math.min(4, Math.max(1, z)) * 100) / 100;
  $("sheet").style.setProperty("--zoom", zoom); $("zoom-level").textContent = `${Math.round(zoom * 100)}%`;
  $("smaller").disabled = zoom <= 1; $("bigger").disabled = zoom >= 4;
  place();
  const all = aimed === "all" && rect_of("all");
  if (all && (all.width > sheet.clientWidth || all.height > sheet.clientHeight) && main_mark?.isConnected) aimed = main_mark;
  if (aimed) center(aimed);  // zooming stays on the marked line (ux-2, ux-3: technician)
  else { sheet.scrollLeft = mid[0] * sheet.scrollWidth - sheet.clientWidth / 2; sheet.scrollTop = mid[1] * sheet.scrollHeight - sheet.clientHeight / 2; }
  if (!shown) return;
  const want = address(shown.doc, shown.page), next = new Image();  // a sharper picture, swapped in when it is there
  if ($("page").getAttribute("src") !== want) { next.onload = () => { if (want === address(shown.doc, shown.page)) { $("page").onload = null; $("page").src = want; } }; next.src = want; }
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
$("viewer-bar").addEventListener("click", () => { $("zoom-level").ariaLive = "polite"; }, true);  // the zoom is announced when someone changes it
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
  for (const e of document.querySelectorAll(".cite[aria-current]")) e.removeAttribute("aria-current");
  if (!origin) { scrollTo(0, left); opener?.isConnected && opener.focus({ preventScroll: true }); }  // back where the page was opened from (ux-2: keyboard)
  if (origin) {
    const key = origin; origin = "";
    $("cols").append($("viewer")); closing_text();
    library(); document.querySelector(`[data-key="${key}"]`)?.focus();
  }
}
function open_hit(card) {  // the card whose page is open says so; any other page clears it
  for (const c of document.querySelectorAll(".hit.open")) { c.classList.remove("open"); c.removeAttribute("aria-current"); }
  if (card) { card.classList.add("open"); card.setAttribute("aria-current", "true"); }
}
function joined(boxes) {  // lines that touch are one mark: frames around each ran through the figures between them (ux-5: game master)
  const out = [];
  for (const b of [...boxes].filter(b => b[2] > b[0]).sort((a, b) => a[1] - b[1])) {
    const near = out.find(o => b[1] - o[3] < 5 && b[0] < o[2] + 5 && b[2] > o[0] - 5);
    if (near) { near[0] = Math.min(near[0], b[0]); near[2] = Math.max(near[2], b[2]); near[3] = Math.max(near[3], b[3]); } else out.push([...b]);
  }
  return out;
}
$("next-mark").onclick = () => {  // several places on one page: one after the other (ux-5: game master's second figure was out of sight)
  const all = [...$("marks").children].filter(e => e.className !== "line"), k = (+$("next-mark").dataset.at + 1) % all.length;
  $("next-mark").dataset.at = k; aimed = all[k]; center(aimed); $("next-mark").textContent = `Passage ${k + 1} of ${all.length} ›`;
};
function view(doc, page, where) {
  open_hit(null);  // where: {parts of the page's text, boxes of pictures, best: the box to fall back on}
  const d = state.docs.find(x => x.id === doc);
  if (!d || page < 1 || page > d.pages) return;
  if (where || shown?.doc !== doc) { aimed = null; zoom_to(1); }
  const now = shown = { doc, page }, wanted = where ? place_of(doc, page, where.parts || [], where.keys || []) : null;
  if ($("viewer").hidden) { left = scrollY; opener = document.activeElement; if (history.state !== "page") history.pushState("page", ""); }
  aimed = null;
  $("viewer").hidden = false;
  for (const e of document.querySelectorAll(".cite[aria-current]")) e.removeAttribute("aria-current");
  $("viewer-title").textContent = d.title; pane();
  $("zoom-level").ariaLive = "off"; $("viewer-page").ariaLive = where ? "off" : "polite";  // a page that is turned to says its number; one that is opened gets the focus and says it there
  $("viewer-page").textContent = `page ${page} of ${d.pages}`;
  const told = (where?.parts || []).join(" … ").replace(/[*|#]+/g, " ").replace(/\s+/g, " ").trim();
  $("viewer-title").ariaLabel = `${d.title}, page ${page} of ${d.pages}`;  // what a screen reader says on arrival: document, page and the passage that is marked (recorder for ux-6)
  if (told) $("viewer-title").setAttribute("aria-description", `Marked on this page: ${told.slice(0, 300)}`); else $("viewer-title").removeAttribute("aria-description");
  const a = aged(doc);
  $("viewer-aged").hidden = !a;
  if (a) $("viewer-aged").replaceChildren(a[0], make("button", { className: "link", textContent: a[1].title, onclick: () => view(a[1].id, 1) }));
  $("prev").disabled = page === 1; $("next").disabled = page === d.pages;
  const img = $("page"), marks = $("marks");
  $("next-mark").hidden = true;
  marks.replaceChildren(); marks.toggleAttribute("data-cited", !!where?.cited);  // "the answer used this picture" only when an answer led here (ux-4: first run, from a search result)
  img.alt = `${d.title}, page ${page}`;
  const show = async () => {
    img.onload = img.onerror = null;
    img.classList.remove("waits");
    if ($("viewer-note").textContent === "Loading the page…") $("viewer-note").textContent = "";
    if (!where) return;
    const got = await wanted, { width, height } = got;
    if (!width || shown !== now) return;
    const boxes = joined(got.boxes), strong = joined(got.strong || []);
    const all = [...boxes, ...(where.boxes || [])];
    if (!all.length && where.best) all.push(where.best);
    const some = [...all.filter(b => b[2] > b[0]).sort((a, b) => a[1] - b[1]), ...strong.filter(b => b[2] > b[0]).sort((a, b) => a[1] - b[1])];
    const first = strong.length ? all.length : 0;  // the line that holds the claimed value, marked more strongly and scrolled to (ux-1: historian, technician)
    const pics = new Set([...(where.boxes || []), ...(!boxes.length && !(where.boxes || []).length && where.best ? [where.best] : [])].map(String));
    if (pics.size) $("viewer-note").textContent = `${where.cited ? "The answer used" : "Your search found"} the picture in the frame.`;  // beside the page, not over its text (ux-5: nurse, cook)
    marks.replaceChildren(...some.map((b, k) => make("div", { className: k >= all.length ? "line" : pics.has(String(b)) ? "pic" : "" })));
    place = () => some.forEach((b, k) => { const pad = marks.children[k]?.className === "pic" ? 4 : 2; [b[0] - pad, b[1] - pad, b[2] - b[0] + 2 * pad, b[3] - b[1] + 2 * pad].forEach((v, i) => {
      marks.children[k]?.style.setProperty(["left", "top", "width", "height"][i], `${v * (i % 2 ? img.clientHeight / height : img.clientWidth / width)}px`);
    }); });
    $("next-mark").hidden = all.length < 2; $("next-mark").dataset.at = -1; $("next-mark").textContent = `${all.length} passages ›`;
    const to = marks.children[first], size_of = b => (b[2] - b[0]) * (b[3] - b[1]), from = strong.length ? all.length : 0;
    main_mark = some.length ? marks.children[some.reduce((m, b, k) => k >= from && size_of(b) > size_of(some[m]) ? k : m, from)] : null;
    // the page opens large enough to read the marked words: a line about 15 px high, at most 2.5 times (ux-3: nurse, keyboard, historian could not read the value)
    const line = strong.find(b => b[3] > b[1]), unit = img.clientWidth / zoom / width;
    const wide = Math.max(Math.max(...some.map(b => b[2])) - Math.min(...some.map(b => b[0])), 1) * unit + 24, whole = $("sheet").clientWidth / wide;  // the whole marked passage stays in the width of the pane (ux-4: technician, nurse, trader)
    const fit = !some.length || to?.className === "pic" ? 1 : Math.min(whole, line ? 12.5 / ((line[3] - line[1]) * 0.8 * unit) : 12.5 / (11 * unit)), opens = fit < 1.2 ? 1 : fit;  // whole lines first, larger only when the words would be too small to read (ux-5: keyboard)
    // every marked place at once when they fit, even a little smaller; else the line with the value (ux-4: technician's torque stood below the fold)
    const sheet = $("sheet"), box = some.length ? [Math.min(...some.map(b => b[0])), Math.min(...some.map(b => b[1])), Math.max(...some.map(b => b[2])), Math.max(...some.map(b => b[3]))] : null;
    const all_fit = box ? Math.min(sheet.clientWidth / ((box[2] - box[0]) * unit + 24), sheet.clientHeight / ((box[3] - box[1]) * unit + 24)) : 0;
    const together = some.length > 1 && all_fit >= 1;
    aimed = together ? "all" : to;
    zoom_to(Math.min(2.5, Math.max(zoom, together ? Math.min(opens, all_fit) : opens)));
    requestAnimationFrame(() => { if (shown === now) center(aimed); });  // once more after layout: the mark must not end at the bottom edge (ux-4: historian, cook)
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
const sort = { by: "title", way: 1 }, fresh = new Set(), known = new Set(); let knew = false;  // known: the documents there were when the window opened  // fresh: added while the window was open; on top until the list is sorted
for (const th of document.querySelectorAll("th[data-sort]")) th.firstElementChild.onclick = () => {
  sorted(th.dataset.sort, sort.by === th.dataset.sort ? -sort.way : th.dataset.sort === "date" ? -1 : 1);  // dates: the newest first (ux-5: big library)
};
$("order").onchange = e => { const [by, way] = e.target.value.split(" "); sorted(by, +way); };
function sorted(by, way) {
  sort.by = by; sort.way = way;
  fresh.clear(); for (const d of state.docs) known.add(d.id);
  const th = document.querySelector(`th[data-sort="${by}"]`), same = `${by} ${way}`;
  $("order").value = [...$("order").options].some(o => o.value === same) ? same : "";
  for (const x of document.querySelectorAll("th[data-sort]")) x === th ? x.setAttribute("aria-sort", sort.way > 0 ? "ascending" : "descending") : x.removeAttribute("aria-sort");
  library();
}
async function why(d, cell) {  // pages that say the same are one line, "Pages 1 to 4" (ux-3: bookkeeper read one sentence four times)
  const list = make("ul", { className: "why" }), runs = [];
  for (const p of await (await fetch(`api/problems?doc=${d.id}`)).json()) {
    const what = p.status === "image-only" ? "a picture without text: only what the app saw in it can be found" : p.status === "failed" ? "could not be read" : p.note === "read closely" ? "a scan, read with text recognition and checked again for its tables and numbers" : `a scan, read with text recognition${p.note ? ` (${p.note})` : ""}`;
    const r = runs.at(-1);
    if (r && r.what === what && r.to === p.page - 1) r.to = p.page; else runs.push({ from: p.page, to: p.page, what });
  }
  for (const r of runs) list.append(make("li", { textContent: `${r.from === r.to ? `Page ${r.from}` : `Pages ${r.from} to ${r.to}`}: ${r.what}.` }));
  const scans = runs.some(r => r.what.startsWith("a scan"));
  cell.append(...(list.children.length ? [list, ...(scans ? [make("p", { className: "step", textContent: "Text recognition can misread a letter or a number: check those on the page." })] : [])] : [make("p", { className: "step", textContent: "Every page was read." })]),
    make("button", { className: "link", textContent: "Hide pages", ariaLabel: `Hide the pages of ${d.title}`, onclick: () => { open_.delete(d.id); library(); } }));
}
const can_pick = d => d.status !== "working";  // a file on its way has no box to tick, so "all" leaves it out too
function listed() {
  const words = $("filter").value.toLowerCase().split(/\s+/), which = $("which").value;
  const key = d => sort.by === "read" ? +d.read : d[sort.by] || "";
  for (const d of state.docs) if (d.status === "working" || knew && !known.has(d.id)) fresh.add(d.id);  // also one that was added too fast to be seen working (ux-3: student's file jumped into the alphabet)
  const blank = d => ["date", "kind"].includes(sort.by) && !d[sort.by];  // undated and undescribed documents go last, whichever way (ux-1: big library)
  const order = [...fresh], place = d => fresh.has(d.id) ? order.indexOf(d.id) : order.length;  // in the order they came, so that a finished row stays where it was (ux-4: first run)
  return [...state.docs].sort((a, b) => place(a) - place(b) || blank(a) - blank(b) || sort.way * (typeof key(a) === "number" && typeof key(b) === "number" ? key(a) - key(b) : String(key(a)).localeCompare(String(key(b)), undefined, { numeric: true }))).filter(d => words.every(w => `${d.title} ${d.kind} ${d.folder} ${d.file}`.toLowerCase().includes(w))
    && (!which || (which === "read" && d.read) || (which === "unread" && !d.read) || (which === "trouble" && trouble(d))));
}
const being = w => `${[share(w) ? `${share(w)}% ${state.working.path && again_of(w) ? "read" : "added"}` : again_of(w) ? "Being read again" : "Being added", remaining(w)].filter(Boolean).join(", ")}.\n${sentence(stage(w))}`;
const again_of = w => state.docs.find(d => d.status === "working" && d.file === w.file)?.again || state.waiting.find(f => f.path === w.path)?.again;  // always two lines, so that nothing below them moves
const ready = d => d.status === "working" ? state.working.file === d.file ? being(state.working) : d.again ? "Waiting to be read again" : "Being added" : "Ready";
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
  item.append(open, make("small", { className: bad ? "bad" : "", textContent: bad || [d.kind, d.date && day(d.date), d.pages && `${d.pages} ${d.pages === 1 ? "page" : "pages"}`, d.status === "working" && "being added"].filter(Boolean).join(", ") }),
    ...(d.status === "working" ? [] : [make("span", { className: "marks" }, make("label", {}, box, " Select"), ...(d.status === "failed" ? [] : [read]))]));
  return item;
}
const look = on => { covers = on; $("as-covers").ariaPressed = String(on); $("as-list").ariaPressed = String(!on); $("covers").hidden = !on; $("list").hidden = on; $("sorting").hidden = !on; library(); };
const advice = note => /needs a password/.test(note || "") ? `it needs a password. Open it with the password in your PDF reader, choose Print, pick ${mac ? "“Save as PDF”" : "“Microsoft Print to PDF”"}, and add the new file.` : note;  // how, in steps (ux-4: bookkeeper)
const trouble = d => d.status === "failed" ? `Could not be read: ${advice(d.note)}` : d.page_status.failed ? `${d.page_status.failed} of ${d.pages} pages could not be read` : "";
const queue_shown = f => {  // a file on its way stands in the list where it will belong, never under problems (ux-4: bookkeeper)
  const which = $("which").value, words = $("filter").value.toLowerCase().split(/\s+/);
  return words.every(w => `${f.file} ${f.again || ""}`.toLowerCase().includes(w)) && (!which || (which === "read" && f.read !== false) || (which === "unread" && f.read === false));
};
function library() {
  const docs = listed(), held = document.activeElement?.dataset?.key;
  const words = $("filter").value.toLowerCase().split(/\s+/), queued = state.waiting.filter(queue_shown);
  const waits = f => f.path === state.working.path ? being(state.working) : state.disk ? "Paused until there is disk space." : "Waiting";
  const drop = f => make("button", { className: "link", textContent: dropped.has(f.path) ? "Stopping…" : again_of(f) ? "Cancel" : "Cancel adding", disabled: dropped.has(f.path), ariaLabel: again_of(f) ? `Cancel reading ${f.file} again` : `Cancel adding ${f.file}`,
    title: again_of(f) ? "The document then leaves the library until you add it again" : "", onclick: () => { dropped.add(f.path); library(); post("api/cancel", { path: f.path }).then(refresh); } });
  for (const p of dropped) if (p !== state.working.path && !state.waiting.some(f => f.path === p)) dropped.delete(p);
  const first = docs.filter(d => fresh.has(d.id)).length, at = (all, more) => [...all.slice(0, first), ...more, ...all.slice(first)];  // what was just added, what is being added, then what waits
  $("covers").replaceChildren(...(covers ? at(docs.map(cover), queued.map(f => make("li", { className: "queued" }, make("span", { className: "none", textContent: waits(f) }), make("strong", { textContent: f.again || f.file }), drop(f)))) : []));
  for (const k of ["kind", "date"]) $("list").classList.toggle(`no-${k}`, !state.docs.some(d => d[k]));  // an empty column only takes room; a filter doesn't move the columns (ux-4: bookkeeper)
  $("docs").replaceChildren(...at((covers ? [] : docs).map(d => {
    const box = make("input", { type: "checkbox", checked: picked.has(d.id), ariaLabel: `Select ${d.title}`, onchange: e => { e.target.checked ? picked.add(d.id) : picked.delete(d.id); counted(); } });
    const busy = d.status === "working", use = use_switch(d, true);
    box.dataset.key = `pick-${d.id}`; use.dataset.key = `read-${d.id}`;
    const bad = trouble(d), name = make("button", { className: "name", textContent: d.status === "working" ? d.again || d.file : d.title, disabled: d.status !== "done", onclick: () => from_library(d.id) });
    name.dataset.key = `open-${d.id}`;
    return make("tr", { className: d.read ? "" : "out" }, make("td", {}, busy ? not_yet() : box), make("th", { scope: "row", title: d.about }, name, ...old_note(d.id), make("small", { textContent: `${d.folder.split(/[\\/]/).filter(Boolean).at(-1) || ""} / ${d.file}`, title: `${d.folder}/${d.file}` })), make("td", d.kind ? { textContent: d.kind } : { className: "none", textContent: "", ariaLabel: d.status === "done" && !d.described ? "not described yet" : "no kind", title: d.status === "done" && !d.described ? "Not described yet: the app does this when the computer is idle" : "" }),
      make("td", d.date ? { textContent: day(d.date) } : { className: "none", textContent: "", ariaLabel: "no date" }),  // left blank, not words or dashes in every row (ux-3, ux-4: big library)
      make("td", { className: "num", textContent: d.pages || (state.working.file === d.file && state.working.pages) || "" }), busy ? dash(d.read, `${d.folder}/${d.file}`, d.file) : d.status === "failed" ? make("td") : make("td", {}, use),
      busy ? make("td", {}, `${ready(d)} `, ...(state.working.file === d.file ? [drop(state.working)] : [])) : state_(d, bad, bad || ready(d)));
  }), (covers ? [] : queued).map(f => make("tr", { className: "queued" }, make("td", {}, not_yet()), make("th", { scope: "row", textContent: f.again || f.file }, make("small", { textContent: `${f.path.split(/[\\/]/).at(-2) || ""} / ${f.file}` })), make("td"), make("td"), make("td"), dash(f.read, f.path, f.file), make("td", { className: state.disk ? "paused" : "" }, `${waits(f)} `, drop(f))))));
  if (held) document.querySelector(`[data-key="${held}"]`)?.focus({ preventScroll: true });  // the list was drawn anew
  const any = state.docs.length + state.waiting.length;
  for (const id of ["bulk", "look"]) $(id).hidden = !any;  // nothing to filter yet (ux-5: first run)
  $("empty").hidden = docs.length + queued.length > 0;
  $("empty").textContent = !any ? "No documents yet. Add a folder of PDFs to start. Everything stays on this computer." : $("which").value === "trouble" && !words[0] ? `No document has problems${coming().length ? " so far. Files that are still being added are checked when they are read" : ""}.` : "No document fits this filter.";
  $("list").hidden = covers || !(docs.length + queued.length);  // no table head over nothing
  for (const f of unwatched) if (state.folders.includes(f)) unwatched.delete(f);
  $("folders").replaceChildren(...state.folders.map(f => make("li", {}, `Watching ${f} for new and changed PDF files. `, make("button", { className: "link", textContent: "Stop watching", ariaLabel: `Stop watching ${f}`, onclick: () => { unwatched.add(f); post("api/unwatch", { folder: f }).then(refresh); } }))),
    ...[...unwatched].map(f => make("li", { role: "status" }, `No longer watching ${f}. The documents from it stay in the library${state.waiting.length ? ", and files from it that were waiting are still added" : ""}. `,  // what stopping does, and the way back (ux-3: first run)
      make("button", { className: "link", textContent: "Watch it again", onclick: () => post("api/add", { paths: [f], watch: true }).then(refresh) }))));
  counted();
}
function state_(d, bad, text) {
  const cell = make("td", { className: bad ? "bad" : "", textContent: text });
  if (d.status === "done" && (bad || d.page_status.ocr || d.page_status["image-only"])) {
    const more = make("button", { className: "link", textContent: bad || !d.page_status.ocr ? "Which pages" : `${d.page_status.ocr} scanned ${d.page_status.ocr === 1 ? "page" : "pages"}`, ariaLabel: `${d.title}: pages not read normally`, onclick: () => { more.remove(); open_.add(d.id); why(d, cell); } });
    if (open_.has(d.id)) why(d, cell); else cell.append(" ", more);
  }
  return cell;
}
const use_switch = (d, row) => {  // a switch, not a second checkbox: one meaning per box in a row (ux-1: student, researcher, first run)
  const b = make("button", { className: `use${d.read ? " on" : ""}`, role: "switch", ariaChecked: String(!!d.read), ariaLabel: `${d.title}: in answers`,
    title: d.read ? "Used in answers. Click to leave it out, for a book that you haven't read yet." : "Left out of answers. Click to use it.",
    textContent: d.read ? "In answers" : "Left out", onclick: () => post("api/read", { ids: [d.id], read: !d.read }).then(refresh) });
  b.dataset.key = `read-${d.id}`;
  return b;
};
const not_yet = () => make("input", { type: "checkbox", disabled: true, ariaLabel: "Can be selected when it has been added", title: "Can be selected when it has been added" });
const dash = (read, path, file) => make("td", {}, make("button", { className: `use soon${read === false ? "" : " on"}`, role: "switch", ariaChecked: String(read !== false), ariaLabel: `${file}: in answers once added`,
  title: read === false ? "It will be left out of answers once it is added. Click to use it." : "It will be used in answers once it is added. Click to leave it out, for a book that you haven't read yet.",
  textContent: read === false ? "Will be left out" : "Will be used", onclick: () => post("api/read_waiting", { path, read: read === false }).then(refresh) }));
const open_ = new Set(), dropped = new Set(), unwatched = new Set();  // documents whose pages are listed; files that the user doesn't want after all
const flash = { text: "", until: 0 };  // what was just done, said for a few seconds where the counts stand
const said = text => { flash.text = text; flash.until = Date.now() + 9000; counted(); setTimeout(counted, 9100); };
function counted() {
  for (const id of [...picked]) if (!state.docs.some(d => d.id === id)) picked.delete(id);
  const bad = state.docs.filter(d => d.status === "failed").length, again = coming(true).filter(f => state.waiting.some(w => w.file === f && w.again) || state.docs.some(d => d.file === f && d.again)).length, adding = coming(true).length - again;
  const extra = state.waiting.filter(f => !state.docs.some(d => d.status === "working" && d.file === f.file));  // files on their way that have no row of their own yet
  const total = state.docs.length + extra.length, shown_n = listed().length + extra.filter(queue_shown).length;  // the counts are of the rows that the list shows (ux-4: student saw "0 of 71 shown" over one row)
  const sum = [shown_n !== total && `${shown_n} of ${total} shown`, `${able()} can be searched`, bad && `${bad} could not be read`, adding && `${adding} ${state.disk ? "paused" : "being added"}`, again && `${again} being read again`].filter(Boolean).join(", ");  // a file that could not be read is not counted as searchable (ux-3: bookkeeper)
  $("picked").textContent = picked.size ? `${picked.size} selected` : Date.now() < flash.until ? flash.text : [state.docs.length && `${sum}.`, state.docs.length && "Tick documents to select them, then use them in answers, leave them out or remove them together."].filter(Boolean).join(" ");
  $("list-caption").textContent = `${total} documents. ${sum}.`;
  for (const b of ["mark-read", "mark-unread", "again", "remove"]) $(b).hidden = !picked.size;
  const docs = listed().filter(can_pick);
  $("all").disabled = !docs.length;
  $("all").checked = docs.length > 0 && docs.every(d => picked.has(d.id));
}
// --- what is wrong and what to do about it: every problem in a row of its own, always in the same place
let drawn_notice = "", pressed = 0;
const seen_at = { n: 0 };
let mac = navigator.platform.startsWith("Mac");  // the machine that runs the app, once its state is known (ux-2: trouble told Windows users about Applications)
const both = names => names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`;
const either = names => names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} or ${names.at(-1)}`;
const bytes = n => n < 1e6 ? "less than 1 MB" : n < 1e9 ? `${Math.round(n / 1e6)} MB` : n < 1e12 ? `${(n / 1e9).toFixed(n < 1e10 ? 1 : 0)} GB` : `${(n / 1e12).toFixed(1)} TB`;
const clock = t => new Date(t * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
const gb = n => n < 0.95e9 ? `${Math.max(1, Math.round(n / 1e8)) * 100} MB` : `${(n / 1e9).toFixed(n < 9.5e9 && n % 1e9 > 5e7 ? 1 : 0)} GB`;
addEventListener("pointerdown", e => {  // "already in the library" has been read once the user goes on with something else (ux-5: student)
  if (!$("notice").contains(e.target)) for (const l of state.log || []) if (l.good === "same" && Date.now() / 1000 - l.at > 4) gone.add(l.at);
});
const gone = new Set(), unfolded = new Set(), opened = Date.now() / 1000, told_bad = new Set();  // told_bad: unreadable documents that were known or whose message was closed  // good news that was closed, messages whose details are shown
// Every message has a line that says what is the matter and a line that says what to do, always in the same order, so that nothing moves while one of them changes.
function problems() {
  const rows = [], p = state.problem, t = state.trouble || {}, trying = state.loading || Date.now() - pressed < 1200;
  if (state.disk) {
    const n = state.waiting.length, what = n === 1 ? state.waiting[0].file : `${n} documents`, drive = state.drive ? `drive ${state.drive.replace(":", "")}` : "the disk with your library", need = gb(Math.max(1e8, state.disk.need - state.disk.free));
    const one = n === 1 && state.waiting[0];  // a single file can be given up from here, on every tab (ux-5: trouble)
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
      checked: at && (t.need ? `Checked at ${at}: still not enough.` : `Tried again at ${at}: it didn't work.`), act: t.need ? `${how}. Written answers then start by themselves.${able() ? " You can still search your PDFs." : " Your PDFs can be searched as soon as they are added."}` : t.do,
      more: t.need ? `Writing needs about ${Math.round(t.need / 1e9)} GB of ${kind}${t.free != null ? `, and ${gb(t.free)} is free now` : ""}.${users.length ? ` ${users.map(([name, size]) => `${name} uses ${gb(size)}`).join(", ")}.` : ""} If no other program is open, save your work and restart the computer.` : t.why });
  }
  const same = state.log.filter(l => l.good === "same" && l.at > opened - 15 && Date.now() / 1000 - l.at < 30 && !gone.has(l.at));  // read by then; it doesn't stay over everything that follows (ux-3: student)
  const unreadable = state.docs.filter(d => d.status === "failed" && !told_bad.has(d.id));  // a file added now that could not be read says so, also where the library isn't open (ux-3: bookkeeper)
  if (unreadable.length) rows.push({ topic: "unreadable", dismiss: () => unreadable.forEach(d => told_bad.add(d.id)), problems: true,
    title: unreadable.length === 1 ? `${unreadable[0].file} could not be added` : `${unreadable.length} files could not be added`,
    act: unreadable.length === 1 ? sentence(advice(unreadable[0].note) || "it could not be read.") : `${both(unreadable.slice(0, 4).map(d => d.file))}${unreadable.length > 4 ? ` and ${unreadable.length - 4} more` : ""}. The library says why for each.` });
  if (same.length) rows.push({ topic: "same", good: same.at(-1).at, info: true, title: same.length === 1 ? same[0].text.replace(": already", " is already") : `${same.length} files are already in the library`, act: "The content is the same, so nothing was added again." });
  for (const l of state.log) if (l.good === "answers" && l.at > opened - 15 && !gone.has(l.at) && !rows.some(r => r.topic === l.good)) rows.push({ topic: l.good, good: l.at, title: l.text.replace(/\.$/, ""), act: !(last && !none && !$("turns").children.length) ? "You can ask a question now." : `You can get an answer to “${short(last, 60)}” now.` });
  for (const l of state.log) if (l.good === "moved" && !gone.has(l.at) && !rows.some(r => r.topic === "moved")) rows.push({ topic: "moved", good: l.at, title: "The library has moved", act: l.text });
  if (state.lost) rows.push({ topic: "lost", title: `Your library is in ${state.lost}, which is not there now`, act: "Connect the drive that holds it, then close the app and open it again. Until then this window shows an empty library." });
  if (state.moving?.what === "failed" && !gone.has("move-failed")) rows.push({ topic: "move", dismiss: () => gone.add("move-failed"), title: "The library could not be moved", act: state.moving.error });
  for (const k of unfolded) if (!rows.some(r => r.topic === k && r.more)) unfolded.delete(k);
  for (const r of rows) seen_at[r.topic] ??= ++seen_at.n;  // a new message goes below the others, so that no button moves away under the pointer
  for (const k in seen_at) if (k !== "n" && !rows.some(r => r.topic === k)) delete seen_at[k];
  const last_of = topic => Math.max(...rows.filter(r => r.topic === topic).map(r => r.good || Infinity));
  return rows.filter(r => !r.good || r.good === last_of(r.topic)).sort((a, b) => seen_at[a.topic] - seen_at[b.topic]).map(r => ({ ...r, all: unfolded.has(r.topic) }));
}
function tell(rows, bad) {
  const offer = $("ask").hidden && last && state.ready.answers && !$("turns").children.length && !none ? last : "";
  const now = JSON.stringify([rows, bad, offer]);
  if (now === drawn_notice) return;
  drawn_notice = now;
  const held = $("notice").contains(document.activeElement) && (document.activeElement.id || "notice");
  $("notice").hidden = !rows.length; $("notice").className = bad ? "bad" : rows.length > 1 ? "several" : "";
  $("notice").replaceChildren(...rows.map(r => {
    const again = () => { pressed = Date.now(); post("api/retry", {}).then(refresh); tell(problems()); setTimeout(refresh, 1300); };
    const more = () => { r.all ? unfolded.delete(r.topic) : unfolded.add(r.topic); bad ? tell(closing(), true) : tell(problems()); };
    return make("div", { className: `row ${r.info ? "info" : r.good ? "good" : r.busy ? "busy" : ""}` }, make("span", { className: "sign", ariaHidden: "true", textContent: r.info ? "i" : r.good && !r.dismiss ? "✓" : r.busy ? "" : "!" }),
      make("div", {}, make("strong", { textContent: r.title }), make("p", {}, ...(r.checked ? [make("b", { className: "checked", textContent: r.checked }), " "] : []), r.act), ...(r.all && r.more ? [make("p", { className: "more", textContent: r.more })] : [])),
      make("span", { className: "acts" }, ...(r.more ? [make("button", { id: `more-${r.topic}`, className: "link", textContent: r.all ? "Less" : r.about ? `${r.about} details` : "Details", ariaLabel: `${r.all ? "Less" : "Details"}: ${r.title}`, ariaExpanded: String(r.all), onclick: more })] : []),
        ...(r.good && r.topic === "answers" && offer ? [make("button", { id: "offer", textContent: "Get answer", ariaLabel: `Get an answer to “${offer}”`, onclick: () => { tab("ask"); $("q").value = offer; ask(offer); } })] : []),
        ...(r.storage && state.storage ? [make("button", { id: "storage", textContent: "Open storage settings", onclick: () => post("api/storage", {}).catch(() => {}) })] : []),
        ...(r.cancel ? [make("button", { id: "cancel-paused", className: "link", textContent: r.cancel.stopping ? "Stopping…" : "Cancel adding", disabled: r.cancel.stopping, ariaLabel: `Cancel adding ${r.cancel.file}`,
          onclick: () => { dropped.add(r.cancel.path); tell(problems()); post("api/cancel", { path: r.cancel.path }).then(refresh); } })] : []),
        ...(r.list ? [make("button", { id: "show-paused", className: "link", textContent: "Show in library", onclick: () => tab("library") })] : []),
        ...(r.problems ? [make("button", { id: "show-problems", className: "link", textContent: "Show problems", onclick: () => { r.dismiss(); $("which").value = "trouble"; tab("library"); } })] : []),
        ...(r.dismiss ? [make("button", { id: `close-${r.topic}`, className: "x", textContent: "×", ariaLabel: `Close the message: ${r.title}`, onclick: () => { r.dismiss(); tell(problems()); } })] : []),
        ...(r.retry ? [make("button", { id: "retry", textContent: r.about === "Memory" ? "Check memory again" : "Try again now", onclick: again })] : []),
        ...(r.good ? [make("button", { id: `close-${r.topic}`, className: "x", textContent: "×", ariaLabel: `Close the message: ${r.title}`, onclick: () => { for (const l of state.log) if (l.good === r.topic) gone.add(l.at); tell(problems()); } })] : [])));
  }));
  if (held) ($(held) || $("notice")).focus();
}

const STAGES = { reading: [0, 50], indexing: [50, 35], pictures: [85, 15] };  // one figure for the whole document, which only goes up
const share = w => { const [from, part] = STAGES[w.what] || [0, w.later ? 100 : 0]; return w.total ? Math.round(from + part * w.done / w.total) : from; };
const stage = w => w.what === "reading" && w.done === w.total ? "preparing it for search" : ({ opening: `opening ${w.file}`, reading: `reading page ${w.done} of ${w.total}`, indexing: "preparing it for search", pictures: `looking at picture ${w.done} of ${w.total}` })[w.what] || "";
const sentence = s => s && `${s[0].toUpperCase()}${s.slice(1).replace(/\.$/, "")}.`;
let pace = {};  // when the document that is being added was first seen, and how far it was
function remaining(w) {  // what is left, judged by how fast it went so far
  if (!w.file || w.later || !w.total) return "";
  const now = share(w), at = Date.now() / 1000;
  if (pace.path !== w.path || now < pace.from) pace = { path: w.path, from: now, at, text: "" };
  if (now - pace.from >= 10 && at - pace.at > 6 && now !== pace.now) { const left = (at - pace.at) * (100 - now) / (now - pace.from); pace.now = now; pace.text = left < 50 ? "less than a minute left" : left < 100 ? "about a minute left" : left < 5400 ? `about ${Math.round(left / 60)} minutes left` : `about ${Math.round(left / 3600)} hours left`; }
  return pace.text;
}
const detailed = () => { const all = state.docs.filter(d => d.status === "done"); return `${all.filter(d => d.described).length} of ${all.length}`; };
const doing = w => w.later ? `In the background: reading pictures and details, ${detailed()} documents done` : `${again_of(w) ? "Reading again:" : "Adding"} ${again_of(w) || w.file}${share(w) ? `, ${share(w)}%` : "…"}`;  // (ux-4: student read "Adding" for a re-read)
function stopped(on) {  // nothing in the window works any more, and it must not look as if it did
  document.body.classList.toggle("stopped", on);
  for (const e of document.querySelectorAll("header, main")) e.inert = on;
}
const closing = () => {
  const left = coming(), what = left.length === 1 ? left[0] : `${left.length} documents`;
  return [{ topic: "stopped", all: unfolded.has("stopped"), title: "The app has stopped", act: `Close this window and open PDF Library again ${mac ? "from Applications" : "from the Start menu"}. Your library is safe${left.length ? `, and adding ${what} continues then` : ""}. You can still read what is on this page, but nothing can be opened from it.`,
    more: `The program behind this window has been closed or has ended because of a fault. If it stops again, restart the computer. What it did last is written in the files ending in .log in ${state.home || "the library folder"}.` }];
};
function show_moving(m) {  // the library is closed while it moves: the window says how far it is, and nothing else can be done
  const box = $("moving"), first = box.hidden;
  box.hidden = false; for (const e of document.querySelectorAll("header, main")) e.inert = true;
  $("moving-bar").value = m.total ? m.done / m.total : 0;
  $("moving-state").textContent = `${({ stopping: "Pausing the app…", copying: "Copying", checking: "Checking the copy…", cleaning: "Deleting the old copy…" })[m.what] || ""}${m.what === "copying" ? ` ${bytes(m.done)} of ${bytes(m.total)} to ${m.to}.` : ""}`;
  if (first) box.focus();
}
async function refresh() {
  try {
    const now = await (await fetch("api/state")).json();
    if (now.moving && !now.docs) return show_moving(now.moving);
    const was_moving = !$("moving").hidden;
    state = now;
    if (was_moving) { $("moving").hidden = true; for (const e of document.querySelectorAll("header, main")) e.inert = false; if (!$("settings").hidden) settings(); }
  } catch {
    if (document.body.classList.contains("stopped")) return;
    $("busy").textContent = ""; unfolded.clear(); stopped(true);
    tell(closing(), true);
    $("notice").focus(); scrollTo(0, 0);
    return;
  }
  if (document.body.classList.contains("stopped")) stopped(false);
  if (!knew) { knew = true; for (const d of state.docs) { known.add(d.id); if (d.status === "failed") told_bad.add(d.id); } }
  if (state.platform) mac = state.platform === "darwin";
  if (!$("settings").hidden) settings_state();  // the settings tab follows the model's state while it is open (ux-2: settings stayed on "starting")
  $("count").textContent = able(); $("count").hidden = !able();  // those that can be searched
  const out_n = state.docs.filter(d => !d.read).length + state.waiting.filter(f => f.read === false).length;
  $("read-filter").hidden = !out_n;  // it would change nothing
  $("read-filter").lastElementChild.textContent = `Only use documents marked “In answers” (${out_n} left out)`;  // says what it does and to how many (ux-3: researcher, opus)
  late();
  const w = state.working, last = state.log.at(-1), more = state.queue ? `, ${state.queue} more waiting` : "";
  const waits = state.waiting.length;
  const told = !$("ask").hidden && !!$("late")?.querySelector("progress");  // the same bar stands below already
  $("busy-bar").hidden = !w.file || !!state.disk || told || !!w.later; if (w.file) share(w) ? $("busy-bar").value = share(w) : $("busy-bar").removeAttribute("value");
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
  document.body.classList.toggle("empty", !$("welcome").hidden);  // nothing to search yet: adding PDFs is the one thing to do (ux-4: first run)
  const now = JSON.stringify([state.docs, state.folders, state.waiting, !!state.disk, w.later ? 0 : [w.file, share(w), stage(w)]]);
  if (!$("library").hidden && now !== drawn) library();  // only when something changed, so that the focus stays where it is
  drawn = now;
}
let drawn = "";
const lasts = s => s < 90 ? `${Math.max(1, Math.round(s))} seconds` : `${Math.round(s / 60)} minutes`;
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
  $("setup-go").textContent = d ? "Resume download" : "Download";
  if (!d) return;
  $("setup-bar").value = d.have / d.total; $("setup").className = ["failed", "waiting"].includes(d.what) ? d.what : "";
  const left = d.seconds_left > 90 ? `, about ${Math.round(d.seconds_left / 60)} minutes left` : d.seconds_left ? ", about a minute left" : "";
  $("setup-state").textContent = d.what === "failed" ? `The download has stopped at ${size(d.have)} of ${size(d.total)}, because ${d.error}. ${/connection/.test(d.error) ? "Check your internet connection, then press Resume download. " : ""}Nothing is lost: it goes on from there.` : d.what === "stopped" ? `Paused at ${size(d.have)} of ${size(d.total)}.`
    : d.what === "checking" && d.have >= d.total ? "Everything has arrived. Checking the files…" : d.what === "waiting" ? `The connection was lost at ${size(d.have)} of ${size(d.total)}. Trying again…` : `Downloading: ${size(d.have)} of ${size(d.total)} (${Math.floor(d.have / d.total * 100)}%)${left}`;
}
let changing = false;
const choose = r => {
  if (r.name === "pack") {  // the language model goes on
    choose.pack ??= state.pack;
    const back = r.value === choose.pack;  // as it was when the window opened: nothing has to be read again (ux-5: settings)
    const there = state.docs.filter(d => d.status === "done").length;
    return post("api/set", { name: r.name, value: r.value }).then(refresh).then(() => { $("pack-state").textContent = back ? "Set back. Nothing has to be read again." : `Changed.${there ? ` It holds for documents that you add from now on; the ${there === 1 ? "one" : there} in the library ${there === 1 ? "stays" : "stay"} as before until read again.` : ""}`; })
      .catch(e => { $("pack-state").textContent = e.message; }).then(settings);
  }
  changing = true; $("set-state").textContent = r.name === "answers" ? r.value === "0" ? "Stopping the language model…" : "Starting the language model…" : "Changing… The language model starts again.";
  post("api/set", { name: r.name, value: r.value }).catch(e => { $("set-state").textContent = e.message; }).finally(() => { changing = false; }).then(refresh).then(settings);
};
function settings() {
  const models = Object.entries(state.chat_models || {});  // every model that has been tested; the one chosen runs
  $("set-model").replaceChildren(make("legend", { textContent: "Language model" }), ...models.map(([id, m]) => make("label", {},
    make("input", { type: "radio", name: "chat model", value: id, onchange: e => choose(e.target) }), ` ${m.name}`, make("small", { className: "measured", textContent: m.measured + (id === state.chat_model && state.lighter
      ? (state.smaller_file
        ? " It runs a smaller version of this model now, which answers a little less well: there was less memory free when it started. Close other large programs and restart the app for the full version."
        : " It runs lighter now, with pictures read at a smaller size: the graphics card had less room free when it started. Close other large programs and restart the app for the full size.") : "") }))));
  for (const r of document.querySelectorAll("#settings input[type=radio]")) r.checked = r.value === (r.name === "ctx" ? state.ctx : r.name === "pack" ? state.pack : r.name === "chat model" ? state.chat_model : state.search_only ? "0" : "1");
  const gb_ = !mac && state.card ? Math.round(state.card / 1024) : 0;  // the labels speak of this computer's card where it is known (linux-1: an 8 GB card was told that Normal is for 10 GB)
  if (gb_) {
    $("ctx-normal").textContent = gb_ < 10 ? `Normal (recommended): as much as your graphics card with ${gb_} GB has room for.` : "Normal (recommended): for a graphics card with 10 GB or more.";
    $("ctx-more").textContent = `More: longer answers to wide questions. Needs a graphics card with 12 GB or more${gb_ < 12 ? `; yours has ${gb_} GB` : ""}.`;
  }
  $("speed").textContent = state.speed ? `On this computer an answer takes about ${lasts(state.speed)}, judged by the last ones.` : "";
  $("set-home").textContent = state.home; $("set-models").textContent = state.models;
  const apart = state.models && state.home && !state.models.startsWith(state.home);  // set up outside the app: it may serve other programs too (ux-4: settings, Astra)
  $("set-apart").textContent = apart ? "(set up outside the app; other programs may use it too)" : "";
  $("apart-note").textContent = apart ? ", except the models folder if another program uses it" : "";
  const w = state.where || {};
  $("move").hidden = !w.can_move; $("move-why").textContent = w.can_move ? "The models take several gigabytes. You can keep them and the library on another drive, for example one with more room." : w.why_not || "";
  fetch("api/where").then(r => r.json()).then(x => { $("set-used").textContent = `(${bytes(x.used)} in all; ${bytes(x.free)} free on that drive)`; }).catch(() => {});
  settings_state();
}
function settings_state() {
  for (const f of ["set-ctx", "set-model"]) $(f).disabled = !!state.search_only;  // they only matter for written answers (ux-3: settings)
  if (changing) return;  // the line says what is being done until it is done (ux-3: "running" right after "Only find the pages")
  $("set-state").textContent = state.problem === "models" ? "The models have not been downloaded yet." : state.problem ? `${state.trouble.why || ""} ${state.trouble.do || ""}`.trim() || "The installation is not complete." : state.search_only ? "Written answers are off: the language model is stopped and its memory is free. Questions find the matching pages." : state.ready.answers ? "The language model is running." : "The language model is starting…";
}
for (const r of document.querySelectorAll("#settings input[type=radio]")) r.onchange = () => choose(r);
async function move(to, pick) {  // choose the folder, say what happens, then move
  $("move-state").textContent = "";
  try {
    const where = await post("api/move", pick ? { pick: true, check: true } : { to, check: true });
    if (!where.chosen) return;
    const used = (await (await fetch("api/where")).json()).used;
    if (!confirm(`Move the library and the models (${bytes(used)}) to ${where.to}?\n\nThe app pauses while they are copied, then goes on from there. The old copy is deleted once the new one has been checked. Your own PDF files stay where they are.`)) return;
    $("move-form").hidden = true;
    await post("api/move", { to: where.to });
    refresh();
  } catch (e) { $("move-state").textContent = e.message.replace(/^ValueError: /, ""); }
}
$("move").onclick = () => state.desktop ? move("", true) : ($("move-form").hidden = false, $("move-to").focus());
$("move-form").onsubmit = e => { e.preventDefault(); if ($("move-to").value.trim()) move($("move-to").value.trim(), false); };
$("move-cancel").onclick = () => { $("move-form").hidden = true; $("move-state").textContent = ""; $("move").focus(); };
$("setup-go").onclick = () => post("api/download", {}).then(refresh); $("setup-stop").onclick = () => post("api/download", { stop: true }).then(refresh);
const tab = name => {
  if (name !== "library" && !$("library").hidden && !coming(true).length) { fresh.clear(); for (const d of state.docs) known.add(d.id); }  // seen: next time the list is in its order
  if (name !== "library" && $("viewer").parentElement === $("library")) {  // a page opened over the library goes back to its place beside the answers
    origin = ""; $("viewer").hidden = true; $("cols").append($("viewer")); closing_text();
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
  said([n && `${n === 1 ? "1 file" : `${n} files`} received: ${n === 1 ? "it is" : "they are"} added unless the library has ${n === 1 ? "it" : "them"} already.`, ...bad].filter(Boolean).join(" "));  // the library's own message says which was there already (ux-3: student)
  refresh();
}
async function pick(folder) {
  if (state.desktop) {
    const r = await post("api/pick", { folder });
    if (r.chosen) { tab("library"); said(r.queued ? `${r.queued} PDF file${r.queued > 1 ? "s" : ""} added to the queue.` : folder ? "There are no new PDF files in that folder." : "Nothing new to add."); }
    refresh();
  }
  else if (folder) {
    $("path-form").hidden = false; $("path").focus();
    $("path-help").textContent = state.platform === "win32" ? "In Explorer, hold Shift, right-click the folder, choose “Copy as path” and paste it here. The path of one PDF file works too."
      : mac ? "In Finder, right-click the folder, hold Option, choose “Copy … as Pathname” and paste it here. The path of one PDF file works too." : "Copy the folder's path in your file manager and paste it here. The path of one PDF file works too.";
  } else $("files").click();
}

$("form").onsubmit = e => { e.preventDefault(); const q = $("q").value.trim(); if (q) { ask(q); } };  // the words stay, so that they can be corrected
$("q").addEventListener("input", asked);
$("stop").onclick = () => { running?.abort(); $("q").focus(); }; $("save").onclick = save;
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
$("path-form").onsubmit = e => {
  e.preventDefault();
  const path = $("path").value.trim().replace(/^(["'])(.*)\1$/, "$2");  // “Copy as path” puts quotes around it
  if (!path) return void $("path").focus();
  post("api/add", { paths: [path], watch: $("watch").checked }).then(r => {
    if (r.not_found.length) { $("path-help").textContent = `Nothing was found at ${path}. Check the path and try again.`; $("path").select(); return; }
    said(r.queued ? `${r.queued} PDF file${r.queued > 1 ? "s" : ""} added to the queue.` : "There are no new PDF files there.");
    $("path-form").hidden = true; $("path").value = ""; $("pick-folder").focus(); refresh();
  }).catch(e => { $("path-help").textContent = e.message; });
};
$("path-cancel").onclick = () => { $("path-form").hidden = true; $("path").value = ""; $("pick-folder").focus(); };
$("filter").oninput = $("which").onchange = library;
$("all").onchange = e => { for (const d of listed().filter(can_pick)) e.target.checked ? picked.add(d.id) : picked.delete(d.id); library(); };
$("mark-read").onclick = () => post("api/read", { ids: [...picked], read: true }).then(refresh); $("mark-unread").onclick = () => post("api/read", { ids: [...picked], read: false }).then(refresh);
$("again").onclick = () => post("api/again", { ids: [...picked] }).then(refresh);
$("smaller").onclick = () => zoomed(1 / 1.2); $("bigger").onclick = () => zoomed(1.2); $("fit-width").onclick = () => zoom_to(1); addEventListener("resize", () => place());
$("open").onclick = () => post("api/open", { doc: shown.doc }).catch(e => { $("viewer-note").textContent = e.message; });
$("copy-page").onclick = async () => {
  const { text } = await (await fetch(`api/text?doc=${shown.doc}&page=${shown.page}`)).json();
  await copy(text);
  $("viewer-note").textContent = "Copied";
};
$("kind").onchange = () => { const q = last || $("q").value.trim(); if (q) { last = q; results_again()?.then?.(() => $("results").scrollIntoView({ block: "start" })); } };  // the list is often below the answer: it comes into view (ux-4: researcher)  // also before anything was searched (ux-2: researcher)
$("remove").onclick = () => {
  const n = picked.size, what = n === 1 ? `“${state.docs.find(d => picked.has(d.id))?.title}”` : `${n} documents`;
  if (confirm(`Remove ${what} from the library? Your PDF files stay where they are. Only the app's own copies of files that you dropped on the window are deleted.`))
    post("api/remove", { ids: [...picked] }).then(() => { picked.clear(); said(`Removed ${what} from the library. To get ${n === 1 ? "it" : "them"} back, add the ${n === 1 ? "file" : "files"} again.${coming().length ? ` ${coming().length === 1 ? "1 file is" : `${coming().length} files are`} still being added.` : ""}`); }).then(refresh);  // the rows don't just vanish (ux-3: bookkeeper)
};
addEventListener("dragenter", e => { e.preventDefault(); $("drop").hidden = false; }); addEventListener("dragover", e => e.preventDefault());
$("drop").ondragleave = () => { $("drop").hidden = true; };
addEventListener("drop", e => { e.preventDefault(); $("drop").hidden = true; upload(e.dataTransfer.files); });
const headed = () => document.documentElement.style.setProperty("--head", `${document.querySelector("header").offsetHeight}px`);
headed(); addEventListener("resize", headed);
refresh(); setInterval(refresh, 2000);
