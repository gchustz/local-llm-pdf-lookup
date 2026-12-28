"use strict";
const $ = id => document.getElementById(id);
const make = (tag, props = {}, ...kids) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e; };
const ways = [...new URLSearchParams(location.search)].filter(([k]) => k === "ticket" || k === "token").map(([k, v]) => ({ [k]: v }));
let pass = { token: "", pictures: "" }, entering = null;
const kept = () => { try { return localStorage.getItem("pdfrag"); } catch { return null; } };
const keep = token => { try { localStorage.setItem("pdfrag", token); } catch { return false; } return kept() === token; };
async function enter() {
  const before = kept();
  for (const way of [...ways, ...(before ? [{ token: before }] : [])]) {
    const r = await fetch("api/session", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(way) });
    if (!r.ok) continue;
    pass = await r.json();
    ways.splice(0, ways.length, { token: pass.token });
    return history.replaceState(history.state, "", keep(pass.token) ? "/" : `/?token=${pass.token}`);
  }
  ways.length = 0;
}
async function call(url, options = {}) {
  try { await (entering ??= enter()); } finally { if (!pass.token) entering = null; }
  const r = await fetch(url, { ...options, headers: { ...options.headers, "X-Pdfrag": pass.token } });
  if (r.status === 403) { pass.token = ""; entering = null; }
  return r;
}
const post = (url, body) => call(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
  .then(async r => { const d = await r.json(); if (!r.ok) throw new Error(d.error?.replace(/^(?:ValueError|ReaderError): /, "") || r.statusText); return d; });
let state = { docs: [], waiting: [], working: {}, tries: [], log: [], folders: [] }, talk = [], running = null, shown = null;
const picked = new Set();
const sum_of = doc => state.docs.find(d => d.id === doc)?.sum || "";
const picture = (doc, page, more = "") => `api/page?doc=${doc}&page=${page}&sum=${sum_of(doc)}&key=${pass.pictures}${more}`;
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
const asking = { q: "" }, asked = () => {
  $("go").hidden = !!running && $("q").value === asking.q;
  const turn = $("turns").firstElementChild;
  const same = !!turn && $("q").value.trim() === turn.querySelector("h2")?.textContent.trim();
  $("ask").classList.toggle("asked", same);
  turn?.classList.toggle("in-box", same && $("q").scrollWidth <= $("q").clientWidth);
};  // (ux-5: first run, big library)
const backed = text => {
  const line = text.split(/(?<=[.!?:]["”)]?(?:\s*\[\d+\])*)\s+(?=["“(]?\p{Lu})/u).filter(s => /\p{L}|\d/u.test(s.replace(/\[\d+\]/g, ""))).at(-1) || "";
  const parts = line.split(/(?:\s*\[\d+\])+/), tail = parts.at(-1).trim() || parts.at(-2) || "", own = tail.trim().split(/\s+/).length > 3 ? tail : parts.join("");
  return short(own.replace(/\s*\([^()]*(?:read from|picture)[^()]*\)/g, "").replace(/[“”"]/g, "").replace(/^[\s.,;:]+|[\s.,;:]+$/g, "").replace(/\s+/g, " "), 110);
};
const source = c => `${c.title}${c.dated ? ` (${day(c.dated)})` : ""}, p. ${c.page}`;
function inline(text, cites, into) {
  for (const part of text.split(/(\*\*[^*]+\*\*|\s*\[\d+\](?:\s*\[\d+\])*[.,;:]?)/)) {
    if (/^\*\*/.test(part)) inline(part.slice(2, -2), cites, into.appendChild(make("strong")));
    else if (/^\s*\[\d+\]/.test(part)) {
      const keep = make("span", { className: "keep" }), end = /[.,;:]$/.exec(part);  // a marker stays with the word before it and the stop after it, one space apart (ux-10: collector, nurse, tenant)
      const backs = backed(into.textContent);
      for (const [, n] of part.matchAll(/\[(\d+)\]/g)) {
      const c = cites[n], mark = cites.marks?.[cites.next++];
      if (c) keep.append(make("button", { className: "cite", textContent: `[${n}]`, title: source(c), ariaLabel: `source ${n}${backs ? ` for “${short(backs, 70)}”` : ""}`, onclick: e => { view(c.doc, c.page, { ...mark, best: c.box, cited: true }); to_viewer(); e.target.setAttribute("aria-current", "true"); } }));
      else keep.append(make("span", { className: "cite", textContent: `[${n}]` }));
      }
      if (end) keep.append(end[0]);
      const tail = into.lastChild?.nodeType === 3 && /\S{1,24}$/.exec(into.lastChild.data.trimEnd());
      if (tail) { into.lastChild.data = into.lastChild.data.trimEnd().slice(0, tail.index); keep.prepend(`${tail[0]}${/^\s/.test(part) ? "\u00a0" : ""}`); into.append(keep); continue; }
      into.append(/^\s/.test(part) && into.childNodes.length ? "\u00a0" : "", keep);
    } else into.append(part);
  }
  return into;
}
const other_named = (line, doc) => {  // a line that opens with another document's name than the one it cites gets no label of the cited one (ux-5: tenant, all three)
  const plain = t => t.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim(), head = plain(line), opens = state.docs.filter(d => d.title.length > 5 && head.startsWith(plain(d.title).slice(0, 60)));
  return opens.length > 0 && !opens.some(d => d.id === doc);
};
const named_old = line => {  // while the answer is being written no source is known yet, but a line that opens with an outdated document's name is labelled at once (ux-6, technician: the old torque stood there unlabelled for a moment)
  const plain = t => t.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim(), head = `${plain(line)} `;
  const d = state.docs.filter(d => d.title.length > 5 && head.startsWith(`${plain(d.title)} `)).sort((a, b) => b.title.length - a.title.length)[0];
  return d && aged(d.id);
};
function untitled(line, cites) {  // a bullet that opens with its document's whole name and date, which the list below has again (ux-8: ten tasks): the short name is enough, and none when the line before it or the answer itself is from that document
  const d = state.docs.filter(d => d.title.length > 5 && line.replace(/^["“]/, "").toLowerCase().startsWith(d.title.toLowerCase())).sort((a, b) => b.title.length - a.title.length)[0];
  const nums = [...line.matchAll(/\[(\d+)/g)].map(m => cites[m[1]]?.doc).filter(x => x !== undefined);
  if (!d || nums.length && !nums.includes(d.id)) return [line, null];  // the name of another document than the cited one stays (ux-5: tenant)
  const rest = line.replace(/^["“]/, "").slice(d.title.length), m = /^["”]?\s*(?:\([^()]{4,40}\))?(?:,?\s*(?:p\.|pages?)\s*[\d–,\s-]+)?\s*:\s+(?=\S)/.exec(rest);
  if (!m) return [line, null];
  const text = rest.slice(m[0].length), name = short(d.title.split(/:\s|\s[–—-]\s/)[0], 110);
  return [text[0].toUpperCase() + text.slice(1), d.id, name];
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
      let held_by = null, group = null;
      if (list.tagName === "OL") list.start = parseInt(line.trim(), 10);
      for (; i < lines.length && /^\s*([-*•]|\d+[.)])\s/.test(lines[i]); i++) {
        const bare_ = lines[i].replace(/^\s*([-*•]|\d+[.)])\s+/, ""), [said_, doc_, name_] = also ? untitled(bare_, cites) : [bare_, null];
        const same = doc_ !== null && doc_ === held_by, told_ = inline(said_, cites, make(same ? "li" : "span")), li = same ? told_ : list.appendChild(make("li"));
        if (same && !group) {
          const item = list.lastElementChild, only = item.lastElementChild, first = make("li");
          first.append(...only.childNodes);
          only.replaceWith(group = make("ul", {}, first));
        }
        if (same) group.append(told_); else { li.append(...(name_ ? [`${name_}: `] : []), told_); held_by = doc_; group = null; }
        const old = also && [...lines[i].matchAll(/\[(\d+)/g)].filter(m => cites[m[1]] && !other_named(lines[i], cites[m[1]].doc)).map(m => aged(cites[m[1]].doc)).find(Boolean) || also && !/\[\d/.test(Object.keys(cites).length ? lines[i] : "") && named_old(lines[i]);
        if (old && !same) li.prepend(make("span", { className: "aged-tag", title: `${old[0]}${old[1].title}`, textContent: old[0].startsWith("Older edition") ? "Older edition: " : "Older version: " }));  // it says where the line comes from, not that it holds a value (ux-4: technician)  // ux-1: technician's 115 N·m stood unlabelled
      }
      into.append(list);
    } else if (ALSO.test(line)) { also = true; into.append(make("h3", { className: "also", textContent: "Also in your documents" })); i++; }  // the second part: other sources, one line each
    else { into.append(inline(line.replace(/^#+\s*/, ""), cites, make("p"))); i++; }
  }
}

let seek = 0;
const offers = () => { $("read-filter").hidden = !state.docs.some(d => !d.read) && !state.waiting.some(f => f.read === false) || !$("also-out").checked && !!document.querySelector("#turns .left-warn:not(.unsearched) button, #results .left-warn button"); };
function seeking(q) {  // the pages of the last question must not pass for the answer to this one; a quick search replaces them at once
  const box = $("results");
  clearTimeout(seek); box.classList.add("waits");
  seek = setTimeout(() => {
    const head = make("h2", { textContent: `Searching for “${q}”…` });
    box.classList.add("stale"); box.querySelector("h2") ? box.querySelector("h2").replaceWith(head) : box.prepend(head);
  }, 150);
}
let begun = false;  // something was asked in this conversation
const links_back = () => $("options").append($("save"), $("fresh"));  // out of the answer that is put away
const refers = (q, before) => {
  if (!before || q === before) return false;
  const own_words = new Set((q.toLowerCase().match(/[\p{L}\p{N}]{2,}/gu) || [])), theirs = (before.toLowerCase().match(/[\p{L}\p{N}]{2,}/gu) || []).filter(w => !FILLER.has(w));
  if (theirs.length >= 3 && theirs.every(w => own_words.has(w))) return false;
  if (/^\s*(?:and|but|or|so|also|what about|how about)\b/i.test(q) || /\b(?:it|its|they|them|their|those|these|ones?|same|also|too|instead|else|another|he|she|his|her|him)\b/i.test(q)) return true;
  const at = wanted(before), own = (q.match(/[\p{L}\p{N}]{2,}/gu) || []).filter(w => !FILLER.has(w.toLowerCase())).length, shared = found(q, at);
  return shared >= 2 || shared === 1 && own <= 2;
};
async function ask(q, again = false, alone = false) {  // again: the same question once more, so the answer may be worded differently
  links_back();
  const linked = !alone && (again ? !!earlier_q : refers(q, talk.at(-1)?.[0] || ""));
  if (q !== last || alone) earlier_q = linked ? talk.at(-1)[0] : "";
  begun = true; $("hint").hidden = $("examples").hidden = true;  // the examples stayed for a moment, and the list jumped when they went (ux-10: eleven tasks)
  if (running) { running.superseded = true; running.abort(); }
  for (const d of state.docs) if (d.status === "failed") told_bad.add(d.id);
  tell(problems());
  seeking(q);
  origin = "";
  if (!$("viewer").hidden && $("viewer").parentElement === $("cols")) { $("viewer").hidden = true; if (history.state === "page") history.replaceState(null, ""); }  // the old answer's page goes with it (ux-2: technician)
  const stop = running = new AbortController(), put_by = () => {
    $("earlier").prepend(...[...$("turns").children].filter(e => !e.dataset.void)); $("past").hidden = !$("earlier").children.length;
    $("past-title").textContent = `Earlier in this conversation (${$("earlier").children.length})`;
  }, over = () => {
    if (running === stop) { running = null; no_longer(); $("stop").hidden = true; $("fresh").hidden = false; $("save").hidden = !saved.length; asked(); }
  };
  if (!state.ready.answers) await refresh().catch(() => {});  // the window's state may be a moment old, as right after it opened (ux-2 recording: technician)
  if (!state.ready.answers && state.loading && !state.search_only && !stop.signal.aborted) {  // the model is being loaded: wait for it in view rather than answer with pages only
    const wait = make("p", { className: "step", role: "status" }), began = Date.now();
    put_by();
    const item = make("li", {}, make("h2", { textContent: q }), wait);
    item.dataset.void = "1";
    $("turns").replaceChildren(item);
    $("stop").hidden = false; asking.q = $("q").value; asked();
    for (let k = 0; k < 90 && !state.ready.answers && state.loading && !state.search_only && !stop.signal.aborted; k++) {
      wait.textContent = `Starting the language model… ${Math.round((Date.now() - began) / 1000)} s`;
      await new Promise(r => { setTimeout(r, 2000); stop.signal.onabort = r; });
      if (!stop.signal.aborted) await refresh().catch(() => {});
    }
    if (stop.signal.aborted) wait.textContent = "Stopped.";
  }
  if (stop.signal.aborted) return over();
  if (!state.ready.answers) {  // no language model (yet): the matching pages are the answer, and the window says why (ux-2 recording: cook asked while it restarted)
    $("turns").replaceChildren(...(state.problem ? [] : [make("li", {}, make("p", { className: "step", role: "status" }, ...(state.search_only
      ? ["Written answers are turned off in Settings, so here are the matching pages. ", make("button", { className: "link", textContent: "Turn written answers on", onclick: () => { choose({ name: "answers", value: "1" }); } })]
      : ["The language model is still starting, so here are the matching pages. Ask again in a moment for a written answer."])))]));
    if (running === stop) running = null;
    $("stop").hidden = true; asked();
    const land = landing();
    return search_(q).then(r => land(r, q)).catch(e => { $("results").textContent = e.message; });
  }
  const all = $("also-out").checked;
  const body = make("div", { className: "answer" }), step = make("p", { className: "step working", textContent: "Searching…" });  // moves while it waits (ux-4: a still line for 12 s looked stuck)
  const after_ = !again && linked ? talk.at(-1)[0] : "";
  const item = make("li", {}, make("h2", { textContent: q }), ...(after_ ? [make("p", { className: "step follow" }, `Asked as a follow-up to “${short(after_, 90)}”. `, make("button", { type: "button", className: "link", textContent: "Ask it on its own", onclick: () => ask(q, false, true) }))] : []), body, step), old = make("p", { className: "step old", textContent: "The answer from before:" });
  const anew = () => { if (old.isConnected) { old.remove(); body.after(step); } };
  item.dataset.pending = JSON.stringify(coming());
  const was_ = again && $("turns").querySelector(".answer");
  if (was_ && q === last) { body.append(...was_.cloneNode(true).childNodes); body.classList.add("was"); for (const b of body.querySelectorAll("button")) b.disabled = true; body.before(step, old); }  // (ux-9, ux-10: researcher)
  const out_n = state.docs.filter(d => d.status === "done" && !d.read).length;
  if (!all && out_n) item.dataset.out = `${out_n === 1 ? "1 document" : `${out_n} documents`} marked “Left out” not used`;  // what could not be searched yet: the answer says so (ux-3: bookkeeper took a flat denial as final)
  for (const l of state.log) if (l.good === "answers") gone.add(l.at);  // used by now
  $("save").hidden = $("fresh").hidden = true;  // while an answer is on its way there is Stop
  put_by();  // the answer to this question leads, the ones before it follow below
  $("turns").replaceChildren(item); scrollTo(0, 0); $("left").scrollTop = 0; $("said").textContent = `Looking for the answer… ${state.speed ? usually() : ""}`.trim();
  $("stop").hidden = false; asking.q = $("q").value; asked();
  let text = "", finished = false;
  if (state.speed) step.dataset.usual = usually();
  const began = Date.now(), ticking = setInterval(() => { if (step.dataset.usual && Date.now() - began > 1000 * rounded_up(state.speed)) step.dataset.usual = "This one takes longer than usual."; if (step.dataset.say && step.textContent) step.textContent = `${step.dataset.say}… ${Math.round((Date.now() - began) / 1000)} s`; }, 1000);
  const land = landing();
  let landed = false;
  const reading_ = () => !landed ? "Reading the pages" : shown_pages ? "Reading the matching pages" : far_shown ? "Reading the pages closest in meaning" : "Reading the closest pages";
  used = { q: "", pages: [] };
  try {
    find_({ q, all, pictures: !!$("kind").value, before: earlier_q }).then(r => { land(r, q); landed = true; if (running === stop && !text) $("said").textContent = `${$("results").querySelector("h2")?.textContent || ""}. Reading them now.`; if (/^(?:Searching|Reading the pages…)/.test(step.textContent)) step.textContent = `${reading_()}…`; }).catch(e => { $("results").textContent = e.message; });
    const r = await call("api/ask", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ q, all, history: linked ? talk.slice(-3) : [], ...(again ? { again } : {}) }), signal: stop.signal });
    if (!r.ok) throw new Error((await r.json()).error);
    const reader = r.body.pipeThrough(new TextDecoderStream()).getReader();
    for (let buffer = ""; ;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += value;
      const events = buffer.split("\n\n");
      buffer = events.pop();
      for (const e of events.map(x => JSON.parse(x.slice(6)))) {
        if (e.returning) { step.dataset.say = "The language model made room for reading a new scan. Getting it back takes about 10 seconds"; step.textContent = `${step.dataset.say}…`; }
        if (e.hits || e.searches) delete step.dataset.say;
        if (e.searches) step.textContent = "Reading the pages…";
        if (Math.round(100 * e.read) > 0) step.textContent = `${reading_()}: ${Math.round(100 * e.read)}% done.`;
        if (e.reading) step.textContent = "Going through the whole document…";
        if (e.thinking) step.dataset.say = e.notes ? `Noting what each document says: ${e.notes} ${e.notes === 1 ? "line" : "lines"} so far` : "Noting what each document says";
        if (e.checking) step.dataset.say = "Checking the answer against the pages";
        if (e.thinking || e.checking) step.textContent = `${step.dataset.say}… ${Math.round((Date.now() - began) / 1000)} s`;
        if (e.evidence) {
          const pages = new Set(e.evidence.map(x => x[0])).size;
          step.textContent = !pages ? "Writing the answer…" : `${reading_()}…`;  // no count: the list may not be there yet (ux-4: researcher, tenant)
        }
        if (e.text) { text += e.text; delete step.dataset.say; step.textContent = "Writing the answer…"; anew(); body.classList.remove("was"); render(counted_up(text).replace(/\n\s*[-*•]\s*(?:["“][^"”\n]*)?$/, ""), {}, body); }  // a bullet that has only begun is not shown: it stood there as a lone quotation mark (ux-11: technician)
        if (e.error) throw new Error(e.error);
        if (e.done) { anew(); finished = true; finish(q, e.done, body, item); $("said").textContent = spoken(body); }
      }
    }
    step.textContent = finished ? "" : "The answer stopped early.";
  } catch (e) {
    step.textContent = e.name !== "AbortError" ? `No answer: ${e.message}` : stop.superseded ? "Not answered: you asked something else before it was done." : "Stopped.";
    anew();
    if (body.classList.contains("was")) { body.classList.remove("was"); body.replaceChildren(); }
    const before = $("earlier").firstElementChild;
    if (e.name === "AbortError" && !stop.superseded && !text && before && before !== item && before.querySelector("h2")?.textContent === q && item.isConnected) {  // (ux-4: a question cut off by the next one was taken for a repeat and left out of the saved file)  // "ask again", then stop: the first answer comes back (ux-3: researcher lost it under "Stopped.")
      before.querySelector(".restored")?.remove();
      before.querySelector("h2").after(make("p", { className: "step restored", role: "status", textContent: "Stopped. This is the answer from before." }));  // (ux-4: researcher saw no sign of the stop)
      const row = before.querySelector(".acts"), hint = row?.querySelector(".step");
      if (hint) hint.before($("save"), $("fresh")); else row?.append($("save"), $("fresh"));
      item.replaceWith(before); $("past").hidden = !$("earlier").children.length;
      $("past-title").textContent = `Earlier in this conversation (${$("earlier").children.length})`;
    } else if (!finished && !text && e.name === "AbortError") {  // the window counted it under "Earlier", the saved file had nothing of it (ux-10: student)
      item.dataset.void = "1"; if ($("earlier").contains(item)) { item.remove(); $("past").hidden = !$("earlier").children.length; $("past-title").textContent = `Earlier in this conversation (${$("earlier").children.length})`; }
    } else if (!finished && (text || e.name !== "AbortError")) { saved.push(`## ${q}\n\n${text ? `${text}\n\n` : ""}(${step.textContent})\n`); $("save").hidden = false; }
  }
  clearInterval(ticking); delete step.dataset.usual; step.classList.remove("working");
  over();
}
const counted_up = text => { const order = []; return text.replace(/\[(\d+)\]/g, (_, n) => { if (!order.includes(n)) order.push(n); return `[${order.indexOf(n) + 1}]`; }); };  // as the finished answer counts them: [8] became [1] under the reader's eyes (ux-10: technician)
const told = (marks, n, c) => {  // in the list of sources a page stands for all that the answer took from it
  const all = (marks || []).filter(m => m.n === +n);
  return { parts: [...new Set(all.flatMap(m => m.parts))], keys: [...new Set(all.flatMap(m => m.keys || []))], boxes: all.flatMap(m => m.boxes), best: c.box, cited: true };
};
function ready_note(note) {  // "ask again" once what was missing can be searched
  const left = JSON.parse(note.dataset.pending).filter(f => coming().includes(f));
  if (note.dataset.ready === String(!left.length)) return;
  note.dataset.ready = String(!left.length);
  const again_with = `Ask again with ${JSON.parse(note.dataset.pending).length === 1 ? "it" : "them"}`;
  const bad = JSON.parse(note.dataset.pending).filter(f => state.docs.some(d => d.file === f && d.status === "failed")), good_ = JSON.parse(note.dataset.pending).filter(f => !bad.includes(f));
  if (!left.length && bad.length) {  // each file with what became of it (ux-5: bookkeeper)
    note.replaceChildren(`${sentence(`${both(bad)} could not be read`)} `, ...(good_.length ? [`${both(good_)} can be searched now. `, make("button", { className: "link offer", textContent: again_with, onclick: () => ask(note.dataset.q) })] : []));
    return;
  }
  note.replaceChildren(`${note.dataset.text} `, ...(left.length ? [`${JSON.parse(note.dataset.pending).length === 1 ? "It is" : "Some are"} still being added; ask again when that is done.`] : [`It can be searched now. `, make("button", { className: "link offer", textContent: again_with, onclick: () => ask(note.dataset.q) })]));
}
const sized = (box, img) => {  // it keeps the room that the picture will take, so nothing below it moves (ux-7: big library)
  const [x0, y0, x1, y1] = String(box).split(",").map(Number), w = x1 - x0, h = y1 - y0;
  if (w > 0 && h > 0) { img.style.width = `${Math.round(w * Math.min(420 / w, 200 / h))}px`; img.style.height = "auto"; img.style.aspectRatio = `${w} / ${h}`; }
  return img;
};
const DENIES = /\b(?:do|does) not (?:state|say|specify|show|mention|give)\b|\bdon['’]t say\b/i;
function finish(q, done, body, item) {
  render(done.text, { ...done.citations, marks: done.marks, next: 0 }, body);
  const list = make("ul", { className: "sources" });
  for (const [n, c] of Object.entries(done.citations)) {  // each with the passage itself, so that the answer can be checked at a glance
    const go = () => { view(c.doc, c.page, told(done.marks, n, c)); to_viewer(); };
    list.append(make("li", {}, make("button", { className: "link", textContent: `[${n}] ${source(c).replace(/ (\d+)$/, "\u00a0$1")}`, onclick: go }), ...old_note(c.doc),
      ...((c.pictures || []).length && !(c.quotes || []).length ? [make("small", { className: "aged", textContent: "Read from the picture by the app: check it on the page." })] : []),  // ux-2: collector
      ...(c.scan && (c.quotes || []).length ? [make("small", { className: "step", textContent: "Read from a scan by the app: single letters or digits can be wrong." })] : []),
      ...(c.quotes || []).map(x => make("q", { textContent: x.replace(/\bField: ([^;]{1,60}); Value or effect: /g, "$1: ") })),  // a table row as the table says it (ux-3: game master)
      ...(c.pictures || []).map(b => make("button", { className: "cut", title: `Open ${source(c)}`, onclick: go }, sized(b, make("img", { src: picture(c.doc, c.page, `&box=${b}`), loading: "eager", alt: `Picture on page ${c.page}`, className: "waits", onload: e => e.target.classList.remove("waits") }))))));
  }
  used = { q, text: done.text, cites: done.citations, marks: done.marks, pages: done.denied ? [] : Object.entries(done.citations).filter(([, c], k, all) => all.findIndex(([, o]) => o.doc === c.doc && o.page === c.page) === k).map(([n, c]) => ({ n, c })) };
  lift();
  const denied = done.denied;  // nothing in it is stated from a source (plain.denied)
  if (denied) { closest_for = q; closest_pages = done.closest || []; closest_named = last === q && !done.searched && closest_pages.length > 0 && calm_($("results")); if (last === q) none_answers(); }
  const pending = JSON.parse(item.dataset.pending || "[]"), one = pending.length === 1;
  const unsearched = pending.length ? `${one ? pending[0] : both(pending.slice(0, 3)) + (pending.length > 3 ? ` and ${pending.length - 3} more` : "")} ${one ? "was" : "were"} still being added when you asked, so this answer does not use ${one ? "it" : "them"}.` : "";
  if (unsearched) {  // above the answer, where a flat "not in your documents" can't be read without it (ux-3: bookkeeper)
    const note = make("p", { className: "left-warn unsearched", role: "note" });
    note.dataset.pending = JSON.stringify(pending); note.dataset.q = q; note.dataset.text = unsearched;
    if (denied) item.querySelector("h2").after(note); else body.after(note); ready_note(note);
  }
  if (done.left_out_docs) item.append(make("p", { className: "step scope", textContent: `${done.searched_docs} ${done.searched_docs === 1 ? "document was" : "documents were"} searched; ${done.left_out_docs} ${done.left_out_docs === 1 ? "is" : "are"} left out of answers.` }));  // what "your documents don't say this" rests on (ux-7: student)
  if (denied) for (const c of done.closest || []) c.listed = Object.values(done.citations).some(o => o.doc === c.doc && o.page === c.page);
  if (list.children.length) item.append(make("h3", { textContent: denied ? "Pages named in this answer" : "What the documents say" }), list);
  if ((done.closest || []).length) {  // a denial: where to look next, beside the answer and not in it
    const by_doc = new Map(); for (const c of done.closest) if (!c.listed) by_doc.set(c.doc, [...(by_doc.get(c.doc) || []), c]);  // one line per document, its pages after it (ux-4: bookkeeper saw one long title three times, each with another date)
    const go = c => () => { view(c.doc, c.page, { best: c.box, closest: true }); to_viewer(); };
    const looks = done.searched ? [...(last === q ? seen_pictures : []), ...done.closest.filter(c => c.picture)].filter((c, k, all) => all.findIndex(o => o.doc === c.doc && o.page === c.page) === k).map(c => ({ ...c, shows: c.shows || shown_as.get(`${c.doc}-${c.page}`) || "" })).map((c, k, all) => ({ ...c, fits: suits(c, all, wanted(q)) + (done.closest.some(o => o.picture && o.doc === c.doc && o.page === c.page) ? 1 : 0) })).sort((a, b) => b.fits - a.fits).slice(0, 4) : [];  // those whose description names more of what was asked come first (ux-8: cook, collector)
     // first the pictures that the search itself put in the list (ux-6: collector, all three: the lighthouse scene was in it and not offered)
    if (looks.length) {  // only descriptions of the pictures were searched: that comes first, and the pictures to look at (ux-5: collector, all three)
      const finding = !!body.querySelector(".cite"), lead_ = make("p", {}, make("strong", { textContent: finding || [...body.querySelectorAll("p")].some(p => DENIES.test(p.textContent)) ? "These pictures may show it:" : "No text in your documents says this. These pictures may show it:" }));
      const says = [...body.querySelectorAll("p")].find(p => DENIES.test(p.textContent));
      for (const p of body.querySelectorAll("p")) if (/^your documents (?:don['’]t|do not) say this\.?$/i.test(p.textContent.trim())) p.remove();  // said once (ux-8: cook, collector, all three)
      if (finding) body.append(lead_); else if (says?.isConnected) says.after(lead_); else body.prepend(lead_);
      const scope_ = item.querySelector(".scope"), how = make("p", { className: "step scope", textContent: `${done.searched}${scope_ ? ` ${scope_.textContent}` : ""}` }); scope_?.remove();
      const at_ = lead_;
      at_.after(make("ul", { className: "sources look" }, ...looks.map(c => make("li", {}, make("button", { className: "look-at", ariaLabel: `Look at ${source(c)}${c.shows ? `. The app’s description: ${fits_(c.shows, q)}` : ""}`, onclick: go(c) },
        make("img", { src: picture(c.doc, c.page, `${cut(c.box)}&small=1`), alt: "", className: "waits", onload: e => e.target.classList.remove("waits"), onerror: e => { e.target.onerror = null; e.target.src = picture(c.doc, c.page, "&small=1"); } }), make("span", { textContent: source(c).replace(/ (\d+)$/, "\u00a0$1") }), ...(c.shows ? [make("small", { textContent: fits_(c.shows, q) })] : []))))), how);  // the pictures first, then the rest (ux-10: collector, historian)
    } else if (last !== q || in_list(done.closest)) item.append(...(done.searched ? [make("p", { className: "step", textContent: done.searched })] : []));
    else item.append(make("h3", { textContent: "Pages checked (they don't answer it)" }), make("ul", { className: "sources checked" }, ...[...by_doc.values()].map(cs => cs.length === 1
      ? make("li", {}, make("button", { className: "link", textContent: source(cs[0]), onclick: go(cs[0]) }), ...old_note(cs[0].doc))
      : make("li", {}, `${cs[0].title}: `, ...cs.flatMap((c, i) => [...(i ? [", "] : []), make("button", { className: "link", textContent: `p. ${c.page}`, ariaLabel: `${cs[0].title}, page ${c.page}`, onclick: go(c) })]), ...old_note(cs[0].doc)))), ...(done.searched ? [make("p", { className: "step", textContent: done.searched })] : []));
  }
  const sources = Object.entries(done.citations).map(([n, c]) => `[${n}] ${source(c)}`), sources_head = denied ? "Closest pages (they don't answer this)" : "Sources";
  const take = make("button", { className: "link", textContent: sources.length ? "Copy with sources" : "Copy", onclick: async () => {
    await copy(`${done.text}\n\n${done.searched ? `${done.searched}\n\n` : ""}${sources.length ? `${sources_head}:\n` : ""}${sources.join("\n")}`.trim());
    take.style.minWidth = `${take.offsetWidth}px`; take.textContent = sources.length ? "✓ Copied with sources" : "✓ Copied";  // the row keeps its place (ux-10: technician)
    setTimeout(() => { take.textContent = sources.length ? "Copy with sources" : "Copy"; }, 1500);
  } });
  const acts = make("p", { className: "acts" }, take, make("button", { className: "link again", textContent: "Ask again", title: "Writes a new answer to the same question", onclick: () => ask(q, true) }));
  if ($("turns").contains(item)) acts.append($("save"), $("fresh"));  // after the answer: before it they were two more Tabs on the way to the first source, and a row above the answer (ux-8: nurse, keyboard, first run)
  item.append(acts);
  talk.push([q, done.text]);
  following();
  const searched_ = done.left_out_docs ? `\n${(item.querySelector(".scope")?.textContent || "").replace(done.searched || "", "").trim()}\n` : "", near = (done.closest || []).map(source);  // as on the screen (ux-8: student, all three)
  const scope = item.dataset.out ? `\n(${item.dataset.out})\n` : "";  // the saved file says what the answer left out on purpose (ux-4: student)
  saved.push(`## ${q}\n\n${done.text}\n${searched_}${done.searched ? `\n${done.searched}\n` : ""}${near.length ? `\nPages checked (they don't answer it):\n${near.map(s => `- ${s}`).join("\n")}\n` : ""}${scope}${unsearched ? `\n${unsearched}\n` : ""}${sources.length ? `\n${sources_head}:\n${sources.map(s => `- ${s}`).join("\n")}\n` : ""}`);
  $("save").hidden = false;
  ahead(done);
}
function following() {
  const on = talk.length > 0, acts = document.querySelector("#turns .acts");
  for (const e of document.querySelectorAll("p.follow")) e.remove();
  $("q").placeholder = on ? "Ask a new question or a follow-up" : "Ask a question, or type words to find";
  if (on && closest_for !== talk.at(-1)[0]) acts?.after(make("p", { className: "step follow", textContent: "Your next question can refer back to this one, for example with “it” or “the same”." }));
}
const spoken = body => {  // the short answer itself, then where the rest is (ux-6: screen reader, Astra and Opus: only "the answer is ready" was said)
  const p = body.querySelector("p, li")?.cloneNode(true);
  for (const c of p?.querySelectorAll(".cite") || []) c.remove();
  const text = p?.textContent.replace(/\s+([.,;:])/g, "$1").replace(/\s+/g, " ").trim();
  return text ? `Answer: ${short(text, 400)} ${body.querySelector(".cite") ? `From ${body.querySelector(".cite").title}. The down arrow in the question box goes to the first source, and from there to the matching pages.` : ""}`.trim() : "The answer is ready, below the question.";
};
const saved = [];
const today_ = () => { const d = new Date(); return [d.getFullYear(), d.getMonth() + 1, d.getDate()].map(n => String(n).padStart(2, "0")).join("-"); };
async function save() {
  const text = `# Questions to my library, ${day(today_())}, ${clock(Date.now() / 1000)}\n\n${saved.join("\n")}`, name = `answers-${today_()}.md`;
  if (state.desktop) return void post("api/save", { name, text }).catch(e => { $("busy").textContent = e.message; });
  const a = make("a", { href: URL.createObjectURL(new Blob([text], { type: "text/markdown" })), download: name });
  a.click();
  URL.revokeObjectURL(a.href);
}

// --- matching pages
function wanted(q) {  // finds the words of the question, whole and with the usual endings
  const codes = (q.toLowerCase().match(/[\p{L}\p{N}]+(?:[-\/][\p{L}\p{N}]+)+/gu) || []).filter(c => /\d/.test(c) && /\p{L}/u.test(c));  // F-2291 is one word, not "2291" (ux-10: bookkeeper, all three)
  const rest = codes.reduce((t, c) => t.replace(c, " "), q.toLowerCase());
  const words = [...codes.map(c => c.replace(/[-\/]/g, "[-\\/ ]?")), ...[...new Set(rest.match(/[\p{L}\p{N}]{2,}/gu) || [])].filter(w => !FILLER.has(w)).map(stem)];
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
const FILLER = new Set("a an and any are as at be been by can could did do does for from get had has have how i if in into is it its me my no not of on or our should so than that the their them then there these they this to was we were what when where which who why will with would you your before after give gives given much many more most other others also only very just about between during while again each every some per up put down off out new old one ones first find finds found show shows tell tells say says come coming mg ml kg mm cm".split(" "));  // the second line of words: marked, they made the wrong pages look right (ux-6: tenant)
function aged(doc) {  // [what to say about an old edition or a document that was changed later, the newer document]
  const [by, whole] = state.docs.find(d => d.id === doc)?.newer || [], newer = state.docs.find(d => d.id === by);
  return newer ? [whole ? "Older edition, replaced by " : "Older in parts, changed by ", newer] : null;
}
const old_note = doc => { const a = aged(doc); return a ? [make("small", { className: "aged", title: a[0] + a[1].title, textContent: a[0] + a[1].title })] : []; };
const short = (text, n) => text.length <= n ? text : `${text.slice(0, n).replace(/\s+\S*$/, "").replace(/[\s.,;:]+$/, "")}…`;
const whole_ = (text, n) => {
  if (text.length <= n) return text;
  const ends = [...text.slice(0, n + 1).matchAll(/[.!?]["”]?(?=\s)/g)].map(m => m.index + m[0].length).filter(k => k > n * 0.4);
  return ends.length ? text.slice(0, ends.at(-1)) : short(text, n);
};
const bullet = /^\s*(?:[-*•–]|\d+[.)])\s/;
const found = (text, at) => at ? new Set([...text.matchAll(at)].map(m => m.slice(1).findIndex(Boolean))).size : 0;  // how many of the words are in it
const plainly = s => s.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();
const cells = l => l.trim().replace(/^\||\|$/g, "").split("|").map(c => c.trim());
function from_table(lines, at) {  // what a table says to the words of the question, or "": the rows of a list of values, or of one row the columns that were asked for (ux-9: game master, nurse)
  const top = lines.findIndex(l => l.trim().startsWith("|")), rows = top < 0 ? [] : lines.slice(top).filter(l => l.trim().startsWith("|") && !/^[|\s:-]+$/.test(l)).map(cells);
  if (!at || rows.length < 3) return "";
  const [head, ...body] = rows, name = which_([...lines.slice(0, top), head[0]].join(" "), at), fresh_ = s => [...which_(s, at)].filter(w => !name.has(w));
  if (rows.every(c => c.length === 2)) {  // a name and its value in each row
    const got = new Set(), take = body.filter(c => c[1]).filter(c => { const w = fresh_(c[0]).filter(x => !got.has(x)); w.forEach(x => got.add(x)); return w.length; });
    if (got.size < 2) return "";
    let out = "", short_ = false;
    for (const [a, b] of take) { const one = `${a}: ${b}`, small = one.length < 45; out += `${!out ? "" : small && short_ ? " · " : "\n"}${one}`; short_ = small; }
    return out;
  }
  const cols = head.map((h, k) => k && which_(h, at).size ? k : 0).filter(Boolean), best = body.map(c => fresh_(c[0]).length), k = best.indexOf(Math.max(...best));
  if (head.length < 3 || !cols.length || cols.length > 3 || !best[k] || best.filter(x => x === best[k]).length > 1 || cols.some(c => !body[k][c] || head[c].length > 50)) return "";  // only where one row is meant
  return `${body[k][0]}\n${cols.map(c => `${head[c]}: ${body[k][c]}`).join(" · ")}`;
}
function extract(lines, at, n) {  // the part of a passage that has the words, each point of a list on a line of its own
  const table = from_table(lines, at);
  if (table) return short(table, n);
  const row = l => l?.trim().startsWith("|"), empty = l => /^[|\s:-]+$/.test(l);
  lines = lines.filter((l, k) => !empty(l) || row(l) && k && row(lines[k - 1]));  // the rule under a table's head stays until the head is known
  const seen = k => { let room = 3, out = ""; for (const l of lines.slice(k)) { if (empty(l)) continue; const own = bullet.test(l) || row(l) || !out; if (own && room < 1) break; out += `${l} `; room -= own ? Math.ceil(l.length / 95) : l.length / 95; if (room <= 0) break; } return out.slice(0, n); };  // what the three lines of the card show (ux-8: settings, an excerpt whose word stood below them)
  let from = 0, most = found(seen(0), at);
  for (let k = 1; at && k < lines.length; k++) { const has = lines[k].match(at) ? found(seen(k), at) : 0; if (has > most) { most = has; from = k; } }  // from the line after which most of the words follow (ux-7: an excerpt without one marked word)
  let head = "";
  if (at && row(lines[from])) {  // in a table the row that has most of the words, under the table's head (ux-7: it began with another row)
    let top = from; while (top && row(lines[top - 1])) top--;
    let end = from; while (row(lines[end + 1])) end++;
    const ruled = end > top + 1 && empty(lines[top + 1]), first = ruled ? top + 2 : top, above = ruled ? lines[top] : "";
    const adds = l => found(`${above} ${l}`, at) - found(above, at);  // the head is shown anyway: what a row has beyond it counts
    let best = first; for (let k = first; k <= end; k++) if (!empty(lines[k]) && adds(lines[k]) > adds(lines[best])) best = k;
    if (best > first && adds(lines[best])) { from = best; if (ruled && above.length < 110) head = above; }
  }
  const parts = [...(head ? [head] : []), ...lines.slice(from)].filter(l => !empty(l));
  const text = parts.map((l, k) => (!k ? "" : bullet.test(l) || row(l) || row(parts[k - 1]) ? "\n" : parts[k - 1].trim().length < 45 && !/[.,;:!?]$/.test(parts[k - 1].trim()) && /^\s*[\p{Lu}\d]/u.test(l) ? " · " : " ")
    + l.trim().replace(/^\||\|$/g, "").replace(/\s*\|\s*/g, " · ").replace(/\n+/g, " ").trim()).join("");  // a table row stays a row, the points of a slide stay apart (ux-6: historian, big library)
  if (at && !head && text.length > n) {  // a long paragraph: its first sentence, then the one with the words that would be cut off (ux-10: game master, the tattoo)
    const shown_ = which_(text.slice(0, n), at), later = [...text.matchAll(at)].find(m => m.index >= n - 1 && !shown_.has(m.slice(1).findIndex(Boolean)));
    const starts = [...text.matchAll(/(?<=[\p{Ll}\d)"”]{2})[.!?]["”]?\s+(?=\p{Lu})/gu)].map(m => m.index + m[0].length), start = later && starts.filter(k => k <= later.index).at(-1);
    if (start) { const open = short(text.slice(0, starts[0]).trim(), 110); return `${from ? "… " : ""}${open}${open.endsWith("…") ? " " : " … "}${short(text.slice(start), n - open.length)}`; }
  }
  return (from && !head ? "… " : "") + short(text, n);
}
let closest_pages = [];
const in_list = pages => pages.every(c => { const card = $("results").querySelector(`[data-at="${c.doc}-${c.page}"]`); return card && !card.closest("details:not([open])"); });
function page_card(c, where, says = (c.quotes || [])[0]) {
  const card = make("button", { className: "hit", ariaLabel: `${c.title}, page ${c.page}`, onclick: e => { view(c.doc, c.page, where()); open_hit(e.currentTarget); } },
    make("img", { src: picture(c.doc, c.page, "&small=1"), alt: "", className: "waits", onload: e => e.target.classList.remove("waits") }),
    make("div", {}, make("strong", { textContent: `${c.title}, p. ${c.page}` }), ...old_note(c.doc), make("small"), ...(says ? [make("p", { textContent: says })] : [])));
  card.dataset.at = `${c.doc}-${c.page}`;
  return card;
}
const painted = (cards, ms = 2500) => Promise.race([Promise.all(cards.map(c => c.querySelector("img")).filter(Boolean).map(i => i.decode().catch(() => {}))), new Promise(r => setTimeout(r, ms))]);
function no_longer() {
  const hint = $("spelling"), head = $("results").querySelector(":scope > h2");
  if (!hint) return;
  hint.hidden = false;
  if (head) head.textContent = head.textContent.replace(". Looking for related pages…", "");
}
function none_answers() {
  const box = $("results"), head = box.querySelector(":scope > h2");
  if (!head) return;
  for (const c of closest_pages) {
    const card = box.querySelector(`.hit[data-at="${c.doc}-${c.page}"]`), where_ = card?.querySelector("small:not(.aged)");
    if (where_ && !card.querySelector(".tag.used")) { where_.prepend(make("span", { className: "tag used", textContent: "Read for the answer" })); card.ariaLabel += ", read for the answer"; }
  }
  const cards = [...box.querySelectorAll(":scope > .hit, :scope > details")], n = box.querySelectorAll(":scope > .hit").length;
  if (n && calm_(box)) {
    const checked = new Set(closest_pages.map(c => `${c.doc}-${c.page}`)), others = cards.filter(e => !closest_named || !checked.has(e.dataset.at)), more = others.filter(e => e.matches(".hit")).length;
    for (const e of cards) if (!others.includes(e)) e.remove();
    if (more) {
      const folded = make("details", {}, make("summary", { textContent: more === 1 ? "Show another page that the search found" : `Show ${more} other pages that the search found` }));
      others[0].before(folded); folded.append(...others);
    }
    head.remove(); $("show").hidden = true;
  } else if (n) head.textContent = n === 1 ? "The closest page (it doesn't answer this)" : `${n} closest pages (they don't answer this)`;
}
let shown_pages = 0, far_shown = false, closest_for = null, closest_named = false;  // closest_for: the question whose answer said the documents don't answer it
let last = "", searched = 0, none = false;  // the last search, how many documents it could look through, whether it found nothing
const able = () => state.docs.filter(d => d.status === "done").length;
const coming = (every = false) => {  // files not searchable yet; for a search, not those that it would skip anyway (ux-3: student was told a left-out file was missing)
  const skip = !every && !$("also-out").checked, out = f => skip && (f.read === false || state.docs.find(d => d.status === "working" && d.file === f.file)?.read === false || state.waiting.find(w => w.path === f.path || w.file === f.file)?.read === false);
  return [...new Set([...(state.working.file && !state.working.later ? [state.working] : []), ...state.docs.filter(d => d.status === "working"), ...state.waiting].filter(f => !out(f) && (every || !state.docs.some(d => d.status === "done" && d.file === f.file && anew(d)))).map(d => d.file))];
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
    : `${which} ${one ? "is" : "are"} ${state.disk ? "waiting for disk space" : state.short?.memory ? "waiting for memory" : "still being added"} and can't be searched yet.${none ? " This search runs again by itself when that is done." : ""} `;
  const now = none && w.file && !w.later && !state.disk ? share(w) : null;
  const step = { opening: 1, reading: 2, indexing: 3 }[w.what === "reading" && w.done === w.total ? "indexing" : w.what], how = [stage(w) && (step ? `step ${step} of 3: ${stage(w)}` : stage(w)), remaining(w) || (step && none ? "this can take a minute or two" : "")].filter(Boolean).map(sentence).join(" ");
  if (p.dataset.text === text + grown + now + how) return;
  p.dataset.text = text + grown + now + how;
  p.replaceChildren(text, ...(grown ? [make("button", { className: "link", textContent: "Search again", onclick: results_again })] : none && !searched && names.length ? [make("button", { className: "link", textContent: "Cancel this search", onclick: () => { last = ""; $("q").value = ""; $("results").replaceChildren(); $("q").focus(); } })] : []), ...(now === null ? [] : [make("span", { className: "line" }, make("progress", { max: 100, ...(now ? { value: now } : {}), ariaLabel: `Adding ${w.file}` }), ` ${how}`)]));
}
const cut = b => b && b[2] > b[0] && b[3] > b[1] && Math.max((b[2] - b[0]) / (b[3] - b[1]), (b[3] - b[1]) / (b[2] - b[0])) < 4 ? `&box=${b}` : "";  // a small picture of a thin strip shows nothing: the whole page then (ux-6: collector)
const pictured = h => ["picture", "figure"].includes(h.passages[0].kind);
let earlier_q = "";  // the question before the one in the list: a follow-up such as "part number for the new ones" is searched with it (ux-6: technician, all three)
const find_ = async body => {  // a search in the first seconds waits until the app can search, instead of saying "still starting" and staying there
  for (const n = listing; ;) {
    try { return await post("api/search", body); } catch (e) { if (e.message !== "still starting" || state.problem || n !== listing) throw e; }
    await new Promise(r => setTimeout(r, 500));
  }
};
const search_ = q => find_({ q, all: $("also-out").checked, pictures: !!$("kind").value, before: earlier_q });
let listing = 0;  // each search that fills the list has a number; only the newest may, and none that an ended conversation left running
const which_ = (text, at) => at ? new Set([...text.matchAll(at)].map(m => m.slice(1).findIndex(Boolean))) : new Set();
let hits_ = [];  // the pages that the last search found
const suits = (c, all, at) => {  // the words of the question in the description, and less for those that only other pages of the same document have: the clock page of the lighthouse story doesn't say lighthouse (ux-8: collector)
  const own = which_(c.shows, at), mine = hits_.filter(h => h.doc === c.doc), near = which_([...mine.flatMap(h => h.passages.map(p => p.text)), ...all.filter(o => o.doc === c.doc).map(o => o.shows)].join(" "), at);
  return own.size + 0.6 * [...near].filter(w => !own.has(w)).length + 0.05 * Math.min(6, mine.length);
};
const shown_as = new Map();  // what the app's descriptions say about the pictures of a page
const EDGE = /(?:^|(?<=[.!?]\s))[^.!?\n]*\b(?:(?:partially|partly) (?:cut|visible|cropped|obscured)|cut off|cropped|clipped)\b[^.!?\n]*[.!?](?:[ \t]+|$)/gm;
const OPENS = /^(?:(?:the|this) (?:image|picture|photo(?:graph)?|illustration|figure|page|scan) (?:shows|depicts|features|displays|contains|is|presents)|(?:here|there) is)\s+(?=\S)/i;
const direct = s => { const t = s.replace(OPENS, ""); return t ? t[0].toUpperCase() + t.slice(1) : s; };
const present = text => text.replace(EDGE, "").replace(/(?:^|(?<=[.!?]\s))(?:There (?:are|is) no|No) (?:legible|visible|readable|other|clear|labels?|text|prices?|signs?|clock)[^.\n]*\.(?:[ \t]+|$)/gm, "");  // what a picture doesn't show is the describer's checklist, no news (ux-9: collector)
const in_full = text => {
  const lines = present(text).split("\n").map(l => l.trim()).filter(Boolean), rows = lines.filter(l => l.includes(" | "));
  const words = [...new Set(rows.flatMap(l => l.split(" | ")).map(w => w.trim()).filter(Boolean))], whole = words.filter(w => !words.some(o => o !== w && o.includes(w)));
  return [...lines.filter(l => !rows.includes(l)), ...(whole.length ? [`Words in the picture: ${whole.join(" · ")}`] : [])].join("\n");
};
const SENTENCE = /\n|\s\|\s|(?<=[.!?])(?<!\b\p{Lu}\.)\s+(?=\p{Lu})/u;  // "R. Haskett" is no end (ux-10: game master)
const best_of = (text, at, n, says = "") => {  // the sentences that have most of the words asked for, rare ones first; also a legend's line without a full stop
  const lines = present(text).split(SENTENCE).map(l => l.replace(/^[\s•*-]+|\*\*/g, "").trim()).filter(l => l.length > 8), has = lines.map(l => [...which_(l, at)]), often = {};
  for (const h of has) for (const k of h) often[k] = (often[k] || 0) + 1;
  return lines.map((l, k) => ({ l, k, n: has[k].reduce((s, w) => s + 1 / often[w], 0) + new Set((l.match(/\d{2,}/g) || []).filter(x => says.includes(x))).size })).filter(x => x.n).sort((a, b) => b.n - a.n || a.k - b.k).slice(0, n).map(x => x.l);
};
const claims_of = (doc, page) => (used.text || "").split(/\n|(?<=\])\s*[.]?\s+(?=\p{Lu})/u).filter(l => [...l.matchAll(/\[(\d+)/g)].some(m => used.cites?.[m[1]]?.doc === doc && used.cites[m[1]].page === page));
const claim_of = (doc, page) => claims_of(doc, page).join(" ");  // what the answer takes from this page
const telling = (text, q) => {  // for someone who can't see the picture: first what was asked for, then what the picture is (ux-10: cook, trader, game master)
  const best = best_of(text, q && wanted(q), 2, q), first = gist(text);  // a line with the answer's own figures leads (ux-10: trader)
  return whole_([...best, ...(best.some(l => l.startsWith(first.replace(/…$/, "").slice(0, 40))) ? [] : [first])].map(sentence).join(" "), 480);
};
const fits_ = (text, q) => { const best = best_of(text, wanted(q), 1)[0]; return direct(best ? short(sentence(best), 150) : gist(text)); };  // why this picture is offered (ux-10: collector)
const aloud = (text, q, keys, figures = "") => {  // a long passage starts with the sentence that counts (ux-10: historian)
  if (text.length <= 300) return text;
  const lines = text.split(SENTENCE), key = lines.findIndex(l => keys.some(k => k && l.includes(k))), best = best_of(text, q && wanted(q), 1)[0], from = key >= 0 ? key : lines.findIndex(l => best && l.includes(best));
  const stated = new Set((figures.match(/\d[\d.,:]*\d/g) || [])), has = l => (l.match(/\d[\d.,:]*\d/g) || []).some(n => stated.has(n));
  const rest = lines.slice(Math.max(0, from)), read = whole_(rest.join(" "), 300), missed = lines.filter(l => has(l) && !read.includes(l));
  return missed.length ? short([...new Set([rest[0], ...lines.filter(has)])].map(l => short(l, 140)).join(" … "), 420) : read;
};
const gist = text => {  // the description itself, not the words that stand in the picture before it
  const lines = present(text).split(/\n|(?<=[.!?])\s+(?=\p{Lu})/u).map(l => l.trim()).filter(Boolean), tells = /\b(?:shows?|depicts?|features?|illustrat\w+|photo\w*|drawing|poster|panel|image|scene)\b/i;
  return short(lines.find(l => l.length > 30 && tells.test(l)) || lines.filter(l => /[.!?]$/.test(l) && l.length > 25).join(" ") || text.replace(/\s+/g, " "), 150);
};
const formula = p => /\\(?:frac|text|times|sum|sqrt|left)\b/.test(p.text);
let seen_pictures = [];  // the pictures in the list, best first
const landing = () => { const n = ++listing; return (r, q) => { if (n !== listing) return; results(r, q); if (coming().length) refresh().catch(() => {}); }; };  // the counts beside the list are then as new as the list (ux-9: first run)
let used = { q: "", pages: [] };  // the pages that the answer to q rests on, in the order of its markers
const calm_ = box => $("viewer").hidden && scrollY <= 60 && !box.contains(document.activeElement) && !$("kind").value;  // nothing moves under the reader's eyes
const quoted_in = (card, c) => {
  const quote = (c.quotes || [])[0]?.replace(/\bField: ([^;]{1,60}); Value or effect: /g, "$1: ").trim(), p = card.querySelector("div > p:last-of-type");
  if (!quote || !p || card.dataset.quoted) return;
  card.dataset.quoted = "1";
  if (plainly(p.textContent).includes(plainly(quote.replace(/^…\s*|\s*…$/g, "")).slice(0, 60))) return;
  p.replaceChildren();
  marked(short(quote, 290), last, p);
};
function lift(fresh = null, drawn = false) {  // they lead the list, also those that the search alone had not found (ux-7: collector, trader, bookkeeper: the cited page was missing from the matching pages)
  const box = $("results"), head = box.querySelector(":scope > h2");
  const pics = drawn && !!$("kind").value, pages_ = pics ? used.pages.filter(({ c }) => c.pictures?.length) : used.pages;
  if (!head || used.q !== last || !pages_.length) return;
  const calm = calm_(box) || pics, inside = e => e.parentElement === box, lead = [], at_ = c => `${c.doc}-${c.page}`;
  if (calm && !fresh) {
    const made = new Map(pages_.filter(({ c }) => !box.querySelector(`.hit[data-at="${at_(c)}"]`)).map(({ c, n }) => [at_(c), page_card(c, () => told(used.marks, n, c))]));
    if (made.size) { const k = listing, u = used; painted([...made.values()]).then(() => { if (k === listing && u === used) lift(made, drawn); }); return; }
  }
  for (const { c } of pages_) {
    const card = [...box.querySelectorAll(".hit")].filter(e => e.dataset.at === at_(c)).sort((x, y) => inside(y) - inside(x))[0] || (calm && fresh?.get(at_(c)));
    if (!card) continue;
    if (!card.querySelector(".tag.used")) { card.querySelector("small:not(.aged)").prepend(make("span", { className: "tag used", textContent: "Used in the answer" })); card.ariaLabel += ", used in the answer"; }
    if (!calm) continue;
    card.classList.add("cited");
    quoted_in(card, c);
    lead.push(card);
  }
  const anchor = box.querySelector(":scope > .hit, :scope > details");
  if (lead.length && anchor) anchor.before(...lead); else if (lead.length) box.append(...lead);
  for (const d of box.querySelectorAll("details")) {
    const left = d.querySelectorAll(".hit").length, sum = d.querySelector("summary");
    if (!left) d.remove(); else sum.textContent = sum.textContent.replace(/^\d+ weaker match(es)?/, `${left} weaker match${left === 1 ? "" : "es"}`);
  }
  const all = box.querySelectorAll(":scope > .hit").length, cited = box.querySelectorAll(":scope > .hit .tag.used").length;
  head.dataset.plain ||= head.textContent;
  const was_n = +(/\d+/.exec(head.dataset.plain) || [0])[0], plain = all > was_n ? head.dataset.plain.replace(/\d+/, all).replace(/\b(page)\b(?!s)/, "$1s") : head.dataset.plain;
  if (cited && was_n) head.textContent = `${plain}, ${cited === all ? all === 1 ? "used in the answer" : "all used in the answer" : `${cited} used in the answer`}`;
}
const results_again = (same = false) => { const q = last, land = landing(); if (!same) seeking(q); return search_(q).then(r => land(r, q)).catch(e => { $("results").textContent = e.message; }); };
function results({ hits, unread, words, meant = {}, rarity = {} }, q) {
  const sought = q.replace(/[\p{L}\p{N}]+/gu, w => meant[w] || w), guessed = [...new Set(Object.entries(meant).filter(([w]) => q.includes(w)).map(([, w]) => `“${w}”`))];  // words typed wrong, as the library spells them
  if (words) setTimeout(() => { const n = listing; if (last === q && $("viewer").hidden) search_(q).then(r => n === listing && last === q && results(r, q)).catch(() => {}); }, 1500);  // the search by meaning was not there for a moment
  last = q; searched = able(); none = !hits.length;
  const box = $("results");
  const alone = !$("turns").children.length;  // without a written answer nothing else on the screen says what was asked
  clearTimeout(seek); box.classList.remove("stale", "waits"); $("soon").hidden = true;
  const at = wanted(sought), far = at && hits.length && !hits.some(h => `${h.title} ${h.passages.map(p => `${p.section} ${p.text}`).join(" ")}`.match(at));
  $("show").hidden = (none || far) && !$("kind").value;  // a filter for a list that isn't there explains nothing (ux-6: every panelist, on the start screen)
  const seen = {}, weight = new Map(), worth = h => [...h.has || []].reduce((sum, k) => sum + (weight.get(k) ?? Math.log(1 + hits.length / seen[k])), 0);
  if (at) for (const [w, v] of Object.entries(rarity)) for (const k of which_(w, at)) weight.set(k, Math.max(v, weight.get(k) || 0));
  if (at) for (const h of hits) fitting(h, at, seen);
  const most = Math.max(...hits.map(worth)), codes = at ? (sought.match(/[\p{L}\p{N}]+(?:[-/][\p{L}\p{N}]+)*/gu) || []).filter(w => /\p{L}/u.test(w) && w.replace(/\D/g, "").length > 2).flatMap(w => [...which_(w, at)]).filter(k => hits.some(h => h.has?.has(k))) : [],
    weak = (h, k) => at && !far && most > 0 && (k > 1 || k > 0 && codes.length > 0 && !codes.some(c => h.has?.has(c))) && worth(h) < 0.6 * most && (worth(h) > 0 || k > 2);  // the search knows best what leads; further down, a page with only a common word is a weak one
  const in_head = h => at && !far && h.passages.every(p => [h.title, ...p.section.split(" > ")].some(x => plainly(x) === plainly(p.text)) || !p.text.match(at)) && h.passages.some(p => p.section.match(at));
  const beside = $("kind").value && hits.some((h, k) => !weak(h, k) && !in_head(h)) ? in_head : () => false, minor = (h, k) => weak(h, k) || beside(h);
  const good = hits.filter((h, k) => !minor(h, k)).map((h, k) => [h, k]).sort(([x, i], [y, j]) => ($("kind").value ? in_head(x) - in_head(y) : 0) || i - j).map(([h]) => h), rest = hits.filter(minor), words_n = at ? new RegExp(`${at.source}|`, "iu").exec("").length - 1 : 0,
    near = closest_for === q || words_n > 1 && !hits.some(h => h.has?.size >= 0.6 * words_n), pages = n => `${n} ${near ? "closest" : "matching"} page${n === 1 ? "" : "s"}`;  // the answer said they don't answer it: they are not called matching (ux-4: student; no score was found that can tell); nor are pages with only one of several words (ux-5: student)
  shown_pages = far ? 0 : good.length; far_shown = !!far;  // the progress line counts the same pages (ux-3: "Reading 40 passages on 14 pages" over a list of 6)
  box.replaceChildren(make("h2", { className: none && !searched ? "loud" : "", textContent: none && !searched ? `Your search for “${q}” is waiting` : far ? `No ${$("kind").value ? "picture" : "page"} has your exact words${running ? ". Looking for related pages…" : ""}${alone ? ` “${q}”` : ""}` : `${none ? "No matching pages" : good.length >= 12 ? `The 12 ${near ? "closest" : "best matching"} pages` : pages(good.length)}${$("kind").value ? " with a picture" : ""}${alone ? ` for “${q}”` : ""}` }));  // nonsense is not given "matching pages" (ux-3: student)
  const left_out = !$("also-out").checked ? state.docs.filter(d => !d.read).length : 0;
  if (guessed.length) box.append(make("p", { className: "step", textContent: `Searched for ${both(guessed)} as well.` }));
  const all_pages = () => make("button", { className: "link", textContent: "Show all pages", onclick: () => { $("kind").value = ""; $("kind").dispatchEvent(new Event("change")); } });
  if (far && $("kind").value) box.append(make("p", {}, all_pages()));
  else if (far) box.append(make("p", { className: "step", id: "spelling", hidden: !!running, textContent: "Check the spelling, or try other words." }));
  box.append(make("p", { id: "late", className: none ? "" : "step", hidden: true }));
  late();
  if (none && coming().length) refresh();  // the progress stands here now, and no longer at the top
  if (none && searched && $("kind").value) box.append(make("p", {}, "No picture in the documents that were searched matches this. ", all_pages()));
  else if (none && searched) box.append(make("p", { textContent: `${searched === 1 ? "One document was" : `${searched - left_out} documents were`} searched. Try other or fewer words.` }));
  if (none && left_out) box.append(make("p", {}, `${left_out === 1 ? "One document that you left out of answers was" : `${left_out} documents that you left out of answers were`} skipped. `, make("button", { className: "link", textContent: "Search everything", onclick: () => { $("also-out").checked = true; results_again(); } })));
  if (unread.length) {  // a warning that stays and offers the way out (ux-2: researcher, whose answer named the wrong paper)
    const ids = state.docs.filter(d => !d.read && unread.includes(d.title)).map(d => d.id);
    const turn = [...$("turns").children].find(li => li.querySelector("h2")?.textContent === q), one_ = unread.length === 1;
    const count_ = left_out > unread.length ? `${unread.length} of the ${left_out} documents` : one_ ? "One document" : `${unread.length} documents`;
    const warn = make("p", { className: "left-warn", role: "note" }, `${count_} that you left out of answers ${one_ ? "matches" : "match"} your question closely, so ${turn ? "this answer" : "these pages"} ${turn ? "does" : "do"} not use ${one_ ? "it" : "them"}. `,
      make("details", { className: "titles" }, make("summary", { textContent: one_ ? "Show its title" : "Show their titles" }), make("span", { textContent: both(unread.map(t => `“${t}”`)) })),
      ...(left_out ? [" ", make("button", { className: "link", textContent: `Include ${left_out === 1 ? "it" : left_out === unread.length ? "them" : `all ${left_out}`} and ask again`, onclick: () => { $("also-out").checked = true; $("also-out").dispatchEvent(new Event("change")); ask(q); } })]
        : ids.length ? [" ", make("button", { className: "link", textContent: `Use ${one_ ? "it" : "them"} in answers from now on`, onclick: () => set_read(ids, true).then(() => ask(q)) })] : []));
    if (turn) { turn.querySelector(".left-warn")?.remove(); turn.querySelector("h2").after(warn); } else box.append(warn);  // inside the answer, above it, and still there when it is done (ux-3: researcher)
  }
  offers();
  seen_pictures = far ? [] : good.filter(pictured).map(h => ({ shows: h.passages.map(p => p.text).find(Boolean) || "", doc: h.doc, page: h.page, title: h.title, dated: state.docs.find(d => d.id === h.doc)?.dated || "", box: h.passages[0].box, picture: true }));
  hits_ = hits;
  for (const h of hits) for (const p of h.passages) if (p.kind === "figure" && p.text) shown_as.set(`${h.doc}-${h.page}`, p.text);
  const one = new Set(hits.map(h => h.doc)).size === 1;  // then the title tells nothing, and the heading comes first
  let into = box;
  if (far) { into = make("details", {}, make("summary", { textContent: "Show the pages closest in meaning" })); box.append(into); }  // nonsense leads to a clear "no page", not to a screen of unrelated ones (ux-5: student)
  for (const [k, h] of [...good, ...rest].entries()) {
    if (k === good.length) {
      const name = `${rest.length === 1 ? "1 weaker match" : `${rest.length} weaker matches`}`;
      into = make("details", { open: good.length < 2 }, make("summary", { textContent: `${name}${$("kind").value ? " with a picture" : ""}: only some of your words, or a similar meaning` })); box.append(into);
    }
    const count = p => found(p.text || p.section, at), pic = pictured(h);
    const bare = p => [h.title, ...p.section.split(" > ")].some(x => plainly(x) === plainly(p.text));  // a passage that is nothing but its heading (ux-7)
    const best = (pic ? h.passages : [...(h.told ? [h.told] : []), ...h.passages].sort((a, b) => formula(a) - formula(b) || bare(a) - bare(b) || (a.kind === "card") - (b.kind === "card") || count(b) - count(a))).find(p => p.text) || h.passages[0];
    const src = picture(h.doc, h.page, `${pic ? cut(h.passages[0].box) : ""}&small=1`);
    const caption = pic && (best.text.split("\n")[0].trim().match(/^(?:fig(?:ure)?\.?|exhibit|plate|map|chart|diagram|photo(?:graph)?|illustration|drawing|sketch)\b.{3,120}$/i) || [])[0];
    const low = h.title.toLowerCase(), path = best.section.replace(h.title, "").replace(/^ > /, "").split(" > ").filter(Boolean)
      .filter(x => !low.includes(x.toLowerCase()));  // no piece of the title again, also not a stray capitalised word of it (ux-4: cook saw "Table > TABLE > Everyday Cooking in Colour")
    const named = path.length && !/^(?:table|figure|page|contents|notes?|section)?[\s\d.]*$/i.test(path.at(-1)), head = caption || (named ? path.pop() : h.title);  // the same card looks the same however many documents there are (ux-5: trouble, all three)
    const own = new Set([head, h.title, ...best.section.split(" > ")].map(plainly));
    let lines = (best.kind === "figure" ? present(best.text) : best.text).split("\n").slice(caption ? 1 : 0); const full = lines;
    while (lines.length && own.has(plainly(lines[0]))) lines = lines.slice(1);  // the heading stands above already (ux-7)
    const sentences = lines.filter(l => /[.!?]$/.test(l.trim()));  // a drawing's loose labels make no sentence
    const said = best.kind !== "figure" ? lines : !caption ? lines.filter((l, i) => !i || sentences.includes(l)) : sentences.length ? sentences : lines.some(l => l.trim()) ? [`Words in the picture: ${lines.map(l => l.trim()).filter(Boolean).join(" · ")}`] : [];
    const only_head = at && !far && h.passages.every(p => bare(p) || !p.text.match(at)) && h.passages.some(p => p.section.match(at));
    const by_app = best.kind === "figure" && sentences.length > 0;  // also under a printed caption, into which it ran (ux-10: game master, researcher)
    const no_word = at && !far && h.has && !h.has.size;
    const tell_id = `hit-${k}-${Math.random().toString(36).slice(2, 7)}`;
    into.append(make("button", { className: `hit${pic ? " pic" : ""}`, ariaLabel: `${pic ? "Picture: " : ""}${h.title}, page ${h.page}${head === h.title ? "" : `, ${head.slice(0, 80)}`}`, onclick: e => { view(h.doc, h.page, { parts: pic || !best.text ? [] : full, best: h.passages[0].box }); open_hit(e.currentTarget); } },
      make("img", { src, loading: k < 4 ? "eager" : "lazy", alt: "", className: "waits", onload: e => e.target.classList.remove("waits") }),
      make("div", {}, make("strong", { textContent: `${h.title.replace(/[\s.,;:]+$/, "")}, p. ${h.page}` }), ...old_note(h.doc), marked([...path, head === h.title ? "" : head.replace(/[\s.,;:]+$/, "")].filter(Boolean).join(" › "), only_head ? sought : "", make("small", { className: "where" }, ...(pic ? [make("span", { className: "tag", textContent: "Picture" })] : []))),
        marked(extract(said.map(l => l.replace(/\*\*([^*]+)\*\*/g, "$1").replace(/^\s*#{1,6}\s+/, "").replace(/^\s*[•·*-]\s+/, "• ")), at, 290).replace(/^(… )?• /, "$1"), sought, make("p", { id: tell_id }, ...(only_head ? [make("span", { className: "only-head", textContent: "Found in the heading only. " })] : no_word ? [make("span", { className: "only-head", textContent: "Similar in meaning, without your words. " })] : []), ...(by_app ? [make("span", { className: "only-head", textContent: "The app’s description: " })] : []))))));
    into.lastElementChild.dataset.at = `${h.doc}-${h.page}`;
    into.lastElementChild.setAttribute("aria-describedby", tell_id);  // the name is short; the passage is read after it (ux-2: screen reader)
  }
  lift(null, true);
  if (closest_for === q) none_answers();
}

// --- page viewer
let place = () => {}, zoom = 1;
// the page is drawn exactly as wide as it stands here: one that is stretched or shrunk has soft letters (ux-5: student, trader)
const address = (doc, page) => picture(doc, page, `&width=${Math.round(($("sheet").clientWidth || $("cols").clientWidth * .55 - 22) * zoom * devicePixelRatio)}`);
const closing_text = () => { $("close").textContent = "× Close"; $("close").ariaLabel = "Close the page and go back to the answer"; };
const rect_of = t => {  // t: one mark, or "all" of them
  const els = t === "all" ? [...$("marks").children] : t?.isConnected ? [t] : [];
  if (!els.length) return null;
  const top = Math.min(...els.map(e => e.offsetTop)), left = Math.min(...els.map(e => e.offsetLeft));
  return { top, left, height: Math.max(...els.map(e => e.offsetTop + e.offsetHeight)) - top, width: Math.max(...els.map(e => e.offsetLeft + e.offsetWidth)) - left };
};
function pane() {  // the page view ends where the window ends, also while it stands below the question box: its lower part was out of sight, and with it the marked line (ux-5: cook, historian)
  const v = $("viewer");
  if (v.hidden) return void v.style.removeProperty("--pane");
  v.style.setProperty("--pane", `${Math.max(320, innerHeight - Math.max(v.getBoundingClientRect().top, document.querySelector("header").offsetHeight + 10) - 10)}px`);
}
// --- the answer and the page side by side
function beside(by, stood, far) {  // the answer stays where it was when the page opens next to it: from here on its own column scrolls
  const box = $("left");
  if (stood === null) box.scrollTop = Math.max(0, far - 60);
  else {
    box.scrollTop = 0;  // from the top when nothing was scrolled: the question stays in sight
    if (far) box.scrollTop = by.getBoundingClientRect().top - stood;
    const r = by.getBoundingClientRect(), b = box.getBoundingClientRect();
    if (r.top < b.top + 8 || r.bottom > b.bottom - 8) by.scrollIntoView({ block: "nearest" });
  }
}
const WIDE = { least: 45, most: 72, usual: 62 };
function page_share(v, keep = true) {  // how much of the window the page takes, in percent
  const n = Math.round(Math.min(WIDE.most, Math.max(WIDE.least, v || WIDE.usual)));
  $("ask").style.setProperty("--page-share", `${n}%`);
  const s = $("split"); s.ariaValueMin = WIDE.least; s.ariaValueMax = WIDE.most; s.ariaValueNow = n; s.ariaValueText = `The page takes ${n} percent of the window`;
  if (keep) try { localStorage.setItem("page share", n); } catch { /* not kept then */ }
  return n;
}
let shared = 0; try { shared = +localStorage.getItem("page share"); } catch { /* the usual one */ }
shared = page_share(shared, false);
$("split").onpointerdown = e => {
  $("split").setPointerCapture(e.pointerId); e.preventDefault();
  const move = m => { const a = $("ask").getBoundingClientRect(); shared = page_share((a.right - 12 - m.clientX) / (a.width - 32) * 100, false); place(); };
  const end = () => { $("split").removeEventListener("pointermove", move); page_share(shared); zoom_to(zoom); };
  $("split").addEventListener("pointermove", move); $("split").addEventListener("lostpointercapture", end, { once: true });
};
$("split").ondblclick = () => { shared = page_share(WIDE.usual); zoom_to(zoom); };
$("split").onkeydown = e => {
  const to = { ArrowLeft: shared + 3, ArrowRight: shared - 3, Home: WIDE.least, End: WIDE.most }[e.key];
  if (!to) return;
  e.preventDefault(); e.stopPropagation(); shared = page_share(to); zoom_to(zoom);
};
addEventListener("scroll", pane, { passive: true }); addEventListener("resize", pane);
function center(t) {  // only the page moves, never the window: the answer and the page's own header stay where they are (ux-3: nine tasks lost both)
  const sheet = $("sheet"), r = rect_of(t), w = rect_of("all");
  if (!r) return;
  for (const e of $("marks").children) e.classList.toggle("now", e === t && $("marks").children.length > 1);  // which of several passages the view is at (ux-11: technician)
  const seen = Math.max(120, Math.min(sheet.clientHeight, innerHeight - sheet.getBoundingClientRect().top));  // what of the pane is in the window
  const names = above === null ? r.top : above * $("page").clientHeight - 6;
  if (names < r.top && r.top + r.height - names < seen - 20) { r.height += r.top - names; r.top = names; }  // a marked row with its column names, when both fit (ux-6: bookkeeper, collector)
  sheet.scrollTop = r.top + r.height < 0.85 * seen ? 0 : r.height > seen - 40 ? r.top - 20 : r.top + r.height / 2 - seen / 2;
  const h = w && w.width <= sheet.clientWidth ? w : r;  // sideways the whole marked passage when it fits, so a row keeps its label (ux-4: nurse, trader)
  sheet.scrollLeft = h.width > sheet.clientWidth - 40 ? h.left - Math.max(2, (sheet.clientWidth - h.width) / 2) : h.left + h.width / 2 - sheet.clientWidth / 2;
}
let above = null;  // where the column names of the marked row stand, as a share of the page's height
const LEAST = 0.4;
const zoomed = by => {
  const at = aimed && rect_of(aimed), fits = at ? Math.floor(100 * zoom * ($("sheet").clientWidth - 24) / at.width) / 100 : 0;
  zoom_to(zoom < 1 && zoom * by > 1 || zoom > 1 && zoom * by < 1 ? 1 : fits > zoom * 1.04 && fits < zoom * by ? fits : zoom * by);
};  // the full width is always one of the steps
let main_mark = null;  // the longest marked passage: where the view goes when not every mark fits any more (ux-5: technician's torque left the view at "+")
for (const e of ["wheel", "pointerdown", "touchmove"]) $("sheet").addEventListener(e, () => { aimed = null; }, { passive: true });  // moved by hand: from then on zooming keeps what is in the middle
const zoom_to = z => {
  const sheet = $("sheet"), mid = [(sheet.scrollLeft + sheet.clientWidth / 2) / Math.max(1, sheet.scrollWidth), (sheet.scrollTop + sheet.clientHeight / 2) / Math.max(1, sheet.scrollHeight)];
  zoom = Math.round(Math.min(4, Math.max(LEAST, z)) * 100) / 100;
  $("sheet").style.setProperty("--zoom", zoom); $("zoom-level").textContent = `${Math.round(zoom * 100)}%`;
  $("fit-width").textContent = zoom === 1 ? "Fit page" : "Fit width"; $("fit-width").title = zoom === 1 ? "Show the whole page" : "Show the whole width of the page"; $("smaller").disabled = zoom <= LEAST; $("bigger").disabled = zoom >= 4;
  place();
  const all = aimed === "all" && rect_of("all");
  if (all && (all.width > sheet.clientWidth || all.height > sheet.clientHeight) && main_mark?.isConnected) aimed = main_mark;
  if (aimed) center(aimed);  // zooming stays on the marked line (ux-2, ux-3: technician)
  else { sheet.scrollLeft = mid[0] * sheet.scrollWidth - sheet.clientWidth / 2; sheet.scrollTop = mid[1] * sheet.scrollHeight - sheet.clientHeight / 2; }
  if (!shown) return;
  const want = address(shown.doc, shown.page), next = new Image();  // a sharper picture, swapped in when it is there
  if ($("page").getAttribute("src") !== want) { next.onload = () => { if (want === address(shown.doc, shown.page)) { $("page").onload = null; $("page").src = want; } }; next.src = want; }
};
let taught = false, aimed = null, opener = null;  // the mark that the page view points at; what opened the page, for the way back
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
function from_library(doc, page = 1) {  // the page opens over the library, which stays where it was (ux-1: student, a cover switched to Ask)
  home = null;
  for (const l of state.log) if (l.good === "same") gone.add(l.at);  // read by then: it took the room of the page (ux-8: student, all three)
  tell(problems());
  $("library").prepend($("viewer"));
  view(doc, page); origin = `open-${doc}`;
  $("close").textContent = "← Back to library"; $("close").ariaLabel = "Back to the library";
  $("close").focus();
}
history.scrollRestoration = "manual";
const shut = () => history.state === "page" ? history.back() : shut_now();  // the browser's Back button does the same as the cross
addEventListener("popstate", () => { if (!$("viewer").hidden) shut_now(); });
function shut_now() {
  $("viewer").hidden = true; $("left").scrollTop = 0;
  for (const e of document.querySelectorAll(":is(.cite, .look-at)[aria-current]")) e.removeAttribute("aria-current");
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
let lost_page = 0;
let home = null;  // the passage that the page was opened for, while its pages are turned
async function no_page(at) {
  $("viewer-note").textContent = "This page could not be shown. Open the PDF to read it.";
  const { error } = await fetch(at).then(r => r.json()).catch(() => ({})), where = error?.match(/no longer at (.+)$/s);
  if (/changed since it was read/.test(error) && $("page").getAttribute("src") === at) $("viewer-note").textContent = "This page can’t be shown, because the file was changed since it was read. Select it in the library and press “Refresh from file”.";
  if (where && $("page").getAttribute("src") === at) $("viewer-note").textContent = `This page can’t be shown, because the file is no longer at ${where[1]}. Put it back there, or add it again from its new place. Its text can still be searched.`;
}
const at_passage = (k, all) => { $("next-mark").dataset.at = k; $("mark-at").replaceChildren(make("span", { className: "long", textContent: "Passage " }), `${(k - $("next-mark").dataset.from + all) % all + 1} of ${all}`); };
const to_passage = by => {  // several places on one page: one after the other (ux-5: game master's second figure was out of sight)
  if (shown.page !== home?.page) return void view(home.doc, home.page, home.where);  // turned away from it: the way back (ux-8: keyboard, tenant)
  const all = [...$("marks").children].filter(e => !e.classList.contains("line")), k = (+$("next-mark").dataset.at + by + all.length) % all.length;
  aimed = all[k]; center(aimed); at_passage(k, all.length);
};
$("next-mark").onclick = () => to_passage(1); $("prev-mark").onclick = () => to_passage(-1); $("home-mark").onclick = () => to_passage(0);
function view(doc, page, where) {
  open_hit(null);  // where: {parts of the page's text, boxes of pictures, best: the box to fall back on}
  const d = state.docs.find(x => x.id === doc);
  if (!d) { lost_page = Date.now(); tell(problems()); return; }
  lost_page = 0;
  if (page < 1 || page > d.pages) return;
  if (where || shown?.doc !== doc) { aimed = null; zoom_to(1); }
  const led = !!where;  // opened for a passage, not turned to
  if (led) home = { doc, page, where }; else if (home?.doc !== doc) home = null; else if (home.page === page) where = home.where;  // turned back to it: marked again
  const now = shown = { doc, page }, wanted = where ? place_of(doc, page, where.parts || [], where.keys || []) : null;
  const opens_ = $("viewer").hidden, by = document.activeElement, stood = opens_ && $("left").contains(by) ? by.getBoundingClientRect().top : null, far = scrollY;
  if (opens_) { left = scrollY; opener = document.activeElement; if (history.state !== "page") history.pushState("page", ""); }
  aimed = above = null;
  $("viewer").hidden = false;
  if (led) for (const e of document.querySelectorAll(":is(.cite, .look-at)[aria-current]")) e.removeAttribute("aria-current");
  if (document.activeElement?.classList.contains("look-at")) document.activeElement.setAttribute("aria-current", "true");
  $("viewer-title").textContent = $("viewer-title").title = d.title; pane();
  if (opens_ && !origin) beside(by, stood, far);
  $("zoom-level").ariaLive = "off"; $("viewer-page").ariaLive = led ? "off" : "polite";  // a page that is turned to says its number; one that is opened gets the focus and says it there
  $("viewer-page").textContent = `page ${page} of ${d.pages}`;
  const told = (where?.parts || []).join(" … ").replace(/[*|#]+/g, " ").replace(/\s+/g, " ").trim();
  $("viewer-title").ariaLabel = `${d.title}, page ${page} of ${d.pages}`;  // what a screen reader says on arrival: document, page and the passage that is marked (recorder for ux-6)
  if (told) $("viewer-title").setAttribute("aria-description", `Marked on this page: ${aloud(told, last, where.keys || [], where.cited ? used.text : "")}${taught ? "" : " Left and right arrow turn the page, Escape closes it."}`), taught = true; else $("viewer-title").removeAttribute("aria-description");
  const a = aged(doc);
  $("viewer-aged").hidden = !a;
  if (a) $("viewer-aged").replaceChildren(a[0], make("button", { className: "link", textContent: a[1].title, onclick: () => view(a[1].id, 1) }));
  $("prev").disabled = page === 1; $("next").disabled = page === d.pages;
  const img = $("page"), marks = $("marks");
  $("passages").hidden = !home; $("passages").classList.toggle("none", !home || home.page === page); $("passages").classList.toggle("away", !!home && home.page !== page);  // its room is kept, so that turning a page moves nothing (ux-10: technician, keyboard, trader)
  if (home && home.page !== page) { $("home-mark").textContent = `↩ Marked passage, p. ${home.page}`; $("home-mark").title = `Back to the marked passage on page ${home.page}`; }
  marks.replaceChildren(); marks.toggleAttribute("data-cited", !!where?.cited);  // "the answer used this picture" only when an answer led here (ux-4: first run, from a search result)
  img.alt = `${d.title}, page ${page}`;
  const show = async () => {
    img.onload = img.onerror = null;
    img.classList.remove("waits");
    if (!where) return;
    const got = await wanted, { width, height } = got;
    if (!width || shown !== now) return;
    const boxes = joined(got.boxes), strong = joined(got.strong || []), figures = new Set((got.figures || []).map(String));
    const about = joined([...(got.about || []), ...(!got.boxes.length && !(got.about || []).length && !(where.boxes || []).length && where.best && got.unsure && !(got.near > 3) && !figures.has(String(where.best)) ? [where.best] : [])]), loose = new Set(about.map(String));  // areas on a scan, not lines
    const all = [...boxes, ...about, ...(where.boxes || [])];
    if (!all.length && where.best && !(got.near > 3)) all.push(where.best);
    const blocks = all.filter(b => b[2] > b[0]).sort((a, b) => a[1] - b[1]);
    // a short passage or a table row is one even mark: a stronger part in it stopped in mid-sentence or stood on the wrong cell (ux-8: learner, trader, nurse, collector, all three).
    // In a long one the line with the value is marked more, over the passage's whole width
    const around = s => blocks.find(b => s[0] < b[2] && s[2] > b[0] && (s[1] + s[3]) / 2 > b[1] - 2 && (s[1] + s[3]) / 2 < b[3] + 2), long = (b, s) => b[3] - b[1] > 5.5 * (s[3] - s[1]);
    const lines = strong.filter(s => s[2] > s[0] && (!around(s) || long(around(s), s))).map(s => around(s) ? [around(s)[0], s[1], around(s)[2], s[3]] : s).sort((a, b) => a[1] - b[1]);
    const faint = new Set(lines.map(around).filter(Boolean)), some = [...blocks, ...lines];
    const first = lines.length ? blocks.length : Math.max(0, strong.length ? blocks.indexOf(around(strong[0])) : 0);  // the line that holds the claimed value, marked more strongly and scrolled to (ux-1: historian, technician)
    const vague = !lines.length && !got.boxes.length && all.length === 1 && all[0] === where.best && !loose.size && !figures.has(String(where.best)) && where.best[3] - where.best[1] > 110;  // nothing in it could be singled out: its outline, not a whole table in yellow (ux-10: bookkeeper, all three)
    const pics = new Set([...(where.boxes || []), ...(where.best && all.includes(where.best) && figures.has(String(where.best)) ? [where.best] : [])].map(String));  // a frame and the word picture only for a picture (ux-6: collector, all three: a catalogue entry was called one)
    if (pics.size) {  // what it shows is said to someone who can't see it (ux-8: cook, collector)
      const shows = shown_as.get(`${doc}-${page}`), claim = where.cited ? claim_of(doc, page).replace(/\s*\[\d+\]/g, "").trim() : "", tells = shows ? telling(shows, `${last} ${claim}`) : "";
      const big = [...pics].map(b => b.split(",").map(Number)).some(b => (b[2] - b[0]) * (b[3] - b[1]) > 0.4 * width * height);
      const unsaid = !!claim && !big && (!tells || (claim.match(/\d[\d.,:]*\d|\d/g) || []).some(n => !tells.includes(n)));
      const said_ = sentence((claims_of(doc, page)[0] || "").replace(/\s*\[\d+\]/g, "").replace(/^[-•*\s]+/, "").trim());
      const lead = !where.cited ? "The frame marks the picture that matches your search." : big && said_ && said_.length <= 140 && !/[[\]“”"]/.test(said_) ? `The answer cites the picture in the frame for: “${said_}”` : big ? "The answer used the picture in the frame; the app can’t point to a spot inside it." : "The answer used the picture in the frame.";
      $("viewer-note").replaceChildren(lead, ...(unsaid || tells ? [make("span", { className: "sr", textContent: `${unsaid ? ` The answer read from it: ${sentence(short(claim, 260))}` : ""}${tells ? ` The app’s description: ${(t => t.replace(/\s+[^.!?]*:\s*\.?$/, "") || t)(unsaid ? whole_(tells, 260) : tells)}` : ""}` })] : []), ...(shows ? [" ", make("details", tells ? { ariaHidden: "true" } : {}, make("summary", { textContent: "The app’s description" }), make("p", { textContent: in_full(shows) }))] : []));
    }
    if (got.near > 3 && !got.boxes.length && !loose.size) $("viewer-note").textContent = `This page is a scan: where on it the ${where.cited ? "cited" : "matching"} words stand is not known.`;
    if (loose.size) $("viewer-note").textContent = `This page is a scan: the ${where.cited ? "cited" : "matching"} words are in ${got.near === 1 ? "" : "or near "}the dashed area.`;  // beside the page, not over its text (ux-5: nurse, cook)
    if (vague) $("viewer-note").textContent = where.closest ? "The outline shows the part of this page that comes closest to your question. No line in it is sure to answer it." : "The outline shows the part of this page that matches your search.";
    marks.replaceChildren(...some.map((b, k) => make("div", { className: k >= blocks.length ? "line" : pics.has(String(b)) ? "pic" : loose.has(String(b)) ? "about" : vague ? "area" : faint.has(b) ? "faint" : "" })));
    place = () => some.forEach((b, k) => { const pad = marks.children[k]?.classList.contains("pic") ? 4 : marks.children[k]?.classList.contains("line") ? 1 : 2; [b[0] - pad, b[1] - pad, b[2] - b[0] + 2 * pad, b[3] - b[1] + 2 * pad].forEach((v, i) => {
      marks.children[k]?.style.setProperty(["left", "top", "width", "height"][i], `${v * (i % 2 ? img.clientHeight / height : img.clientWidth / width) + (i ? 0 : img.offsetLeft)}px`);
    }); });
    if (!some.length) return;  // nothing to point at
    const at_ = first < blocks.length ? first : Math.max(0, blocks.indexOf(around(lines[0])));
    $("passages").hidden = false; $("passages").classList.toggle("none", blocks.length < 2); $("next-mark").dataset.from = at_; at_passage(at_, blocks.length);  // counted from the one it opens at, which holds the value (ux-9: game master; ux-10: technician, trader)
    const to = marks.children[first], size_of = b => (b[2] - b[0]) * (b[3] - b[1]), from = lines.length ? blocks.length : 0;
    main_mark = some.length ? marks.children[some.reduce((m, b, k) => k >= from && size_of(b) > size_of(some[m]) ? k : m, from)] : null;
    // the page opens large enough to read the marked words: a line about 15 px high, at most 2.5 times (ux-3: nurse, keyboard, historian could not read the value)
    const sheet_ = $("sheet"), line = strong.find(b => b[3] > b[1]), unit = img.clientWidth / zoom / width;
    const wide = Math.max(Math.max(...some.map(b => b[2])) - Math.min(...some.map(b => b[0])), 1) * unit + 24, whole = $("sheet").clientWidth / wide;  // the whole marked passage stays in the width of the pane (ux-4: technician, nurse, trader)
    const tall = loose.size && !strong.length ? Math.min(2, whole, (sheet_.clientHeight - 24) / Math.max(1, (some[first][3] - some[first][1]) * unit)) : 0;  // a column of a newspaper, where the size of the letters isn't known (ux-10: historian)
    const fit = tall ? tall : !some.length || to?.classList.contains("pic") ? Math.max(LEAST, Math.min(1, ($("sheet").clientHeight - 48) / ((some[first][3] - some[first][1]) * unit))) : Math.min(whole, line ? 12.5 / ((line[3] - line[1]) * 0.8 * unit) : 12.5 / (11 * unit)), opens = fit < 1 && to?.classList.contains("pic") ? fit : fit < (width > 650 ? 1.1 : 1.4) ? 1 : fit;  // whole lines first, larger only when the words would be too small to read (ux-5: keyboard)
    // every marked place at once when they fit, even a little smaller; else the line with the value (ux-4: technician's torque stood below the fold)
    const sheet = $("sheet"), box = some.length ? [Math.min(...some.map(b => b[0])), Math.min(...some.map(b => b[1])), Math.max(...some.map(b => b[2])), Math.max(...some.map(b => b[3]))] : null;
    const all_fit = box ? Math.min(sheet.clientWidth / ((box[2] - box[0]) * unit + 24), sheet.clientHeight / ((box[3] - box[1]) * unit + 24)) : 0;
    const together = some.length > 1 && all_fit >= 1;
    aimed = together ? "all" : to; above = (got.heads || []).length ? Math.min(...got.heads.map(b => b[1])) / height : null;
    zoom_to(opens < 1 && !together && zoom === 1 ? opens : Math.min(2.5, Math.max(zoom, together ? Math.min(opens, all_fit) : opens)));  // a cited picture is seen whole first (ux-7: game master, collector: the detail lay below the edge)
    requestAnimationFrame(() => { if (shown === now) center(aimed); });  // once more after layout: the mark must not end at the bottom edge (ux-4: historian, cook)
  };
  $("viewer-note").textContent = "";
  const want = address(doc, page);
  if (img.getAttribute("src") === want && img.complete && img.naturalWidth) show();  // another place on the page that is open already
  else {  // a page that is still coming in is not shown half drawn, and the place is marked only once it is all there (ux-1: tenant, Astra and Opus)
    img.classList.add("waits"); $("sheet").scrollTop = $("sheet").scrollLeft = 0;
    img.onload = show; img.onerror = () => { img.onerror = null; img.classList.remove("waits"); if (d.closed) $("viewer-note").replaceChildren("This document is locked. Its pages are shown once you enter the password. ", key_(d)); else no_page(want); };
    img.src = want;
  }
}

// --- library
const sort = { by: "title", way: 1 }, fresh = new Set(), known = new Set(); let knew = false;  // known: the documents there were when the window opened  // fresh: added while the window was open; on top until the list is sorted
for (const th of document.querySelectorAll("th[data-sort]")) th.firstElementChild.onclick = () => {
  sorted(th.dataset.sort, th.ariaSort ? -sort.way : th.dataset.sort === "date" ? -1 : 1);  // dates: the newest first (ux-5: big library)
};
$("order").onchange = e => { const [by, way] = e.target.value.split(" "); sorted(by, +way); };
function sorted(by, way) {
  sort.by = by; sort.way = way;
  fresh.clear(); for (const d of state.docs) known.add(d.id);
  const same = `${by} ${way}`;
  $("order").value = [...$("order").options].some(o => o.value === same) ? same : "";
  library();
}
function arrows() {
  const on_top = $("order").querySelector("[data-new]"), some = state.docs.some(d => fresh.has(d.id)) || $("order").value === "new" && state.waiting.some(f => f.again);
  on_top.hidden = !some;
  if (some) $("order").value = "new"; else if ($("order").value === "new") { const same = `${sort.by} ${sort.way}`; $("order").value = [...$("order").options].some(o => o.value === same) ? same : ""; }  // no arrow while new documents stand on top in the order they came: the list is not in that order then (0.2.0-beta rehearsal)
  for (const th of document.querySelectorAll("th[data-sort]")) th.ariaSort = !some && th.dataset.sort === sort.by ? sort.way > 0 ? "ascending" : "descending" : null;
}
async function why(d, cell) {  // pages that say the same are one line, "Pages 1 to 4" (ux-3: bookkeeper read one sentence four times)
  const list = make("ul", { className: "why" }), runs = [];
  for (const p of await (await call(`api/problems?doc=${d.id}`)).json()) {
    const what = p.status === "image-only" ? "a picture without text: only what the app saw in it can be found" : p.status === "failed" ? "could not be read" : p.note === "read closely" ? "a scan, read with text recognition and checked again for its tables and numbers" : `a scan, read with text recognition${p.note ? ` (${p.note})` : ""}`;
    const r = runs.at(-1);
    if (r && r.what === what && r.to === p.page - 1) r.to = p.page; else runs.push({ from: p.page, to: p.page, what });
  }
  for (const r of runs) list.append(make("li", {}, make("button", { className: "link", textContent: r.from === r.to ? `Page ${r.from}` : `Pages ${r.from} to ${r.to}`, ariaLabel: `Open page ${r.from} of ${d.title}`, onclick: () => from_library(d.id, r.from) }), `: ${r.what}.`));
  const scans = runs.some(r => r.what.startsWith("a scan"));
  cell.closest("tr")?.after(make("tr", { className: "notes" }, make("td"), make("td", { colSpan: [...document.querySelectorAll("#list thead th")].filter(h => h.offsetWidth).length - 1 }, ...(list.children.length ? [list, ...(scans ? [make("p", { className: "step", textContent: "Text recognition can misread a letter or a number: check those on the page." })] : [])] : [make("p", { className: "step", textContent: "Every page was read." })]))));
  cell.append(" ", make("button", { className: "link", textContent: "Hide pages", ariaLabel: `Hide the pages of ${d.title}`, onclick: () => { open_.delete(d.id); library(); } }));
}
const can_pick = d => d.status !== "working";  // a file on its way has no box to tick, so "all" leaves it out too
function listed() {
  const words = $("filter").value.toLowerCase().split(/\s+/), which = $("which").value;
  const key = d => sort.by === "read" ? +d.read : d[sort.by] || "";
  for (const d of state.docs) if (d.status === "working" || knew && !known.has(d.id)) fresh.add(d.id);  // also one that was added too fast to be seen working (ux-3: student's file jumped into the alphabet)
  const blank = d => ["date", "kind"].includes(sort.by) && !d[sort.by];  // undated and undescribed documents go last, whichever way (ux-1: big library)
  const order = [...fresh], place = d => fresh.has(d.id) ? order.indexOf(d.id) : order.length;  // in the order they came, so that a finished row stays where it was (ux-4: first run)
  return state.docs.filter(d => !anew(d)).sort((a, b) => place(a) - place(b) || blank(a) - blank(b) || sort.way * (typeof key(a) === "number" && typeof key(b) === "number" ? key(a) - key(b) : String(key(a)).localeCompare(String(key(b)), undefined, { numeric: true }))).filter(d => words.every(w => `${d.title} ${d.kind} ${d.folder} ${d.file}`.toLowerCase().includes(w))
    && (!which || (which === "read" && d.read) || (which === "unread" && !d.read) || (which === "trouble" && trouble(d))));
}
const being = w => `${[share(w) ? `${share(w)}% ${state.working.path && again_of(w) ? "read" : "added"}` : again_of(w) ? "Being read again" : "Being added", remaining(w)].filter(Boolean).join(", ")}.\n${sentence(stage(w))}`;
const anew = d => state.waiting.some(f => f.again && f.file === d.file && f.path.startsWith(d.folder) && f.path.length === d.folder.length + 1 + d.file.length);
const again_of = w => state.docs.find(d => d.status === "working" && d.file === w.file)?.again || state.waiting.find(f => f.path === w.path)?.again;  // always two lines, so that nothing below them moves
const unread_yet = d => !state.search_only && d.status === "done" && !d.described, many_unread = () => state.docs.filter(unread_yet).length > 12;
const not_there = d => unread_yet(d) ? many_unread() ? "…" : "Still being read" : "";
const ready = d => d.status === "working" ? state.working.file === d.file ? being(state.working) : d.again ? "Waiting to be read again" : "Being added" : d.read && !state.search_only && !many_unread() && d.pictures_wait ? "Searchable; its pictures are still being read" : d.read && !many_unread() && unread_yet(d) ? "Searchable; its kind and date are still being read" : d.read ? "Ready" : !many_unread() && unread_yet(d) ? "Text ready; its kind and date are still being read" : "Ready, left out";  // what is still read about it stands above the list
let covers = false;
function cover(d) {
  const item = make("li", { className: [picked.has(d.id) && "on", !d.read && "out"].filter(Boolean).join(" ") });
  const box = make("input", { type: "checkbox", className: "tick", checked: picked.has(d.id), ariaLabel: `Select ${d.title}`, onchange: e => { e.target.checked ? picked.add(d.id) : picked.delete(d.id); item.className = e.target.checked ? "on" : ""; counted(); } });
  const read = use_switch(d);
  box.dataset.key = `pick-${d.id}`; read.dataset.key = `read-${d.id}`;
  const open = make("button", { className: "cover", title: d.about, disabled: d.status !== "done", onclick: () => from_library(d.id) },
    d.status === "done" ? make("img", { src: `api/cover?doc=${d.id}&sum=${d.sum}&key=${pass.pictures}`, loading: "lazy", alt: "" }) : make("span", { className: "none", textContent: locked(d) ? "Locked" : d.status === "failed" ? "Not readable" : "Being added" }), make("strong", { textContent: d.title }));
  open.dataset.key = `open-${d.id}`;
  const bad = trouble(d);
  if (d.status !== "working") item.append(make("label", { className: "pick" }, box, " Select"));  // above the cover, as in the list at the start of the row (ux-10: big library, student, all three)
  item.append(open, make("small", { className: bad ? "bad" : "", textContent: bad || [d.kind, d.date && day(d.date).replaceAll(" ", "\u00a0"), d.pages && `${d.pages}\u00a0${d.pages === 1 ? "page" : "pages"}`, d.status === "working" && "being added", unread_yet(d) && !many_unread() && "pictures and dates still being read"].filter(Boolean).join(", ") }),
    make("small", { className: "file", textContent: `${d.folder.split(/[\\/]/).at(-1)} / ${d.file}` }), ...(d.status === "done" || locked(d) ? [make("div", { className: "foot" }, ...(d.status === "done" ? [read] : []), ...(locked(d) ? [key_(d)] : []))] : []));  // as in the list (ux-7: student, two panelists, went back to the list to see and change it)
  return item;
}
const look = on => { covers = on; $("as-covers").ariaPressed = String(on); $("as-list").ariaPressed = String(!on); $("covers").hidden = !on; $("list").hidden = on; $("all-covers").hidden = !on; library(); };
const locked = d => d.closed || d.status === "failed" && /needs a password/.test(d.note || "");
const advice = note => /needs a password/.test(note || "") ? "it needs a password." : note;
const key_ = d => make("button", { className: "link", textContent: "Enter password…", ariaLabel: `Enter the password of ${d.file}`, onclick: () => {
  $("unlock").dataset.id = d.id;
  $("unlock-title").textContent = `“${short(d.file, 60)}” needs a password`;
  $("unlock-word").value = $("unlock-said").textContent = "";
  $("unlock-others").checked = $("unlock-show").checked = false; $("unlock-word").type = "password"; $("unlock-more").hidden = !state.docs.some(o => o.id !== d.id && locked(o));
  $("unlock").showModal();
} });
const trouble = d => d.status === "failed" ? `Could not be read: ${advice(d.note)}` : d.page_status.failed ? `${d.page_status.failed} of ${d.pages} pages could not be read` : "";
const queue_shown = f => {  // a file on its way stands in the list where it will belong, never under problems (ux-4: bookkeeper)
  const which = $("which").value, words = $("filter").value.toLowerCase().split(/\s+/);
  return words.every(w => `${f.file} ${f.again || ""}`.toLowerCase().includes(w)) && (!which || (which === "read" && f.read !== false) || (which === "unread" && f.read === false));
};
const was = new Map();  // what is known of each file, for its row while it is read again (ux-8: student, all three: kind and pages vanished)
function library() {
  for (const d of state.docs) if (d.status === "done") was.set(`${d.folder}/${d.file}`, { kind: d.kind, date: d.date, pages: d.pages });
  const docs = listed().map(d => d.status === "working" && d.again ? { ...d, ...was.get(`${d.folder}/${d.file}`) } : d), held = document.activeElement?.dataset?.key; arrows();
  const words = $("filter").value.toLowerCase().split(/\s+/), queued = state.waiting.filter(queue_shown);
  const waits = f => f.path === state.working.path ? being(state.working) : state.disk ? "Paused until there is disk space." : state.short ? state.short.memory ? "Paused until there is enough memory." : "Paused." : "Waiting";
  const drop = f => make("button", { className: "link", textContent: dropped.has(f.path) ? "Stopping…" : again_of(f) ? "Cancel" : "Cancel adding", disabled: dropped.has(f.path), ariaLabel: again_of(f) ? `Cancel reading ${f.file} again` : `Cancel adding ${f.file}`,
    title: again_of(f) ? "The document then stays in the library as it was read before" : "", onclick: () => { dropped.add(f.path); library(); post("api/cancel", { path: f.path }).then(refresh); } });
  for (const p of dropped) if (p !== state.working.path && !state.waiting.some(f => f.path === p)) dropped.delete(p);
  const first = docs.filter(d => fresh.has(d.id)).length, at = (all, more) => [...all.slice(0, first), ...more, ...all.slice(first)];  // what was just added, what is being added, then what waits
  $("covers").replaceChildren(...(covers ? at(docs.map(cover), queued.map(f => make("li", { className: "queued" }, make("span", { className: "none", textContent: waits(f) }), make("strong", { textContent: f.again || f.file }), make("div", { className: "foot" }, soon_switch(f.read, f.path, f.file)), drop(f)))) : []));
  for (const k of ["kind", "date"]) $("list").classList.toggle(`no-${k}`, !state.docs.some(d => d[k]));  // an empty column only takes room; a filter doesn't move the columns (ux-4: bookkeeper)
  $("docs").replaceChildren(...at((covers ? [] : docs).map(d => {
    const box = make("input", { type: "checkbox", checked: picked.has(d.id), ariaLabel: `Select ${d.title}`, onchange: e => { e.target.checked ? picked.add(d.id) : picked.delete(d.id); counted(); } });
    const busy = d.status === "working", use = use_switch(d, true);
    box.dataset.key = `pick-${d.id}`; use.dataset.key = `read-${d.id}`;
    const bad = trouble(d), name = make("button", { className: "name", textContent: d.status === "working" ? d.again || d.file : d.title, disabled: d.status !== "done", onclick: () => from_library(d.id) });
    name.dataset.key = `open-${d.id}`;
    return make("tr", { className: d.read ? "" : "out" }, make("td", {}, busy ? not_yet() : box), make("th", { scope: "row", title: d.about }, name, ...old_note(d.id), make("small", { textContent: `${d.folder.split(/[\\/]/).filter(Boolean).at(-1) || ""} / ${d.file}`, title: `${d.folder}/${d.file}` }), ...(d.status === "failed" ? [make("small", { className: "bad", textContent: sentence(bad) })] : [])), make("td", d.kind ? { textContent: d.kind } : { className: "none", textContent: not_there(d), ariaLabel: d.status === "done" && !d.described ? "not described yet" : "no kind", title: d.status === "done" && !d.described ? "Not described yet: the app does this when the computer is idle" : "" }),
      make("td", d.date ? { textContent: day(d.date) } : { className: "none", textContent: not_there(d), ariaLabel: d.status === "done" && !d.described ? "date not read yet" : "no date" }),  // left blank, not words or dashes in every row (ux-3, ux-4: big library)
      make("td", { className: "num", textContent: d.pages || (state.working.file === d.file && state.working.pages) || "" }), busy ? dash(d.read, `${d.folder}/${d.file}`, d.file) : d.status === "failed" ? make("td") : make("td", {}, use),
      busy ? make("td", {}, `${ready(d)} `, ...(state.working.file === d.file ? [drop(state.working)] : [])) : d.status === "failed" ? make("td", { className: "bad" }, locked(d) ? "Locked " : "Not readable ", ...(locked(d) ? [key_(d)] : []), make("button", { className: "link", textContent: "Remove", ariaLabel: `Remove ${d.file} from the library`, onclick: () => remove_([d.id]) })) : state_(d, bad, bad || ready(d)));  // the reason stands under the name, where there is room (ux-6: bookkeeper)
  }), (covers ? [] : queued).map(f => make("tr", { className: "queued" }, make("td", {}, not_yet()), make("th", { scope: "row", textContent: f.again || f.file }, make("small", { textContent: `${f.path.split(/[\\/]/).at(-2) || ""} / ${f.file}` })), ...(k => [make("td", { textContent: k?.kind || "" }), make("td", { textContent: k?.date ? day(k.date) : "" }), make("td", { className: "num", textContent: k?.pages || "" })])(f.again && was.get(f.path.replace(/[\\/]([^\\/]*)$/, "/$1"))), dash(f.read, f.path, f.file), make("td", { className: state.disk || state.short ? "paused" : "" }, `${waits(f)} `, drop(f))))));
  if (held) document.querySelector(`[data-key="${held}"]`)?.focus({ preventScroll: true });  // the list was drawn anew
  const any = state.docs.length + state.waiting.length;
  for (const id of ["bulk", "look"]) $(id).hidden = !any;  // nothing to filter yet (ux-5: first run)
  $("empty").hidden = docs.length + queued.length > 0;
  $("empty").textContent = !any ? "No documents yet. Add a folder of PDFs to start. Everything stays on this computer." : $("which").value === "trouble" && !words[0] ? `No document has problems${coming().length ? " so far. Files that are still being added are checked when they are read" : ""}.` : "No document fits this filter.";
  if (any && ($("which").value || words[0]) && able()) $("empty").append(" ", make("button", { className: "link", textContent: `Show all ${able()} documents`, onclick: () => { $("which").value = $("filter").value = ""; flash.until = 0; library(); $("filter").focus(); } }));  // (ux-10: bookkeeper)
  $("list").hidden = covers || !(docs.length + queued.length);  // no table head over nothing
  $("folders").replaceChildren(...state.folders.map(f => make("li", {}, `Watching ${/^[A-Za-z]:/.test(f) ? f.replaceAll("/", "\\") : f} for new and changed PDF files. `, make("button", { className: "link", textContent: "Stop watching", ariaLabel: `Stop watching ${f}`, onclick: () => { unwatched.add(f); post("api/unwatch", { folder: f }).then(refresh); } }))),
    ...[...unwatched].filter(f => !state.folders.includes(f)).map(f => make("li", { role: "status" }, `No longer watching ${/^[A-Za-z]:/.test(f) ? f.replaceAll("/", "\\") : f}. The documents from it stay in the library${state.waiting.length ? ", and files from it that were waiting are still added" : ""}. `,  // what stopping does, and the way back (ux-3: first run)
      make("button", { className: "link", textContent: "Watch it again", onclick: () => { unwatched.delete(f); post("api/add", { paths: [f], watch: true }).then(refresh); } }))));
  counted();
}
function state_(d, bad, text) {
  if (d.closed) return make("td", {}, "Ready, but locked: its pages are shown once you enter the password. ", key_(d));
  const cell = make("td", { className: bad ? "bad" : "", textContent: text });
  if (d.status === "done" && (bad || d.page_status.ocr || d.page_status["image-only"])) {
    const more = make("button", { className: "link", textContent: bad || !d.page_status.ocr ? "Which pages" : `${d.page_status.ocr} scanned ${d.page_status.ocr === 1 ? "page" : "pages"}`, onclick: () => { more.remove(); open_.add(d.id); why(d, cell); } });
    if (open_.has(d.id)) why(d, cell); else cell.append(" ", more);
  }
  return cell;
}
const setting = new Map();
const with_setting = () => { for (const d of state.docs) if (setting.has(d.id)) d.read = setting.get(d.id); };
async function set_read(ids, read) {
  for (const id of ids) setting.set(id, read);
  with_setting(); if (!$("library").hidden) library();
  try { await post("api/read", { ids, read }); await refresh(); }
  finally { for (const id of ids) if (setting.get(id) === read) setting.delete(id); }
}
const use_switch = (d, row) => {  // a switch, not a second checkbox: one meaning per box in a row (ux-1: student, researcher, first run)
  const b = make("button", { className: `use${d.read ? " on" : ""}`, role: "switch", ariaChecked: String(!!d.read), ariaLabel: row ? "In answers" : `In answers: ${d.title}`, ariaDescription: row ? d.title : "",  // in the table the row's heading says the title (ux-8: screen reader, all three)
   
    title: d.read ? "Used in answers. Click to leave it out, for a book that you haven't read yet." : "Left out of answers. Click to use it.",
    textContent: d.read ? row ? "" : "In answers" : "Left out", onclick: () => set_read([d.id], !d.read) });
  b.dataset.key = `read-${d.id}`;
  return b;
};
const not_yet = () => make("input", { type: "checkbox", disabled: true, ariaLabel: "Can be selected when it has been added", title: "Can be selected when it has been added" });
const soon_switch = (read, path, file) => make("button", { className: `use soon${read === false ? "" : " on"}`, role: "switch", ariaChecked: String(read !== false), ariaLabel: `In answers once added: ${file}`,
  title: read === false ? "It will be left out of answers once it is added. Click to use it." : "It will be used in answers once it is added. Click to leave it out, for a book that you haven't read yet.",
  textContent: read === false ? "Left out" : "Will use", onclick: () => post("api/read_waiting", { path, read: read === false }).then(refresh) });
const dash = (read, path, file) => make("td", {}, soon_switch(read, path, file));
const open_ = new Set(), dropped = new Set(), unwatched = new Set();  // documents whose pages are listed; files that the user doesn't want after all
let batch = null;  // files that were added together: one line says what became of them all (ux-6: bookkeeper found it in three places)
const began = () => ({ n: 0, bad: [], before: new Set(state.docs.map(d => d.id)), at: Date.now() / 1000 - 1 });
function outcome() {
  if (!batch?.n) return "";
  const now = state.docs.filter(d => !batch.before.has(d.id) && !d.again), n = s => now.filter(d => d.status === s).length;
  const same = state.log.filter(l => l.good === "same" && l.at > batch.at).length, added = n("done"), failed = n("failed"), some = k => `${k} ${k === 1 ? "document" : "documents"}`;
  if (state.working.file && !state.working.later || state.waiting.length || added + failed + same < batch.n) return "";
  if (!added && !failed && !batch.bad.length) { batch = null; if (flash.adding) flash.until = 0; return ""; }  // the notice above the list says it already; the counts stay (ux-10: student, all three)
  return [`${sentence([added && `${some(added)} added`, failed && `${added ? failed : some(failed)} could not be read`, same && `${added || failed ? same : some(same)} already in the library`].filter(Boolean).join(", "))}`, ...batch.bad].join(" ");
}
for (const e of ["input", "change", "click"]) addEventListener(e, x => { if (e !== "click" || x.target.closest?.("#bulk, #acting, #docs, #covers, thead, #notice")) { batch = null; if (flash.adding && !at_work()) flash.until = 0; } }, true);  // the line goes back to the counts when the list is used
const flash = { text: "", until: 0 };  // what was just done, said for a few seconds where the counts stand
const several = () => document.querySelectorAll("#docs input:not(:disabled), #covers input:not(:disabled)").length > 1;  // enough to tick for doing something with several at once
const at_work = () => !!(state.working.file && !state.working.later || state.waiting.length);
const said = (text, undo = null) => { flash.text = text; flash.undo = undo; flash.adding = /^Adding /.test(text); flash.seen = false; flash.until = Date.now() + 9000; counted(); setTimeout(counted, 9100); };
function counted() {
  for (const id of [...picked]) if (!state.docs.some(d => d.id === id)) picked.delete(id);
  const bad = state.docs.filter(d => d.status === "failed").length, again = coming(true).filter(f => state.waiting.some(w => w.file === f && w.again) || state.docs.some(d => d.file === f && d.again)).length, adding = coming(true).length - again;
  const extra = state.waiting.filter(f => !state.docs.some(d => d.status === "working" && d.file === f.file));  // files on their way that have no row of their own yet
  const out_n = state.docs.filter(d => d.status === "done" && !d.read).length;  // (ux-8: student, all three)
  const total = state.docs.filter(d => !anew(d)).length + extra.length, shown_n = listed().length + extra.filter(queue_shown).length;  // the counts are of the rows that the list shows (ux-4: student saw "0 of 71 shown" over one row)
  const sum = [shown_n !== total && `${shown_n} of ${total} shown`, shown_n === total && total !== able() && `${total} documents`, `${able() - out_n} can be searched`, out_n && `${out_n} left out`, bad && `${bad} could not be read`, adding && `${adding} ${state.disk || state.short ? "paused" : "being added"}`, again && `${again} being read again`].filter(Boolean).join(", ");  // a file that could not be read is not counted as searchable (ux-3: bookkeeper)
  const done_ = outcome(), pending = detailed_left();
  if (flash.adding && (done_ || flash.seen || at_work())) flash.until = 0;  // the counts say it, and go on counting (ux-7: first run, all three)  // "Adding 1 file…" came back after the line that said what became of it (ux-7: student, bookkeeper)
  flash.seen ||= at_work();
  const says = Date.now() < flash.until && !done_;
  $("picked").classList.toggle("working", says && !!flash.adding);
  if (says && flash.undo) { if ($("picked").dataset.says !== flash.text) $("picked").replaceChildren(make("strong", { textContent: flash.text }), make("button", { className: "link", textContent: "Undo", onclick: () => { const back = flash.undo; flash.until = 0; flash.undo = null; back(); } })); }  // drawn once: the focus may be on it
  else if (says) $("picked").replaceChildren(make("strong", { textContent: flash.text }));
  else if (!picked.size || done_) $("picked").replaceChildren(...(state.docs.length ? [make("strong", { textContent: done_ && !picked.size ? done_ : `${sum}.` }), picked.size ? `${picked.size} selected` : state.docs.some(d => fresh.has(d.id)) && state.docs.length > 1 && !["date", "kind"].includes(sort.by) && !$("which").value && !$("filter").value ? `Newly added documents are at the top, the rest are sorted by ${{ title: "title", pages: "number of pages", read: "use in answers" }[sort.by] || sort.by}.` : pending && ["date", "kind"].includes(sort.by) && listed().some(unread_yet) ? `The ${sort.by} is still being read in ${pending}, so this order is not complete yet.` : !covers && many_unread() && !done_ ? "“…” in the list: kind and date are not read yet." : several() && !done_ ? "Tick documents to change or remove several at once." : ""] : []));
  else $("picked").replaceChildren(make("strong", { textContent: `${picked.size} selected` }));
  $("picked").dataset.says = says ? flash.text : "";
  $("list-caption").textContent = "Documents in the library";
  for (const b of ["mark-read", "mark-unread", "again", "remove"]) $(b).hidden = !picked.size;
  const docs = listed().filter(can_pick);
  $("all").disabled = !docs.length;
  $("all").checked = docs.length > 0 && docs.every(d => picked.has(d.id)); $("every").checked = $("all").checked; $("every").disabled = $("all").disabled;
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
let paused = "", freed = null;  // what waits for disk space; once there is space a short message says that it goes on (ux-9: trouble)
const gone = new Set(), unfolded = new Set(), opened = Date.now() / 1000, told_bad = new Set();  // told_bad: unreadable documents that were known or whose message was closed  // good news that was closed, messages whose details are shown
// Every message has a line that says what is the matter and a line that says what to do, always in the same order, so that nothing moves while one of them changes.
let brief = false;
function problems() {
  const rows = [], p = state.problem, t = state.trouble || {}, trying = state.loading || Date.now() - pressed < 1200;
  if (!state.disk) { if (paused && at_work()) freed = { at: Date.now() / 1000, what: paused }; paused = ""; }
  if (state.disk || freed && Date.now() / 1000 - freed.at > 15) freed = null;
  if (state.disk) {
    const n = state.waiting.length, what = n === 1 ? state.waiting[0].file : `${n} documents`, drive = state.drive ? `drive ${state.drive.replace(":", "")}` : "the disk with your library", need = gb(Math.max(1e8, state.disk.need - state.disk.free));
    paused = n ? what : "";
    const one = n === 1 && state.waiting[0];  // a single file can be given up from here, on every tab (ux-5, ux-9: trouble)
    rows.push({ topic: "disk", about: "Disk", storage: true, cancel: one && { path: one.path, file: one.file, stopping: dropped.has(one.path) }, list: n > 1 && $("library").hidden, title: n ? `Adding ${what} is paused: ${drive} is nearly full` : `${drive[0].toUpperCase()}${drive.slice(1)} is nearly full`, act: `Free about ${need} on ${drive}.${n ? " Adding then continues automatically." : ""}`,
      more: `Delete files that you don't need, or move them to another drive. ${gb(state.disk.need)} must be free, and ${gb(state.disk.free)} is free now. Deleted files only make room when they are gone from the ${mac ? "trash" : "Recycle Bin"}, too: look through it before you empty it. Searching goes on working.` });
  }
  if (!state.disk && state.short) {
    const n = state.waiting.length, one = n === 1 && state.waiting[0];
    if (n) rows.push({ topic: "short", about: "Adding", cancel: one && { path: one.path, file: one.file, stopping: dropped.has(one.path) }, title: `Adding ${one ? one.file : `${n} documents`} is paused: ${state.short.memory ? "not enough memory is free" : "the part that searches does not start"}`,
      act: `${state.short.do} Adding then continues automatically.`, more: `${state.short.why} The files stay in the list. The app tries again every half minute.` });
  }
  if (p === "server") rows.push({ topic: "answers", title: "This installation is not complete", act: "Install PDF Library again. Your documents are kept.", more: "The part that runs the language model (llama-server) is missing." });
  else if (p === "gpu") rows.push({ topic: "answers", about: "Graphics card", title: t.title, act: t.do, more: t.why });
  else if (p === "search") rows.push({ topic: "answers", title: "Searching doesn't work at the moment", act: t.do, more: t.why });
  else if (trying && (p === "answers" || state.tries.length)) rows.push({ topic: "answers", busy: true, title: "Getting ready to write answers…", act: "This can take a minute or two. You can go on searching." });
  else if (p === "answers") {
    const card = t.free != null && t.retry, at = state.tries.length > 1 && Date.now() / 1000 - state.tries.at(-1) < 20 && clock(state.tries.at(-1)), kind = card ? "graphics memory" : "memory";
    const users = t.users || [], enough = users.length && t.need && users[0][1] >= t.need - (t.free || 0);  // closing the first one is enough
    const first = users.length ? enough ? users[0][0] : either(users.map(u => u[0])) : "", how = first ? `Close ${first}` : `Close a game or another program that uses ${card ? "the graphics card" : "much memory"}`;
    rows.push({ topic: "answers", about: "Memory", retry: t.retry, title: !t.need ? "The app can't write answers right now" : users.length && enough ? `Close ${users[0][0]} to get written answers` : `No written answers: not enough ${kind} is free`,
      checked: at && (t.need ? `Checked at ${at}: still not enough ${kind}.` : `Tried at ${at}: it didn't work.`), act: t.need ? `${users.length && enough ? `It is using the ${kind} that writing needs. Written answers come back automatically once it is closed.` : `${how}, and written answers come back automatically.`}${able() ? " You can still search your PDFs." : " Your PDFs can be searched as soon as they are added."}` : t.do,
      more: t.need ? `Writing needs about ${Math.round(t.need / 1e9)} GB of ${kind}${t.free != null ? `, and ${gb(t.free)} is free now` : ""}.${users.length ? ` ${users.map(([name, size]) => `${name} uses ${gb(size)}`).join(", ")}.` : ""} If no other program is open, save your work and restart the computer.` : t.why });
  }
  const same = state.log.filter(l => l.good === "same" && l.at > opened - 15 && Date.now() / 1000 - l.at < 30 && !gone.has(l.at));  // read by then; it doesn't stay over everything that follows (ux-3: student)
  const unreadable = state.docs.filter(d => d.status === "failed" && !told_bad.has(d.id));  // a file added now that could not be read says so, also where the library isn't open (ux-3: bookkeeper)
  if (unreadable.length) rows.push({ topic: "unreadable", dismiss: () => unreadable.forEach(d => told_bad.add(d.id)), problems: true,
    title: unreadable.length === 1 ? `${unreadable[0].file} could not be read` : `${unreadable.length} files could not be read`,  // "added" was wrong: they stand in the list below (ux-10: bookkeeper)
    act: !$("library").hidden ? `The list below says why${unreadable.length === 1 && !locked(unreadable[0]) ? "" : " and what to do"}.` : unreadable.length === 1 ? sentence(advice(unreadable[0].note) || "it could not be read.") : `${both(unreadable.slice(0, 4).map(d => d.file))}${unreadable.length > 4 ? ` and ${unreadable.length - 4} more` : ""}. The library lists them with the reason.${batch?.n && outcome() ? (k => k ? ` ${k === 1 ? "The other file was" : `The other ${k} files were`} added.` : "")(state.docs.filter(d => !batch.before.has(d.id) && !d.again && d.status === "done").length) : ""}` });
  if (same.length) rows.push({ topic: "same", good: same.at(-1).at, info: true, title: same.length === 1 ? same[0].text.replace(": already", " is already") : `${same.length} files are already in the library`, act: "The content is the same, so nothing was added again." });
  for (const l of state.log) if (l.good === "answers" && l.at > opened - 15 && !gone.has(l.at) && !rows.some(r => r.topic === l.good)) rows.push({ topic: l.good, good: l.at, title: l.text.replace(/\.$/, ""), act: !(last && !none && !$("turns").children.length) ? "You can ask a question now." : $("ask").hidden ? `You can get an answer to “${short(last, 60)}” now.` : `Press Get answer to have “${short(last, 60)}” answered.` });
  for (const l of state.log) if (l.good === "moved" && !gone.has(l.at) && !rows.some(r => r.topic === "moved")) rows.push({ topic: "moved", good: l.at, title: "The library has moved", act: l.text });
  if (Date.now() - lost_page < 30000) rows.push({ topic: "lost-page", info: true, dismiss: () => { lost_page = 0; }, title: "This page can’t be opened from here any more", act: "Its document was removed or read again since. Ask again to get to the page." });
  if (freed) rows.push({ topic: "freed", good: freed.at, title: "There is enough disk space again", act: `Adding ${freed.what} continues.` });
  if (state.lost) rows.push({ topic: "lost", title: `Your library is in ${state.lost}, which is not there now`, act: "Connect the drive that holds it, then close the app and open it again. Until then this window shows an empty library." });
  if (state.moving?.what === "failed" && !gone.has("move-failed")) rows.push({ topic: "move", dismiss: () => gone.add("move-failed"), title: "The library could not be moved", act: state.moving.error });
  for (const k of unfolded) if (!rows.some(r => r.topic === k && r.more)) unfolded.delete(k);
  for (const r of rows) seen_at[r.topic] ??= ++seen_at.n;  // a new message goes below the others, so that no button moves away under the pointer
  for (const k in seen_at) if (k !== "n" && !rows.some(r => r.topic === k)) delete seen_at[k];
  const last_of = topic => Math.max(...rows.filter(r => r.topic === topic).map(r => r.good || Infinity));
  const memory = rows.find(r => r.topic === "answers" && !r.good);
  if (!memory) brief = false; else brief ||= rows.some(r => r !== memory && !r.good && seen_at[r.topic] > seen_at.answers);  // and stays short: it jumped when the other problem was over
  if (brief) { const said = memory.act.split(/(?<=\.)\s+/); if (said.length === 3) memory.act = said[1]; delete memory.checked; }  // a newer problem is the one to read (ux-11: fault cases)
  return rows.filter(r => !r.good || r.good === last_of(r.topic)).sort((a, b) => seen_at[a.topic] - seen_at[b.topic]).map(r => ({ ...r, all: unfolded.has(r.topic) }));
}
function tell(rows, bad) {
  const offer = $("ask").hidden && last && state.ready.answers && !$("turns").children.length && !none ? last : "";
  const now = JSON.stringify([rows, bad, offer, $("which").value]);
  if (now === drawn_notice) return;
  drawn_notice = now;
  const held = $("notice").contains(document.activeElement) && (document.activeElement.id || "notice");
  $("notice").hidden = !rows.length; $("notice").className = bad ? "bad" : "";
  $("notice").replaceChildren(...rows.map(r => {
    const again = () => { pressed = Date.now(); post("api/retry", {}).then(refresh); tell(problems()); setTimeout(refresh, 1300); };
    const more = () => { r.all ? unfolded.delete(r.topic) : unfolded.add(r.topic); bad ? tell(closing(), true) : tell(problems()); };
    return make("div", { className: `row ${r.info ? "info" : r.good ? "good" : r.busy ? "busy" : ""}` }, make("span", { className: "sign", ariaHidden: "true", textContent: r.info ? "i" : r.good && !r.dismiss ? "✓" : r.busy ? "" : "!" }),
      make("div", {}, make("strong", { textContent: r.title }), make("p", {}, r.act, ...(r.checked ? [" ", make("span", { className: "checked", textContent: r.checked })] : [])), ...(r.then ? [make("p", {}, r.then)] : []), ...(r.all && r.more ? [make("p", { className: "more", textContent: r.more })] : [])),
      make("span", { className: "acts" }, ...(r.more ? [make("button", { id: `more-${r.topic}`, className: "link", textContent: r.all ? "Less" : r.about ? `${r.about} details` : "Details", ariaLabel: `${r.all ? "Less" : "Details"}: ${r.title}`, ariaExpanded: String(r.all), onclick: more })] : []),
        ...(r.good && r.topic === "answers" && offer ? [make("button", { id: "offer", textContent: "Get answer", ariaLabel: `Get an answer to “${offer}”`, onclick: () => { tab("ask"); $("q").value = offer; ask(offer); } })] : []),
        ...(r.cancel ? [make("button", { id: "cancel-paused", textContent: r.cancel.stopping ? "Stopping…" : "Cancel adding", disabled: r.cancel.stopping, ariaLabel: `Cancel adding ${r.cancel.file}`,
          onclick: () => { dropped.add(r.cancel.path); tell(problems()); post("api/cancel", { path: r.cancel.path }).then(refresh); } })] : []),
        ...(r.storage && state.storage ? [make("button", { id: "storage", textContent: "Open storage settings", onclick: () => post("api/storage", {}).catch(() => {}) })] : []),
        ...(r.list ? [make("button", { id: "show-paused", className: "link", textContent: "Show in library", onclick: () => tab("library") })] : []),
        ...(r.problems ? [make("button", { id: "show-problems", className: "link", hidden: $("which").value === "trouble" && !$("library").hidden, textContent: "Show problems", onclick: () => { r.dismiss(); $("which").value = "trouble"; tab("library"); } })] : []),
        ...(r.dismiss ? [make("button", { id: `close-${r.topic}`, className: "x", textContent: "×", ariaLabel: `Close the message: ${r.title}`, onclick: () => { r.dismiss(); tell(problems()); } })] : []),
        ...(r.retry ? [make("button", { id: "retry", textContent: r.about === "Memory" ? "Check memory again" : "Try again now", onclick: again })] : []),
        ...(r.good ? [make("button", { id: `close-${r.topic}`, className: "x", textContent: "×", ariaLabel: `Close the message: ${r.title}`, onclick: () => { if (r.topic === "freed") freed = null; for (const l of state.log) if (l.good === r.topic) gone.add(l.at); tell(problems()); } })] : [])));
  }));
  if (held) ($(held) || $("notice")).focus();
}

const STAGES = { reading: [0, 50], indexing: [50, 35], pictures: [85, 15] };  // one figure for the whole document, which only goes up
const share = w => { const [from, part] = STAGES[w.what] || [0, w.later ? 100 : 0]; return w.total ? Math.round(from + part * w.done / w.total) : from; };
const stage = w => w.what === "reading" && w.done === w.total ? "preparing it for search" : ({ opening: "opening the file", reading: `reading page ${w.done} of ${w.total}`, indexing: "preparing it for search", pictures: `looking at picture ${w.done} of ${w.total}` })[w.what] || "";
const sentence = s => s && `${s[0].toUpperCase()}${s.slice(1).replace(/\.$/, "")}.`;
let pace = {};  // when the document that is being added was first seen, and how far it was
const in_words = left => left < 50 ? "less than a minute left" : left < 100 ? "about a minute left" : left < 5400 ? `about ${Math.round(left / 60)} minutes left` : `about ${Math.round(left / 3600)} hours left`;
function remaining(w) {  // what is left, judged by how fast it went so far
  if (!w.file || w.later || !w.total) return "";
  const now = share(w), at = Date.now() / 1000;
  if (pace.path !== w.path || now < pace.from) pace = { path: w.path, from: now, at, text: "" };
  if (now - pace.from >= 10 && at - pace.at > 6 && now !== pace.now) { const left = (at - pace.at) * (100 - now) / (now - pace.from); pace.now = now; pace.text = in_words(left); }
  return pace.text;
}
const detailed_left = () => { const n = state.search_only ? 0 : state.docs.filter(d => d.status === "done" && !d.described).length;  // also while it waits for its turn: with the list sorted by date the line was gone, and the order looked complete (ux-10: big library, all three)
  return n ? `${n} ${n === 1 ? "document" : "documents"}` : ""; };
const detailed = () => { const all = state.docs.filter(d => d.status === "done"); return `${all.filter(d => d.described).length} of ${all.length}`; };
let slow = {};  // how fast the reading in the background goes; nothing is said before three documents are done (ux-7)
function detailed_time(w) {
  const n = state.docs.filter(d => d.status === "done" && d.described).length, left = able() - n, at = Date.now();
  if (!w.later || slow.n === undefined || n < slow.n || slow.all !== able()) { slow = { n, at, all: able(), now: n }; return ""; }
  if (n > slow.now) { slow.now = n; slow.each = (at - slow.at) / (n - slow.n) / 1000; }
  return n - slow.n >= 3 && left ? `, ${in_words(slow.each * left)}` : "";
}
const aligning = w => w.what === "aligning scans";  // once after an update, for libraries with scans
let to_come = 0, to_add = 0;
const next_up = () => {
  const f = state.waiting[0] || state.docs.find(d => d.status === "working");
  return state.queue === 1 && f ? `${f.again ? "Reading again:" : "Adding"} ${f.again || f.file}, next in line` : `Adding ${state.queue} files, next in line`;
};
const doing = w => w.later && state.queue ? next_up() : aligning(w) && !detailed_left() ? "Searchable now. Improving the highlights on scanned pages" : w.later ? `Searchable now. Pictures, kinds and dates read: ${detailed()} documents${detailed_time(w)}` : `${again_of(w) ? "Reading again:" : "Adding"} ${to_come > 1 && !again_of(w) ? `${to_come - state.queue} of ${to_come}: ` : ""}${again_of(w) || w.file}${share(w) ? `, ${share(w)}%` : "…"}`;  // (ux-4: student read "Adding" for a re-read)
function stopped(on) {  // nothing in the window works any more, and it must not look as if it did
  document.body.classList.toggle("stopped", on);
  for (const e of document.querySelectorAll("header, main")) e.inert = on;
}
const closing = () => {
  if (outside) return [{ topic: "stopped", all: unfolded.has("stopped"), title: "This page is not connected to your library", act: "Close it and open PDF Library again. It opens a page of its own.",
    then: "Your library is safe. Only the page that the app opens itself can show it.", more: "An address of the app works once, or as long as the app that it came from is running." }];
  const left = coming(), what = left.length === 1 ? left[0] : `${left.length} documents`;
  return [{ topic: "stopped", all: unfolded.has("stopped"), title: "The app has stopped", act: `Close this window and open PDF Library again ${mac ? "from Applications" : "from the Start menu"}.`,
    then: `Your library is safe.${left.length ? ` Adding ${what} continues when you open the app again.` : ""} You can still read this list, but not search or open documents.`,
    more: `The program behind this window has been closed or has ended because of a fault. If it stops again, restart the computer. What it did last is written in the files ending in .log in ${state.home || "the library folder"}.` }];
};
function show_moving(m) {  // the library is closed while it moves: the window says how far it is, and nothing else can be done
  const box = $("moving"), first = box.hidden;
  box.hidden = false; for (const e of document.querySelectorAll("header, main")) e.inert = true;
  $("moving-bar").value = m.total ? m.done / m.total : 0;
  $("moving-state").textContent = `${({ stopping: "Pausing the app…", copying: "Copying", checking: "Checking the copy…", cleaning: "Deleting the old copy…" })[m.what] || ""}${m.what === "copying" ? ` ${bytes(m.done)} of ${bytes(m.total)} to ${m.to}.` : ""}`;
  if (first) box.focus();
}
let polls = 0, newest = 0, outside = false;
async function refresh() {
  const poll = ++polls;
  try {
    outside = false;
    const answer = await call("api/state");
    outside = answer.status === 403;
    if (outside) throw new Error("not signed in");
    if (!answer.ok) return;
    const now = await answer.json();
    if (poll < newest) return;
    newest = poll;
    if (now.moving && !now.docs) return show_moving(now.moving);
    const was_moving = !$("moving").hidden;
    state = now; with_setting();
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
  const held_ = state.docs.length + state.waiting.filter(f => !state.docs.some(d => d.file === f.file)).length;
  $("count").textContent = held_; $("count").hidden = !held_;
  const out_n = state.docs.filter(d => !d.read).length + state.waiting.filter(f => f.read === false && !(f.again && state.docs.some(d => d.file === f.file))).length;
  offers();  // it would change nothing
  $("scope").hidden = !out_n;
  const out_held = state.docs.filter(d => !d.read && (d.status === "done" || d.status === "working" && d.again)).length + state.waiting.filter(f => f.again && f.read === false && !state.docs.some(d => d.file === f.file)).length;
  const out_name = (state.docs.find(d => !d.read)?.title || state.waiting.find(f => f.read === false)?.file || "").replace(/\.pdf$/i, "");
  $("scope-n").textContent = $("also-out").checked ? `All ${held_} documents are searched.` : `${held_ - out_held} of ${held_} documents are searched.`;
  $("scope-out").textContent = $("also-out").checked ? "" : `You left out ${out_n === 1 ? `the document “${short(out_name, 60)}”` : `${out_n} documents`}.`;
  $("read-filter").lastElementChild.textContent = `Include ${out_n === 1 ? `“${short(out_name, 30)}”` : `those ${out_n}`}`;
  const blind = state.search_only ? [] : state.docs.filter(d => d.status === "done" && d.pictures_wait && (d.read || $("also-out").checked));
  $("unseen").hidden = !blind.length;
  $("unseen").textContent = blind.length ? `The pictures in ${blind.length === 1 ? `“${short(blind[0].title, 50)}”` : `${blind.length} documents`} are still being read. Their text can be searched already.` : "";
  late();
  const w = state.working, last = state.log.at(-1);
  const to_add_now = state.queue + (w.file && !w.later && !aligning(w) ? 1 : 0);
  to_come = to_add_now ? to_come + Math.max(0, to_add_now - to_add) : 0; to_add = to_add_now;
  const more = state.queue && !w.later && (to_come < 2 || again_of(w)) ? `, ${state.queue} more waiting` : "";
  const waits = state.waiting.length;
  const told = !$("ask").hidden && !!$("late")?.querySelector("progress");  // the same bar stands below already
  $("busy-bar").hidden = !w.file || !!state.disk || told || aligning(w) && !state.queue && !detailed_left(); $("busy-bar").className = w.later && !state.queue ? "later" : ""; if (w.later && state.queue) $("busy-bar").removeAttribute("value"); else if (w.later) $("busy-bar").value = 100 * state.docs.filter(d => d.status === "done" && d.described).length / Math.max(1, able()); else if (w.file) share(w) || to_come > 1 ? $("busy-bar").value = to_come > 1 && !again_of(w) ? (100 * (to_come - state.queue - 1) + share(w)) / to_come : share(w) : $("busy-bar").removeAttribute("value");
  const paused = !!(state.disk || state.short) && waits > 0;  // the notice says it, and the row in the library (ux-9: told four times on one screen)
  const rest_ = !w.file && !waits && state.ready.search && state.ready.answers && detailed_left();  // the pictures wait for a pause in the questions: the count stays
  const quiet = (rest_ || w.later && !state.queue) && $("library").hidden;  // work in the background is shown in the library, always, and nowhere else: beside answers it came and went at the same count (ux-11: ten tasks)
  if (rest_) { $("busy-bar").hidden = told; $("busy-bar").className = "later"; $("busy-bar").value = 100 * state.docs.filter(d => d.status === "done" && d.described).length / Math.max(1, able()); }
  if (quiet) $("busy-bar").hidden = true;
  const line_ = paused || quiet ? "" : told ? "" : w.file ? doing(w) + more : rest_ ? `Searchable now. Pictures, kinds and dates read: ${detailed()} documents${state.mode === "answers" ? ", goes on when you pause" : ""}`
    : !state.ready.search && !state.problem ? "Starting…" : !state.ready.answers && !state.problem && !state.search_only && !state.tries.length ? ($("settings").hidden ? "The language model is starting…" : "") : last && !last.good && !running && last.at > opened && Date.now() / 1000 - last.at < 20 && $("library").hidden && $("viewer").hidden && !$("turns").children.length ? last.text : "";
  $("busy").ariaLive = running || w.file || rest_ ? "off" : "polite";  // a count that goes up is there to be looked at; read aloud it cut into the answer (ux-7: screen reader), and into every source and page that was opened (ux-11: keyboard, screen reader, trader)
  if ($("busy").textContent !== line_) $("busy").textContent = line_;  // written again it was read again  // not while an answer or a page is being read (ux-9: screen reader)
  const only_search = !state.ready.answers;
  $("go").textContent = only_search ? "Search" : "Get answer"; $("q").placeholder = only_search ? "Type a few words to search your PDFs" : "Ask a question, or type words to find";
  $("soon").hidden = able() > 0 || !coming().length || !!$("late");
  $("soon").textContent = `${coming().length === 1 ? `${coming()[0]} is` : `${coming().length} documents are`} being added. You can type your ${only_search ? "search" : "question"} now. It runs as soon as the first document can be searched.`;
  if (!$("results").childElementCount) $("show").hidden = true;  // no list, nothing to filter
  setup(); tell(problems());
  $("hint").hidden = begun || !able() || $("turns").children.length > 0 || $("results").children.length > 0 || !$("viewer").hidden;
  const skipped = !$("also-out").checked ? state.docs.filter(d => d.status === "done" && !d.read).length : 0, usable = able() - skipped, of_them = `${usable} ${usable === 1 ? "document" : "documents"}`;  // the same count as in the box above it (ux-7: settings, keyboard, all three)
  const more_ = coming().length ? ` so far (${coming().length} more being added)` : "";  // (ux-8: first run, all three)
  $("hint").textContent = only_search ? `${of_them} can be searched${more_}. A few words are enough.`
    : `Ask in your own words. The answer comes only from ${usable === 1 ? "your document" : `your ${of_them}`}${more_}, and every statement in it leads to its page. Nothing leaves this computer.`;
  $("examples").hidden = $("hint").hidden;
  if (!$("examples").hidden) examples_(only_search);
  $("welcome").hidden = state.problem === "models" || state.problem === "gpu" || state.docs.length > 0 || state.queue > 0 || !!w.file;
  document.body.classList.toggle("empty", !$("welcome").hidden);  // nothing to search yet: adding PDFs is the one thing to do (ux-4: first run)
  const now = JSON.stringify([state.docs, state.folders, state.waiting, !!state.disk, !!state.short, w.later ? 0 : [w.file, share(w), stage(w)]]);
  if (!$("library").hidden) now !== drawn ? library() : counted();  // only when something changed, so that the focus stays where it is
  drawn = now;
}
let drawn = "";
async function examples_(only_search) {  // about the user's own documents; a click puts one in the box (ux-10: big library, first run, technician, tenant)
  const own = only_search ? [] : state.docs.filter(d => d.status === "done" && (d.read || $("also-out").checked) && d.title.length <= 60 && /^\p{Lu}.*\s.*[^.,;:]$/u.test(d.title)), box = $("examples"), key = JSON.stringify(own.map(d => [d.id, d.title]));
  if (box.dataset.key !== key) {  // built once: the focus stays where it is
    box.dataset.key = key; box.replaceChildren();
    const part = own.length ? await call(`api/heading?docs=${own.slice(0, 30).map(d => d.id)}`).then(r => r.ok ? r.json() : {}).catch(() => ({})) : {};
    if (box.dataset.key !== key) return;
    const two = own.find(d => d.id === part.doc), one = own.find(d => d !== two && d.kind) || own.find(d => d !== two);  // a question about one part of a document is answered best (lookup)
    const asks = [two && `What do my documents say about ${part.heading.replace(/[\s.,:;!?]+$/, "").replace(/^\p{Lu}(?=\p{Ll}+(?: \p{Ll}+)+$)/u, c => c.toLowerCase())}?`, one && `What is “${one.title}” about?`].filter(Boolean);
    if (asks.length) box.replaceChildren("For example: ", ...asks.flatMap(t => [make("button", { type: "button", className: "link", textContent: t, title: "Puts this question in the box", onclick: () => { $("q").value = t; $("q").dispatchEvent(new Event("input", { bubbles: true })); $("q").focus(); } })]));
  }
  box.hidden = $("hint").hidden || !box.childElementCount;
}
const usually = () => `Most answers take less than ${lasts(state.speed)} here, questions about pictures often longer.`;
const rounded_up = s => [5, 10, 15, 20, 30, 45, 60, 90].find(n => n > 1.2 * s) || 60 * Math.ceil(1.2 * s / 60);
const lasts = s => rounded_up(s) < 90 ? `${rounded_up(s)} seconds` : `${Math.ceil(rounded_up(s) / 60)} minutes`;
const size = n => `${(n / 1e9).toFixed(1)} GB`;
const under_way = d => !!d && ["starting", "downloading", "checking", "waiting"].includes(d.what);
function setup() {
  const d = state.download, going = under_way(d);
  $("setup").hidden = state.problem !== "models";
  $("form").hidden = !$("setup").hidden || state.problem === "gpu";  // a card or driver that can't run the models: the message is the one thing to read; nothing can be asked before the models are there: Download is the one thing to do (ux-2: first run)
  if ($("setup").hidden) { setup.focused = false; return; }
  if (!setup.focused && !$("setup-go").hidden) { setup.focused = true; $("setup-go").focus(); }
  $("setup-size").textContent = size(state.size);
  const offered = Object.entries(state.chat_models || {}).filter(([, m]) => m.recommended && m.fits).sort(([, a], [, b]) => b.tier - a.tier);  // only where there is a choice: on a smaller card nothing is asked
  const choice = $("setup-model"), shown = offered.length > 1 && !going && offered.every(([, m]) => m.fetch), key = JSON.stringify(offered.map(([id, m]) => [id, m.all]));
  choice.hidden = !shown;
  if (shown && choice.dataset.key !== key) {  // built once: the focus stays where it is
    choice.dataset.key = key;
    choice.replaceChildren(make("legend", { textContent: "Which language model should write the answers?" }), ...offered.map(([id, m]) => make("label", {},
      make("input", { type: "radio", name: "setup model", value: id, onchange: e => post("api/set", { name: "chat model", value: e.target.value }).catch(x => { $("setup-state").textContent = x.message; }).then(refresh) }),
      ` ${m.name}${id === state.best_chat_model ? " (recommended for this computer)" : ""}`, make("small", { className: "measured", textContent: `${size(m.all)} to download. ${m.label ? `${m.label}. ` : ""}${m.plain}` }))),
      make("p", { className: "step", textContent: "You can change this later in Settings." }));
  }
  const room = state.where?.models_free, need = state.size - (d?.have || 0) + 1e9;  // fetch.py keeps 1 GB free
  $("setup-room").textContent = !room || d && room >= need ? "" : room < need ? `${size(need)} must be free for them, and only ${size(room)} is free on the drive where the app keeps them. Make room first.` : `There is enough room for them on this computer (${Math.floor(room / 1e9)} GB free).`;
  for (const r of choice.querySelectorAll("input")) r.checked = r.value === state.chat_model;
  $("setup-bar").hidden = !d;
  $("setup-go").hidden = going; $("setup-stop").hidden = !going;
  $("setup-go").textContent = d ? "Resume download" : "Download";
  if (!d) { $("setup").className = $("setup-state").textContent = ""; $("setup-now").hidden = true; return; }
  $("setup-bar").value = d.have / d.total; $("setup").className = ["failed", "waiting"].includes(d.what) ? d.what : d.what === "stopped" ? "halted" : "";
  $("setup-now").hidden = d.what !== "waiting"; $("setup-now").disabled = !d.again; $("setup-now").textContent = d.again ? "Try now" : "Trying…";
  $("setup-state").textContent = how_far(d);
}
function how_far(d) {
  const left = d.seconds_left > 90 ? `, about ${Math.round(d.seconds_left / 60)} minutes left` : d.seconds_left ? ", about a minute left" : d.what === "downloading" ? ". Working out how long it takes…" : "";
  if (d.what !== "waiting") setup.lost = null;
  return d.what === "failed" ? `The download has stopped at ${size(d.have)} of ${size(d.total)}, because ${d.error}. ${/connection/.test(d.error) ? "Check your internet connection, then press Resume download. " : ""}Nothing is lost: it goes on from there.` : d.what === "stopped" ? `Paused at ${size(d.have)} of ${size(d.total)} (${Math.floor(d.have / d.total * 100)}%).`
    : d.what === "checking" && d.have >= d.total ? "Everything has arrived. Checking the files…" : d.what === "waiting" ? `${d.have ? `The connection was lost at ${size(d.have)} of ${size(d.total)} (${Math.floor(d.have / d.total * 100)}%). Nothing is lost. ` : "There is no connection to the download site. "}${d.again ? `Trying again in ${d.again} s.` : "Trying again now…"} The download goes on by itself when the connection is back.${(setup.lost ??= Date.now()) < Date.now() - 15000 ? " Still no connection: check the cable or the Wi-Fi." : ""}` : `Downloading: ${size(d.have)} of ${size(d.total)} (${Math.floor(d.have / d.total * 100)}%)${left}`;
}
let changing = false;
const choose = r => {
  if (r.name === "pack") {  // the language model goes on
    choose.pack ??= state.pack;
    const back = r.value === choose.pack;  // as it was when the window opened: nothing has to be read again (ux-5: settings)
    const there = state.docs.filter(d => d.status === "done").length;
    $("pack-help").hidden = true;
    $("pack-state").replaceChildren(...(back ? ["The library type is as it was. Nothing has to be read again."] : ["Changed. It holds for documents that you add from now on.", ...(there ? [` The ${there === 1 ? "one" : there} in the library ${there === 1 ? "stays" : "stay"} as before until read again: tick ${there === 1 ? "it" : "them"} in the library and press “Refresh from file”. `, make("button", { className: "link", textContent: "Open the library", onclick: () => tab("library") })] : [])]));
    return post("api/set", { name: r.name, value: r.value }).then(refresh).catch(e => { $("pack-state").textContent = e.message; }).then(settings);
  }
  const m = r.name === "chat model" && state.chat_models[r.value];
  if (m && under_way(state.download) && (state.problem === "models" || !m.fetch) && !confirm(`Stop the download that is under way and ${m.fetch ? `download ${m.name} instead (${size(m.all)} in all)` : `switch to ${m.name}, which is on this computer already`}?\n\nWhat has arrived so far is kept.${!m.fetch && state.problem === "models" ? " Other files that the app needs are still downloaded." : ""}`)) return settings();
  if (m?.fetch && state.problem !== "models" && !confirm(`${m.name} is not on this computer yet. Switch to it and download ${size(m.fetch)}?\n\nThe model in use goes on answering until the download is done.`)) return settings();
  r.closest("fieldset").after($("set-state"));  // the outcome stands where the choice was made (ux-7: settings)
  changing = true; $("set-state").textContent = r.name === "answers" ? r.value === "0" ? "Stopping the language model…" : "The language model is starting. You can search already; answers follow as soon as it runs." : "Changing… The language model starts again.";
  post("api/set", { name: r.name, value: r.value, fetch: !!m?.fetch }).catch(e => { $("set-state").textContent = e.message; }).finally(() => { changing = false; }).then(refresh).then(settings);
};
const needs = m => [m[mac ? "mac_gb" : "card_gb"] && `Needs a ${mac ? "Mac" : "graphics card"} with ${m[mac ? "mac_gb" : "card_gb"]} GB${mac ? " of memory" : ""}${m.fits ? " at the Normal setting." : ", more than this computer has."}`, ].filter(Boolean).join(" ");
const to_get = m => m.fits && m.fetch ? `Not on this computer yet: a download of ${size(m.fetch)}. The app asks before it starts. ` : "";  // first, not at the end of the small print (ux-8: settings)
function settings() {
  const models = Object.entries(state.chat_models || {}).filter(([id]) => id !== state.next_model);  // every model that has been tested; the one chosen runs
  const gb = state.card ? Math.round(state.card / 1024) : 0, main = ([id, m]) => id === state.chat_model || m.recommended && m.fits, unfolded = $("set-model").querySelector("details")?.open;
  const whole = m => !mac && gb > 0 && m.card_gb >= gb, advised = ([id, m]) => id === state.best_chat_model && !(state.lighter && whole(m));
  const named = m => `${m.label ? `${m.label}: ` : ""}${m.name}`, room = m => whole(m) ? " It takes the whole graphics card: close games and other programs that use it first." : "";
  const row = ([id, m]) => m.fits && m.fetch && id !== state.chat_model ? make("div", { className: "to-get" }, make("span", { textContent: `${named(m)}${advised([id, m]) ? " (recommended for this computer)" : ""}` }),
    make("small", { className: "measured", textContent: `${m.plain} ${needs(m)}${room(m)} Not on this computer yet.` }), make("button", { type: "button", name: "chat model", value: id, textContent: `Download (${size(m.fetch)})…`, ariaLabel: `Download ${m.name}, ${size(m.fetch)}`, onclick: e => choose(e.target) })) : make("label", {},
    make("input", { type: "radio", name: "chat model", value: id, disabled: !m.fits && id !== state.chat_model, onchange: e => choose(e.target) }), ` ${named(m)}${advised([id, m]) ? " (recommended for this computer)" : ""}`, make("small", { className: "measured", textContent: `${to_get(m)}${m.plain} ${needs(m)}${room(m)}` })), more = models.filter(x => !main(x));
  $("set-model").replaceChildren(make("legend", { textContent: "Language model" }), ...models.filter(main).map(row),
    ...(more.length ? [make("details", { open: !!unfolded }, make("summary", { textContent: more.length === 1 ? "1 other model" : `${more.length} other models` }), ...more.map(row))] : []));  // what suits this computer first (ux-7: settings)
  for (const r of document.querySelectorAll("#settings input[type=radio]")) r.checked = r.value === (r.name === "ctx" ? state.ctx : r.name === "pack" ? state.pack : r.name === "chat model" ? state.chat_model : state.search_only ? "0" : "1");
  const now_ = state.chat_models?.[state.chat_model], card_ = !mac && now_?.card_gb, usual_ = card_ === 10;
  $("set-card").textContent = gb && !mac ? `This computer has a graphics card with ${gb} GB. Other programs that use it leave less for the app.` : "";
  $("ctx-less").textContent = usual_ ? `Less: ${now_.name} then runs on a graphics card with 8 GB.` : "Less: needs the least memory.";
  $("ctx-normal").textContent = gb && !mac && card_ > gb ? `Normal (recommended): as much as your graphics card with ${gb} GB has room for.` : card_ ? `Normal (recommended): ${now_.name} then needs a graphics card with ${card_} GB.` : "Normal (recommended).";
  $("ctx-more").textContent = `More: longer answers to wide questions. ${usual_ ? `${now_.name} then needs a graphics card with 12 GB${gb && gb < 12 ? `; yours has ${gb} GB` : ""}.` : "Needs more memory than Normal."}`;
  const runs = state.chat_models?.[state.chat_model], best = state.chat_models?.[state.best_chat_model];
  $("set-sum").textContent = `Language model and memory${state.next_model ? " (another model is on its way)" : best && runs && best !== runs && best.tier > runs.tier && advised([state.best_chat_model, best]) ? " (a better model fits this computer)" : ""}`;  // one short line; the list below names the models (ux-10: settings, all three)
  const light_ = !state.lighter ? "" : state.smaller_file
    ? `It runs a smaller version of the model now, which answers a little less well: there was less memory free when it started. Close other large programs, then start the model again for the full version.`
    : gb && gb <= 10 ? "It uses less memory now, so it reads a little less text for one answer. That is normal with this graphics card." : `It uses less memory now, so it reads a little less text for one answer. There was less ${mac ? "" : "graphics "}memory free when it started. For the full setting, close other large programs, then start the model again.`;
  if ($("set-light").dataset.says !== light_) $("set-light").replaceChildren(...(light_ ? [`${light_} `, ...(/start the model again/.test(light_) ? [make("button", { id: "restart-model", className: "link", textContent: "Start the language model again", onclick: () => { $("set-state").textContent = "Starting the language model again…"; post("api/restart", {}).then(refresh).then(settings).catch(e => { $("set-state").textContent = e.message; }); } })] : [])] : []));
  $("set-light").dataset.says = light_;
  $("ctx-now")?.remove();
  if (state.lighter) document.querySelector("#set-ctx input:checked")?.closest("label").append(make("small", { id: "ctx-now", className: "measured", textContent: `This is your choice. In use now: ${state.smaller_file ? "a smaller version of the model" : "a little less text"}, because too little ${mac ? "" : "graphics "}memory was free when the app started.` }));
  $("pack-help").hidden = !!$("pack-state").textContent;  // and back on the next visit (ux-10: settings, all three)  // once something was chosen, the outcome below says what holds (ux-8: settings, two contradicting lines)
  $("speed").textContent = state.speed ? `On this computer most answers take less than ${lasts(state.speed)}, judged by the last ones.` : "";
  $("set-home").textContent = state.home; $("set-models").textContent = state.models;
  const apart = state.models && state.home && !state.models.startsWith(state.home);  // set up outside the app: it may serve other programs too (ux-4: settings, Astra)
  $("set-apart").textContent = apart ? "(set up outside the app; other programs may use it too)" : "";
  $("apart-note").textContent = apart ? ", except the models folder if another program uses it" : "";
  const w = state.where || {};
  $("move").hidden = !w.can_move; $("move-why").textContent = w.can_move ? "The models take several gigabytes. You can keep them and the library on another drive, for example one with more room." : w.why_not || "";
  call("api/where").then(r => r.json()).then(x => { $("set-used").textContent = `(${bytes(x.used)} in all; ${bytes(x.free)} free on that drive)`; }).catch(() => {});
  settings_state(); here();
}
function next_model() {
  const d = state.download, id = state.next_model, going = under_way(d);
  if (id !== next_model.id || state.chat_model !== next_model.now) { [next_model.id, next_model.now] = [id, state.chat_model]; settings(); }
  $("to-come").hidden = !id;
  if (!id) return;
  $("to-come-name").textContent = `${state.chat_models[id].name} takes over when it is downloaded. Until then ${state.chat_models[state.chat_model].name} writes the answers.`;
  $("to-come-bar").hidden = !d; $("to-come-bar").value = d ? d.have / d.total : 0;
  $("to-come-state").textContent = d ? how_far(d) : "The download is not done yet.";
  $("to-come-go").hidden = going; $("to-come-stop").hidden = !going; $("to-come-now").hidden = d?.what !== "waiting"; $("to-come-now").disabled = !d?.again;
}
$("to-come-off").onclick = () => post("api/set", { name: "chat model", value: state.chat_model }).then(refresh).catch(e => { $("to-come-state").textContent = e.message; });
function settings_state() {
  next_model();
  $("set-more").hidden = !!state.search_only; $("speed").hidden = $("set-light").hidden = !!state.search_only || !state.ready.answers;  // they only matter for written answers (ux-3, ux-9: settings)
  const ready_ = !changing && !state.problem && !state.search_only && state.ready.answers;
  $("set-state").classList.toggle("good", !!ready_); $("set-state").classList.toggle("working", changing || !state.problem && !state.search_only && !state.ready.answers);
  if (changing) return;  // the line says what is being done until it is done (ux-3: "running" right after "Only find the pages")
  $("set-state").textContent = state.problem === "models" ? "The models have not been downloaded yet." : state.problem ? `${state.trouble.why || ""} ${state.trouble.do || ""}`.trim() || "The installation is not complete." : state.search_only ? "Written answers are off: the language model is stopped and its memory is free. Questions find the matching pages." : state.ready.answers ? "Ready to answer. The language model is running." : "The language model is starting. You can search already; answers follow as soon as it runs.";
}
for (const r of document.querySelectorAll("#settings input[type=radio]")) r.onchange = () => choose(r);
const here = () => {  // the part that is being read
  if ($("settings").hidden) return;
  const edge = $("parts").getBoundingClientRect().bottom + 40, all = [...document.querySelectorAll("#parts button")], end = innerHeight + scrollY >= document.documentElement.scrollHeight - 2;
  const now = end && scrollY > 0 ? all.at(-1) : all.findLast(b => $(b.dataset.to).getBoundingClientRect().top <= edge) || all[0];
  for (const b of all) b === now ? b.setAttribute("aria-current", "true") : b.removeAttribute("aria-current");
};
$("set-more").addEventListener("toggle", () => { if (!$("set-more").open && $("set-more").contains($("set-state"))) $("set-light").before($("set-state")); });  // the status is not folded away with the choice it stood under
addEventListener("scroll", here, { passive: true });
for (const b of document.querySelectorAll("#parts button")) b.onclick = () => { const h = $(b.dataset.to); h.closest("section").scrollIntoView({ block: "start" }); h.focus({ preventScroll: true }); };
for (const b of document.querySelectorAll("[data-folder]")) b.onclick = () => { $("folder-state").textContent = ""; post("api/folder", { which: b.dataset.folder }).catch(e => { $("folder-state").textContent = e.message; }); };
async function move(to, pick) {  // choose the folder, say what happens, then move
  $("move-state").textContent = "";
  try {
    const where = await post("api/move", pick ? { pick: true, check: true } : { to, check: true });
    if (!where.chosen) return;
    const used = (await (await call("api/where")).json()).used;
    if (!confirm(`Move the library and the models (${bytes(used)}) to ${where.to}?\n\nThe app pauses while they are copied, then goes on from there. The old copy is deleted once the new one has been checked. Your own PDF files stay where they are.`)) return;
    $("move-form").hidden = true;
    await post("api/move", { to: where.to });
    refresh();
  } catch (e) { $("move-state").textContent = e.message; }
}
$("move").onclick = () => state.desktop ? move("", true) : ($("move-form").hidden = false, $("move-to").focus());
$("move-form").onsubmit = e => { e.preventDefault(); if ($("move-to").value.trim()) move($("move-to").value.trim(), false); };
$("move-cancel").onclick = () => { $("move-form").hidden = true; $("move-state").textContent = ""; $("move").focus(); };
for (const which of ["setup", "to-come"]) for (const [what, body] of [["go", {}], ["now", { now: true }], ["stop", { stop: true }]]) $(`${which}-${what}`).onclick = () => post("api/download", body).then(refresh);
const tab = name => {
  if (name !== "library" && !$("library").hidden && !coming(true).length) { fresh.clear(); for (const d of state.docs) known.add(d.id); }  // seen: next time the list is in its order
  if (name !== "library" && $("viewer").parentElement === $("library")) {  // a page opened over the library goes back to its place beside the answers
    origin = ""; $("viewer").hidden = true; $("cols").append($("viewer")); closing_text();
  }
  for (const l of state.log) if (l.good === "same" || l.good === "disk" && Date.now() / 1000 - l.at > 10) gone.add(l.at);  // read by then
  for (const n of ["ask", "library", "settings"]) { $(n).hidden = n !== name; n === name ? $(`tab-${n}`).setAttribute("aria-current", "page") : $(`tab-${n}`).removeAttribute("aria-current"); }
  if (name !== "settings") $("pack-state").textContent = "";  // not the news of an earlier visit (ux-9: settings)
  if (name === "library") library(); else if (name === "settings") settings(); else $("q").focus();
  tell(problems());
  refresh();  // the line at the top belongs to the page that is open
};
async function upload(files) {
  const bad = [];
  let n = 0, at_file = 0;
  batch = began();
  for (const f of files) {
    if (!/\.pdf$/i.test(f.name)) { bad.push(`${f.name} is not a PDF.`); continue; }
    $("picked").classList.add("working"); $("picked").textContent = files.length > 1 ? `Adding ${++at_file} of ${files.length}: ${f.name}…` : `Adding ${f.name}…`;
    try {
      const r = await call(`api/upload?name=${encodeURIComponent(f.name)}`, { method: "POST", body: f });
      if (r.ok) n++; else bad.push((await r.json()).error);
    } catch { bad.push(`${f.name} could not be added.`); }
  }
  tab("library");
  batch.n = n; batch.bad = bad;
  said([n && `Adding ${n === 1 ? "1 file" : `${n} files`}…`, ...bad].filter(Boolean).join(" "));
  refresh();
}
async function pick(folder) {
  if (state.desktop) {
    const r = await post("api/pick", { folder });
    if (r.chosen) { tab("library"); batch = { ...began(), n: r.queued || 0 }; said(r.queued ? `Adding ${r.queued} PDF file${r.queued > 1 ? "s" : ""}…` : folder ? "There are no new PDF files in that folder." : "Nothing new to add."); }
    refresh();
  }
  else if (folder) {
    $("path-form").hidden = false; $("path").focus();
    $("path-help").textContent = state.platform === "win32" ? "In Explorer, hold Shift, right-click the folder, choose “Copy as path” and paste it here. The path of one PDF file works too."
      : mac ? "In Finder, right-click the folder, hold Option, choose “Copy … as Pathname” and paste it here. The path of one PDF file works too." : "Copy the folder's path in your file manager and paste it here. The path of one PDF file works too.";
  } else $("files").click();
}

$("form").onsubmit = e => { e.preventDefault(); const q = $("q").value.trim(); if (q) { ask(q); } };  // the words stay, so that they can be corrected
$("q").addEventListener("input", asked); new ResizeObserver(asked).observe($("q")); $("q-key").onclick = () => $("q").focus();
$("stop").onclick = () => { running?.abort(); $("q").focus(); }; $("save").onclick = save;
$("also-out").addEventListener("change", () => refresh().catch(() => {}));
$("as-list").onclick = () => look(false); $("as-covers").onclick = () => look(true);
$("fresh").onclick = () => { begun = false; links_back(); $("show").hidden = true; $("kind").value = ""; listing++; last = earlier_q = ""; clearTimeout(seek); running?.abort(); talk = []; saved.length = 0; $("save").hidden = true; $("turns").replaceChildren(); $("results").replaceChildren(); $("earlier").replaceChildren(); $("past").hidden = true; if (!$("viewer").hidden) shut(); $("fresh").hidden = true; following(); $("q").focus(); };
$("tab-ask").onclick = () => tab("ask"); $("tab-library").onclick = () => tab("library"); $("tab-settings").onclick = () => tab("settings");
$("welcome-files").onclick = () => pick(false); $("welcome-folder").onclick = () => { tab("library"); pick(true); };
addEventListener("keydown", e => {
  if (e.key === "/" && e.target === $("q") && !$("q").value) return void e.preventDefault();  // it only leads to this field
  const typing = e.target.matches("input:not([type=checkbox], [type=radio]), select");
  if (e.key === "ArrowDown" && e.target === $("q") && !running) { const to = document.querySelector("#turns .look-at") || document.querySelector("#turns .cite:is(button)") || document.querySelector("#results button"); if (to) { e.preventDefault(); to.focus(); } return; }  // straight to the first source (ux-6: six Tabs, three panelists)
  const first_ = document.querySelector("#turns .cite:is(button)"), list_ = document.querySelector("#results > button, #results details[open] button, #results summary");
  if (e.key === "ArrowDown" && first_ && e.target === first_ && list_ && !$("viewer").offsetParent && !e.ctrlKey && !e.metaKey && !e.altKey) { e.preventDefault(); list_.focus(); return; }  // and on to the matching pages (ux-9: screen reader, eight Tabs)
  const paged = $("viewer").offsetParent, sheet = $("sheet");  // a page stands in the window, beside an answer or from the library
  const down = { ArrowDown: 80, ArrowUp: -80, PageDown: sheet.clientHeight * .9, PageUp: -sheet.clientHeight * .9 }[e.key];
  if (e.key === "Escape") { if (running) running.abort(); else if (paged) shut(); }
  else if (typing || e.ctrlKey || e.metaKey || e.altKey) return;
  else if (e.key === "/") { e.preventDefault(); tab("ask"); $("q").select(); }
  else if (paged && down && e.target !== sheet && !$("left").contains(e.target)) { e.preventDefault(); aimed = null; sheet.scrollTop += down; }  // also while the focus is on the page's title or a button (ux-8: keyboard)
  else if (paged && ["+", "=", "-"].includes(e.key)) zoomed(e.key === "-" ? 1 / 1.2 : 1.2);
  else if (paged && e.target.type !== "radio" && (e.key === "ArrowLeft" || e.key === "ArrowRight")) {
    const way = e.key === "ArrowLeft" ? -1 : 1, more = way < 0 ? sheet.scrollLeft > 1 : sheet.scrollLeft + sheet.clientWidth < sheet.scrollWidth - 1;
    if (more) { e.preventDefault(); sheet.scrollLeft += way * 80; } else turn(way);  // a page wider than the pane moves first (ux-6: keyboard)
  }
});
history.replaceState(null, "");
const turn = by => { view(shown.doc, shown.page + by); $("sheet").scrollTop = 0; };  // a new page starts at its top (ux-1: keyboard)
$("prev").onclick = () => turn(-1); $("next").onclick = () => turn(1); $("close").onclick = shut;
$("pick-files").onclick = () => pick(false); $("pick-folder").onclick = () => pick(true);
$("files").onchange = e => { const files = [...e.target.files]; e.target.value = ""; upload(files); };
$("path-form").onsubmit = e => {
  e.preventDefault();
  const path = $("path").value.trim().replace(/^(["'])(.*)\1$/, "$2");  // “Copy as path” puts quotes around it
  if (!path) return void $("path").focus();
  post("api/add", { paths: [path], watch: $("watch").checked }).then(r => {
    if (r.not_found.length) { $("path-help").textContent = `Nothing was found at ${path}. Check the path and try again.`; $("path").select(); return; }
    batch = { ...began(), n: r.queued || 0 }; said(r.queued ? `Adding ${r.queued} PDF file${r.queued > 1 ? "s" : ""}…` : "There are no new PDF files there.");
    $("path-form").hidden = true; $("path").value = ""; $("pick-folder").focus(); refresh();
  }).catch(e => { $("path-help").textContent = e.message; });
};
$("path-cancel").onclick = () => { $("path-form").hidden = true; $("path").value = ""; $("pick-folder").focus(); };
$("filter").oninput = $("which").onchange = () => { if (!flash.undo) flash.until = 0; library(); tell(problems()); };  // the counts are back with the next step (ux-10: bookkeeper)
$("all").onchange = $("every").onchange = e => { for (const d of listed().filter(can_pick)) e.target.checked ? picked.add(d.id) : picked.delete(d.id); library(); };
function mark_(read) {  // says what was done, with the way back (ux-10: researcher)
  const ids = [...picked].filter(id => state.docs.find(d => d.id === id)?.read !== read), some = ids.length === 1 ? "1 document" : `${ids.length} documents`;
  if (!ids.length) return;
  set_read(ids, read).then(() => said(read ? `${some} used in answers again.` : `${some} left out of answers.`, () => set_read(ids, !read)));
}
$("setup-library").onclick = () => { tab("library"); $("pick-files").focus(); };
$("mark-read").onclick = () => mark_(true); $("mark-unread").onclick = () => mark_(false);
document.addEventListener("error", e => { if (e.target.tagName === "IMG") { e.target.classList.remove("waits"); e.target.classList.add("lost"); } }, true);
document.addEventListener("load", e => { if (e.target.tagName === "IMG") e.target.classList.remove("lost"); }, true);
$("unlock-show").onchange = e => { $("unlock-word").type = e.target.checked ? "text" : "password"; };
$("unlock-cancel").onclick = () => $("unlock").close();
$("unlock-form").onsubmit = async e => {
  e.preventDefault();
  const name = state.docs.find(d => d.id === +$("unlock").dataset.id)?.file || "The file";
  $("unlock-go").disabled = true; $("unlock-said").textContent = "";
  try {
    const { opened } = await post("api/unlock", { id: +$("unlock").dataset.id, password: $("unlock-word").value, others: $("unlock-others").checked });
    if (!opened) { $("unlock-said").textContent = "This password doesn’t open the file. Capital and small letters count."; $("unlock-word").select(); }
    else { $("unlock").close(); await refresh(); if (shown && !$("viewer").hidden) view(shown.doc, shown.page, home?.page === shown.page ? home.where : undefined); for (const i of document.querySelectorAll("img.lost")) { i.classList.remove("lost"); i.src = i.src; } said(opened > 1 ? `Unlocked: the password opens ${opened} files. They can be searched once they are added.` : `“${short(name, 60)}” is unlocked. It can be searched once it is added.`); }
  } catch (x) { $("unlock-said").textContent = x.message; }
  $("unlock-go").disabled = false;
};
$("again").onclick = () => post("api/again", { ids: [...picked] }).then(async ({ gone }) => {
  await refresh();
  if (gone.length) said(`${gone.length === 1 ? `${gone[0]} was not read again, because the file is not there any more` : `${gone.length} files were not read again, because they are not there any more: ${gone.slice(0, 3).join(", ")}${gone.length > 3 ? " and others" : ""}`}. What the app read before stays in the library.`);
}).catch(e => said(e.message));
$("smaller").onclick = () => zoomed(1 / 1.2); $("bigger").onclick = () => zoomed(1.2); $("fit-width").onclick = () => { if (zoom !== 1) return zoom_to(1); aimed = null; zoom_to(($("sheet").clientHeight - 4) * zoom / Math.max(1, $("page").clientHeight)); }; addEventListener("resize", () => place());
$("open").onclick = () => post("api/open", { doc: shown.doc }).catch(e => { $("viewer-note").textContent = e.message; });
$("copy-page").onclick = async () => {
  const { text } = await (await call(`api/text?doc=${shown.doc}&page=${shown.page}`)).json();
  await copy(text);
  const b = $("copy-page"); b.style.minWidth = `${b.offsetWidth}px`; b.textContent = "✓ Page copied"; $("said").textContent = "The page's text is copied"; clearTimeout(b.back); b.back = setTimeout(() => { b.textContent = "Copy text"; }, 2500);  // on the button: the note about the scan stays (ux-8: technician)
};
$("kind").onchange = () => {
  const q = last || $("q").value.trim(), box = $("results"), into_view = () => $("show").scrollIntoView({ block: "start" });
  into_view();
  if (!q) return;
  const same = q === last, head = box.querySelector(":scope > h2");
  if (same && head) {
    if ($("kind").value) for (const e of [...box.children]) if (e !== head && !(e.matches(".hit") && [...e.querySelectorAll(".tag")].some(t => t.textContent === "Picture"))) e.hidden = true;
    head.replaceWith(make("h2", { textContent: $("kind").value ? "Looking for pages with a matching picture…" : "Looking for all matching pages…" }));
  }
  last = q;
  results_again(same)?.then?.(into_view);
};
$("remove").onclick = () => remove_([...picked]);
function remove_(ids) {
  const n = ids.length, what = n === 1 ? `“${state.docs.find(d => ids.includes(d.id))?.title}”` : `${n} documents`;
  if (confirm(`Remove ${what} from the library? Your PDF files stay where they are. Only the app's own copies of files that you dropped on the window are deleted.`))
    post("api/remove", { ids }).then(() => { newest = polls + 1; for (const id of ids) picked.delete(id); state.docs = state.docs.filter(d => !ids.includes(d.id)); said(`Removed ${what} from the library. To get ${n === 1 ? "it" : "them"} back, add the ${n === 1 ? "file" : "files"} again.${coming().length ? ` ${coming().length === 1 ? "1 file is" : `${coming().length} files are`} still being added.` : ""}`); library(); tell(problems()); return refresh(); });  // the rows don't just vanish (ux-3: bookkeeper)
};
addEventListener("dragenter", e => { e.preventDefault(); $("drop").hidden = false; }); addEventListener("dragover", e => e.preventDefault());
$("drop").ondragleave = () => { $("drop").hidden = true; };
addEventListener("drop", e => { e.preventDefault(); $("drop").hidden = true; upload(e.dataTransfer.files); });
const headed = () => document.documentElement.style.setProperty("--head", `${document.querySelector("header").offsetHeight}px`);
headed(); addEventListener("resize", headed);
refresh(); setInterval(refresh, 2000);
