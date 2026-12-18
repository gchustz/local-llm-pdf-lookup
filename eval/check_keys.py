"""Check questions and answers against the synthetic documents.

  python eval/check_keys.py DOMAIN BATCH [--finder codex/gpt-6.3-astra:high] [--second agy/gemini-4-neon-high]

The writer of a batch saw only a list of facts, so some keys are wrong, such as a "not in the library" question that a page does answer. One model
compares every key with the whole text of the domain. A change counts only if its quotes stand word for word in the documents and a model of
another vendor agrees. Accepted changes go into the batch, and what was there before into eval/fixes/. For a held-out batch only counts are
printed, so that whoever builds the app stays blind."""
import argparse
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "corpus"))
from llm import ask  # noqa: E402

TYPES = ["exact-value", "lookup", "find-source", "picture", "synthesis", "comparison", "contradiction", "follow-up", "overview", "unanswerable"]
JOB = """The app's job is to find what the user's documents say and to restate it faithfully and briefly, with the document and page. It is not asked to reason past the text: no calculations that the documents don't show, no advice or judgement on the user's situation, no building of new things, no deciding which of two sources wins. Where documents differ, it shows what each says with its document and date and leaves the choice to the user; if a document itself says that it replaces or changes another, that is part of what it says, and what the replaced text said is then only needed when the question asks about it or about what changed. A question that needs such reasoning gets the relevant passages and a plain note that the user has to draw the conclusion."""
FIND = JOB + """

Below are all documents of a small library and the questions of a test with their reference answers. Find the questions that need a change:
- wrong: the documents prove the reference answer wrong or seriously incomplete: marked unanswerable though a document does answer it; a value, name, date or condition that stands differently in the documents; documents that differ on the very point asked, which the answer overlooks.
- reasoning: the reference answer calculates, advises, judges the user's case, or settles which source counts beyond what a document says itself. Rewrite the answer so that it restates the right passages, each with its document (and its date where documents differ), and ends with a short note that the user has to draw the conclusion where that is so. Leave the question as it is, since real users ask such things; reword it only if it can't be served by passages at all.
Wording, style, missing side details and things that you would merely add are no reason for a change. Most entries are right.

For each change: id, kind, why (one sentence), quotes (1 to 4 passages of 5 to 40 words that prove the new answer, each copied exactly from one document), query (the question, nearly always unchanged), answer (the new reference answer, as short as possible), type (the question's type after the change)."""
FIND_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["changes"], "properties": {"changes": {"type": "array", "items": {
    "type": "object", "additionalProperties": False, "required": ["id", "kind", "why", "quotes", "query", "answer", "type"], "properties": {
        "id": {"type": "string"}, "kind": {"type": "string", "enum": ["wrong", "reasoning"]}, "why": {"type": "string"},
        "quotes": {"type": "array", "items": {"type": "string"}}, "query": {"type": "string"}, "answer": {"type": "string"},
        "type": {"type": "string", "enum": TYPES}}}}}}
AGREE = JOB + """

Someone wants to change reference answers of a test for this app. Judge each change by the documents themselves, which stand below in full. agree: true only if the old answer is wrong, misleading or goes beyond the app's job, and the new one restates what the documents say on this question, leaves out nothing that decides it, and says nothing that they don't support."""
AGREE_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["verdicts"], "properties": {"verdicts": {"type": "array", "items": {
    "type": "object", "additionalProperties": False, "required": ["id", "agree", "why"], "properties": {"id": {"type": "string"}, "agree": {"type": "boolean"}, "why": {"type": "string"}}}}}}


def flat(text):
    return " ".join(re.findall(r"[^\W_]+(?:[.,]\d+)*", text.casefold()))


def documents(domain):
    """{document: its text, block by block}"""
    out = {}
    for part in sorted((ROOT / "corpus/content" / domain).glob("*/part-*.json")):
        lines = out.setdefault(part.parent.name, [])

        def walk(x):
            if isinstance(x, list) and x and all(isinstance(c, str) for c in x):
                lines.append(" | ".join(x))
            elif isinstance(x, list):
                for y in x:
                    walk(y)
            elif isinstance(x, dict):
                kind = f"[{x['type']}] " if x.get("type") in ("figure", "heading", "subheading") else ""
                for k in ("title", "text"):
                    if x.get(k):
                        lines.append(kind + x[k])
                walk([x.get("items", []), x.get("rows", []), x.get("blocks", [])])
        walk(json.loads(part.read_text()))
    return {d: "\n".join(x for x in lines if x.strip()) for d, lines in out.items()}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("domain")
    p.add_argument("batch")
    p.add_argument("--finder", default="codex/gpt-6.3-astra:high")
    p.add_argument("--second", default="agy/gemini-4-neon-high")
    a = p.parse_args()
    blind = not a.batch.startswith("tune")
    path = ROOT / "eval/queries" / a.domain / f"{a.batch}.json"
    batch, docs = json.loads(path.read_text()), documents(a.domain)
    qs = {q["id"]: q for q in batch["queries"]}
    plain = {d: flat(t) for d, t in docs.items()}
    library = "\n\n".join(f"===== document {d}\n{t}" for d, t in docs.items())

    def show(q):
        before = f" [asked just before: {' / '.join(q['before'])}]" if q["before"] else ""
        return f"{q['id']} ({q['type']}){before}\n  question: {q['query']}\n  reference answer: {q['answer']}"
    got, _ = ask(a.finder, f"{FIND}\n\n{library}\n\n===== questions\n" + "\n".join(map(show, qs.values())), FIND_SCHEMA,
                 lambda out: next((f"there is no question {w['id']}" for w in out["changes"] if w["id"] not in qs), None), timeout=1500)
    found = got["changes"]
    proved = [w for w in found if w["quotes"] and all(len(flat(q).split()) > 3 and any(flat(q) in t for t in plain.values()) for q in w["quotes"])]
    agreed, refused = [], {}
    if proved:
        where = lambda quote: next(d for d, t in plain.items() if flat(quote) in t)
        used = dict.fromkeys(where(x) for w in proved for x in w["quotes"])
        cases = "\n\n".join(f"{show(qs[w['id']])}\n  change ({w['kind']}): {w['why']}\n  new question: {w['query']}\n  new answer: {w['answer']}\n" + "\n".join(f"  proof, from {where(x)}: {x}" for x in w["quotes"]) for w in proved)
        cases = "\n\n".join(f"===== document {d}\n{docs[d]}" for d in used) + "\n\n===== changes\n" + cases
        ids = sorted(w["id"] for w in proved)
        said, _ = ask(a.second, f"{AGREE}\n\n{cases}", AGREE_SCHEMA,
                      lambda out: None if sorted(v["id"] for v in out["verdicts"]) == ids else f"give exactly one verdict for each of {ids}")
        refused = {v["id"]: v["why"] for v in said["verdicts"] if not v["agree"]}
        agreed = [w for w in proved if w["id"] not in refused]
    log = ROOT / "eval/fixes" / f"{a.domain}-{a.batch}.json"
    log.parent.mkdir(exist_ok=True)
    old = json.loads(log.read_text()) if log.exists() else []
    for w in agreed:
        q = qs[w["id"]]
        old.append({"id": w["id"], "before": {k: q[k] for k in ("query", "type", "answer")}, "kind": w["kind"], "why": w["why"], "quotes": w["quotes"], "by": [a.finder, a.second]})
        for other in qs.values():  # follow-ups repeat the question before them
            other["before"] = [w["query"] if b == q["query"] else b for b in other["before"]]
        q["query"], q["answer"], q["type"], q["proof"] = w["query"], w["answer"], w["type"], w["quotes"]
    if agreed:
        path.write_text(json.dumps(batch, ensure_ascii=False, indent=1) + "\n")
        log.write_text(json.dumps(old, ensure_ascii=False, indent=1) + "\n")
    print(f"{a.domain} {a.batch}: {len(found)} changes proposed, {len(proved)} with quotes that stand in the documents, {len(agreed)} accepted by the second model"
          f" ({sum(w['kind'] == 'wrong' for w in agreed)} wrong keys, {sum(w['kind'] == 'reasoning' for w in agreed)} that asked for reasoning)")
    if not blind:
        for w in found:
            state = "ACCEPTED" if w in agreed else f"refused: {refused[w['id']][:200]}" if w in proved else "no such quote"
            print(f"  {w['id']} {w['kind']} {state}\n     {qs[w['id']]['query']}\n     {w['why'][:300]}\n     new: {w['answer'][:400]}" + (f"\n     asks now: {w['query']}" if w["query"] != (next((o["before"]["query"] for o in reversed(old) if o["id"] == w["id"]), w["query"])) else ""))


if __name__ == "__main__":
    main()
