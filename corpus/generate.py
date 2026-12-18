"""Generate the corpus content (not the PDFs): plan -> sections -> figures, all cached under corpus/content.

  python corpus/generate.py plan DOMAIN --writer claude/opus
  python corpus/generate.py write DOMAIN [--doc ID] --writer claude/sonnet
  python corpus/generate.py draw DOMAIN --writer claude/sonnet
"""
import argparse
import concurrent.futures as cf
import json
import pathlib
import re
import sys
import tomllib
import xml.etree.ElementTree as ET

from llm import QuotaReached, ask

HERE = pathlib.Path(__file__).parent
CONTENT = HERE / "content"
WORDS_PER_PAGE = 330
# "--writer auto" gives each document one of these, so every library has several hands in it.
ROTATION = ["claude/sonnet", "codex/gpt-6.3-astra:low", "agy/gemini-4-neon-high"]
PART_PAGES = 6


def obj(**props):
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


STR, STRS = {"type": "string"}, {"type": "array", "items": {"type": "string"}}
ROWS = {"type": "array", "items": STRS}
TYPES = ["heading", "subheading", "para", "aside", "quote", "list", "table", "record", "form", "figure", "equation", "footnote"]
PLAN = obj(
    summary=STR,
    docs={"type": "array", "items": obj(id=STR, title=STR, author=STR, date=STR, synopsis=STR, sections={
        "type": "array", "items": obj(title=STR, brief=STR, pages={"type": "number"}, facts=STRS)})},
    facts={"type": "array", "items": obj(
        id=STR, doc=STR, statement=STR, where={"type": "string", "enum": ["text", "table", "figure", "form"]},
        conflicts_with=STRS, replaces=STRS)})
PART = obj(blocks={"type": "array", "items": obj(
    type={"type": "string", "enum": TYPES}, title=STR, text=STR, items=STRS, rows=ROWS, facts=STRS)})
DRAWING = obj(svg=STR)
KINDS = ["lookup", "find-source", "exact-value", "picture", "synthesis", "comparison", "contradiction", "overview",
         "unanswerable", "follow-up"]
QUERIES = obj(queries={"type": "array", "items": obj(
    query=STR, before=STRS, type={"type": "string", "enum": KINDS}, hard={"type": "boolean"}, facts=STRS, answer=STR)})

FORMAT = """Block fields (use "" or [] for fields a type doesn't use):
- heading / subheading: text
- para, aside (boxed note), quote (letter, read-aloud or cited text), footnote: text; aside may have a title
- list: items
- table: title is the caption, rows[0] is the header row, text is an optional note under the table
- record: a structured entry such as a stat block, recipe, part, drug entry, lab result, catalogue entry:
  title is its name, items are "Field: value" lines, text is its prose
- form: title is the form name, items are "Box label = filled value" lines
- figure: title is the printed caption ("" if none); text is a detailed brief for the artist; items are the exact
  labels printed inside the picture
- equation: text is LaTeX, title is its number
Page layout is done later by a typesetter: never write page numbers, running headers, footers or "continued" notes, and
give a long table as one table block with its header row once, even when the plan says that it spans pages.
In facts, list the ids of the facts that the block states. A fact marked figure must be visible in the picture and
must not be written in any text, caption or table. A fact marked form goes only into a form block."""


def load_domain(domain_id):
    for d in tomllib.loads((HERE / "domains.toml").read_text())["domain"]:
        if d["id"] == domain_id:
            d["docs"] = [x for x in d["docs"] if x.get("source") != "public-domain"]
            return d
    sys.exit(f"no domain {domain_id}")


def save(path, data, meta):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"meta": meta, **data}, ensure_ascii=False, indent=1) + "\n")


def plan(domain, writer):
    path = CONTENT / domain["id"] / "plan.json"
    if path.exists():
        return print("have", path.relative_to(HERE))
    docs = "\n".join(f"- {d['id']}: {d['kind']}, about {d['pages']} pages" + (f", language {d['lang']}" if "lang" in d else "")
                     for d in domain["docs"])
    ids = {d["id"] for d in domain["docs"]}
    want = max(30, sum(d["pages"] for d in domain["docs"]) // 2)
    prompt = f"""Plan a fictional personal PDF library.

Owner: {domain['persona']}
Library: {domain['library']}
Rules: {domain['rules']}

Documents (keep these ids):
{docs}

The collection must contain all of these, worked in naturally:
{chr(10).join('- ' + p for p in domain['plant'])}

Give each document a distinct voice, author and date. Split it into sections whose page counts add up to its length,
each with a brief that a writer who sees only this plan can follow. Then list about {want} facts that the owner might
later search for: specific names, values, pictures and rules, each in one document, with a short id such as
"lease-deposit-cap". Say where each fact appears (text, table, figure or form), which facts it conflicts with, and which
older facts it replaces. Put every fact id in the facts of exactly one section. At least a sixth of the facts should be
visible only in figures{', and some only in forms' if any('form' in d['look'] for d in domain['docs']) else ''}."""

    def check(p):
        facts = {f["id"]: f for f in p["facts"]}
        placed = [f for d in p["docs"] for s in d["sections"] for f in s["facts"]]
        bad = []
        if {d["id"] for d in p["docs"]} != ids:
            bad.append(f"document ids must be exactly {sorted(ids)}")
        if len(facts) != len(p["facts"]):
            bad.append("fact ids repeat")
        if sorted(placed) != sorted(facts):
            odd = (set(placed) ^ set(facts)) | {x for x in placed if placed.count(x) > 1}
            bad.append(f"facts not placed in exactly one section: {sorted(odd)[:12]}")
        loose = {r for f in facts.values() for r in f["conflicts_with"] + f["replaces"]} - set(facts)
        if loose:
            bad.append(f"unknown facts referenced: {sorted(loose)[:12]}")
        home = {f: d["id"] for d in p["docs"] for s in d["sections"] for f in s["facts"]}
        moved = [f for f, v in facts.items() if f in home and home[f] != v["doc"]]
        if moved:
            bad.append(f"fact's doc differs from the document whose section lists it: {moved[:12]}")
        return "; ".join(bad)

    data, meta = ask(writer, prompt, PLAN, check)
    save(path, data, meta)
    print("planned", domain["id"], len(data["facts"]), "facts", meta, flush=True)


def parts_of(doc):
    part, size = [], 0.0
    for s in doc["sections"]:
        if part and size + s["pages"] > PART_PAGES:
            yield part
            part, size = [], 0.0
        part.append(s)
        size += s["pages"]
    if part:
        yield part


def write_part(domain, spec, p, doc, n, sections, writer):
    path = CONTENT / domain["id"] / doc["id"] / f"part-{n:02}.json"
    if path.exists():
        return f"have {path.relative_to(HERE)}"
    facts = {f["id"]: f for f in p["facts"]}
    mine = [f for s in sections for f in s["facts"]]
    pages = sum(s["pages"] for s in sections)
    words = int(pages * WORDS_PER_PAGE)
    outline = "\n".join(f"{i + 1}. {s['title']}" for i, s in enumerate(doc["sections"]))
    briefs = "\n\n".join(f"## {s['title']} (about {s['pages']:g} pages)\n{s['brief']}" for s in sections)
    fact_list = "\n".join(f"- {f} [{facts[f]['where']}]: {facts[f]['statement']}" for f in mine) or "- none"
    prompt = f"""Write part of a fictional document.

Document: {doc['title']} ({spec['kind']}), by {doc['author']}, {doc['date']}
About it: {doc['synopsis']}
Language: {spec.get('lang', 'en')}
Rules: {domain['rules']}
Whole outline, for context:
{outline}

Write only these sections, in order, about {words} words in total. Write it the way a real document of this kind is
written, with its ordinary detail, filler and quirks. Don't mention the facts as facts, and don't mention other
documents, later corrections or changes unless the brief does: this author doesn't know about them.

{briefs}

State each of these facts once, accurately, in your own words:
{fact_list}

{FORMAT}"""

    def check(out):
        stated = [f for b in out["blocks"] for f in b["facts"]]
        bad = []
        if missing := set(mine) - set(stated):
            bad.append(f"facts not stated: {sorted(missing)}")
        if extra := set(stated) - set(mine):
            bad.append(f"facts that aren't yours: {sorted(extra)}")
        for b in out["blocks"]:
            if b["type"] == "table" and len({len(r) for r in b["rows"]}) != 1:
                bad.append(f"table {b['title']!r} needs rows of equal length")
            for f in b["facts"]:
                if f in facts and (facts[f]["where"] == "figure") != (b["type"] == "figure"):
                    bad.append(f"fact {f} belongs in {facts[f]['where']}, not in a {b['type']} block")
        got = len(json.dumps([[b["text"], b["items"], b["rows"]] for b in out["blocks"]], ensure_ascii=False).split())
        if got < words * 0.45 and spec.get("lang", "en")[:2] not in ("ja",) and "comic" not in spec["look"] and "art" not in spec["look"]:
            bad.append(f"too short: about {got} words, wanted about {words}")
        return "; ".join(bad[:6])

    data, meta = ask(writer, prompt, PART, check)
    save(path, data, meta)
    return f"wrote {path.relative_to(HERE)} {len(data['blocks'])} blocks {meta}"


def draw_one(domain, look, path, index, block, writer):
    out = path.with_name(f"{path.stem}-fig-{index:02}.svg")
    if out.exists():
        return f"have {out.relative_to(HERE)}"
    labels = "\n".join(f"- {x}" for x in block["items"]) or "- none: use no text at all"
    prompt = f"""Draw this picture as one SVG file. It will be printed in a document ({look}).

{block['text']}

Text that must appear in the picture, spelled exactly like this, and no other text:
{labels}

Use viewBox="0 0 800 H" with H between 400 and 1100. Make it look drawn by an illustrator or draughtsman: layered
shapes, shading, background and detail, with every object recognisable without a caption. Labels must not overlap each
other or be cut off. Use only plain SVG shapes, paths, gradients, groups and text in generic font families. No scripts,
links, images, style sheets or foreignObject."""

    def check(d):
        try:
            root = ET.fromstring(d["svg"])
        except ET.ParseError as e:
            return f"not well-formed XML: {e}"
        if not root.tag.endswith("svg") or "viewBox" not in root.attrib:
            return "the root must be an svg element with a viewBox"
        tags = {e.tag.rpartition("}")[2] for e in root.iter()}
        if bad := tags & {"script", "image", "foreignObject", "a", "style", "iframe"}:
            return f"not allowed: {sorted(bad)}"
        if re.search(r"(?:href|src)\s*=\s*[\"'](?!#)|url\((?!['\"]?#)", d["svg"]):
            return "no external references"
        text = re.sub(r"\s+", " ", " ".join("".join(e.itertext()) for e in root.iter() if e.tag.endswith("text")))
        flat = re.sub(r"\W", "", text).casefold()
        if missing := [x for x in block["items"] if re.sub(r"\W", "", x).casefold() not in flat]:
            return f"labels missing: {missing[:8]}"

    data, meta = ask(writer, prompt, DRAWING, check)
    out.write_text(data["svg"])
    return f"drew {out.relative_to(HERE)} {meta}"


def ask_batch(domain, p, batch, writer):
    """Write one batch of queries. The writer sees summaries and facts, never the documents' wording."""
    path = HERE.parent / "eval" / "queries" / domain["id"] / f"{batch}.json"
    if path.exists():
        return f"have {path.name}"
    facts = {f["id"]: f for f in p["facts"]}
    docs = "\n".join(f"- {d['title']} ({d['date']}): {d['synopsis']}" for d in p["docs"])
    listing = "\n".join(f"- {f['id']} [{f['doc']}, {f['where']}] {f['statement']}"
                        + (f" (conflicts with {', '.join(f['conflicts_with'])})" if f["conflicts_with"] else "")
                        + (f" (replaces {', '.join(f['replaces'])})" if f["replaces"] else "") for f in p["facts"])
    old = [q["query"] for other in sorted(path.parent.glob("*.json")) for q in json.loads(other.read_text())["queries"]]
    avoid = "\n\nThese were asked before. Don't repeat them or reword them:\n" + "\n".join("- " + q for q in old) if old else ""
    prompt = f"""Write 32 questions that this person types into a search box over their own PDF library.

Person: {domain['persona']}
Library:
{docs}

What is in it (they read it once, some time ago, and don't have these notes):
{listing}

Make them real: typed in a hurry, terse, lower case, some with typos, vague or half-remembered, a few wrong about a
detail. They must not reuse the notes' wording: use the words that this person would use. Mix the types:
- lookup 5, exact-value 5, find-source 4 (which document has it), picture 4 (the answer is visible only in a figure)
- synthesis 3 (what does my library say about something, told in several places or documents), comparison 2 (what two documents each say),
  contradiction 2 (documents differ, or a later one says that it replaces an earlier one), overview 1 (sum up a document or a chapter)
- unanswerable 4: sounds at home in this library, but nothing above answers it; facts is []
- follow-up 2: before holds one or two earlier questions of the same conversation, and the query needs them
Use a different fact for nearly every question. facts lists every fact id that a full answer needs. The search tool finds
what the documents say and restates it: ask for nothing that takes a calculation, advice, a judgement or a choice between sources. answer is
the correct answer in one to three sentences; where documents differ it says what each one says, with its document and date; for unanswerable it says that
the library doesn't cover it, and what comes closest. hard is true when it takes several documents or steps.{avoid}"""

    def check(out):
        bad, q = [], out["queries"]
        if len(q) < 30:
            bad.append(f"only {len(q)} questions")
        for x in q:
            if loose := set(x["facts"]) - set(facts):
                bad.append(f"unknown facts {sorted(loose)}")
            if (x["type"] == "unanswerable") == bool(x["facts"]):
                bad.append(f"wrong facts for type {x['type']}: {x['query']!r}")
            if (x["type"] == "follow-up") != bool(x["before"]):
                bad.append(f"before doesn't fit type {x['type']}: {x['query']!r}")
        return "; ".join(bad[:6])

    data, meta = ask(writer, prompt, QUERIES, check)
    for n, q in enumerate(data["queries"], 1):
        q["id"] = f"{domain['id']}-{batch}-{n:02}"
    save(path, data, meta)
    return f"asked {domain['id']} {batch}: {len(data['queries'])} {meta}"


def run(jobs, workers):
    """Run jobs (the writer is each job's last item). agy jobs wait in their own queue so they don't hold up the rest."""
    failed = 0
    with cf.ThreadPoolExecutor(workers) as pool, cf.ThreadPoolExecutor(2) as slow:
        futures = [(slow if j[-1].startswith("agy/") else pool).submit(*j) for j in jobs]
        for f in cf.as_completed(futures):
            try:
                print(f.result(), flush=True)
            except QuotaReached as e:
                print("STOP", e, flush=True)
                pool.shutdown(cancel_futures=True)
                slow.shutdown(cancel_futures=True)
                return 3
            except Exception as e:  # one bad part must not lose the others; rerunning retries it
                failed += 1
                print("FAILED", type(e).__name__, str(e)[:600], flush=True)
    return 1 if failed else 0


def main():
    a = argparse.ArgumentParser()
    a.add_argument("step", choices=["plan", "write", "draw", "ask"])
    a.add_argument("domain")
    a.add_argument("--doc")
    a.add_argument("--batch", default="tune-1", help="ask: tune-N, or held-N for a batch that scores one round")
    a.add_argument("--writer", default="claude/sonnet")
    a.add_argument("--workers", type=int, default=3)
    a = a.parse_args()
    domain = load_domain(a.domain)
    if a.step == "plan":
        return plan(domain, a.writer)
    p = json.loads((CONTENT / a.domain / "plan.json").read_text())
    if a.step == "ask":
        return print(ask_batch(domain, p, a.batch, a.writer), flush=True)
    spec = {d["id"]: d for d in domain["docs"]}
    jobs = []
    shift = sum(a.domain.encode())
    for k, doc in enumerate(p["docs"]):
        if a.doc and doc["id"] != a.doc:
            continue
        hands = ROTATION[:2] if a.step == "draw" else ROTATION  # Neon needs over eight minutes for one figure
        writer = hands[(k + shift) % len(hands)] if a.writer == "auto" else a.writer
        if a.step == "write":
            jobs += [(write_part, domain, spec[doc["id"]], p, doc, n, s, writer) for n, s in enumerate(parts_of(doc), 1)]
        else:
            for path in sorted((CONTENT / a.domain / doc["id"]).glob("part-??.json")):
                blocks = json.loads(path.read_text())["blocks"]
                jobs += [(draw_one, domain, spec[doc["id"]]["look"], path, i, b, writer)
                         for i, b in enumerate(blocks) if b["type"] == "figure"]
    return run(jobs, a.workers)


if __name__ == "__main__":
    sys.exit(main())
