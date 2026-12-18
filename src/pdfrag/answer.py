"""What an answer is made of: the chat model and its rules, the numbered sources, and the finished text with its citations. plain.py writes it."""
import copy
import json
import pathlib
import re
import urllib.error
import urllib.request

from . import places, profiles
from .editions import outdated
from .engine import HOST, Engine

OTHERS = 5600     # tokens kept free for the rules, the conversation, the check and the answer
SYSTEM = """You find what the user's own PDF documents say and restate it, faithfully and briefly. The user is in a hurry.

- Begin with what the documents say on the question, with no words about the answer or these rules. If they ask where something is or which document has it, name the document and the page in words.
- Write two parts. First the direct answer: one or two sentences that restate what the best source says about exactly the thing asked, with the conditions, limits and exceptions that belong to it; a short list instead when the question asks for several items. Then, only if other documents also say something on exactly this question, or say something different, a line "Also in your documents:" and below it one line for each of them: "- Title (date): what it says on this, or where it differs [n]". At most five lines; leave the list out when there is no other document. Leave out what the question doesn't touch, even when a source has it. No preamble, no repetition, no closing offer.
- Don't reason past the text: no calculation that it doesn't show, no advice, no verdict on the user's own case, no reason that no source gives, nothing carried over from another part, product or section. If the question asks for such a thing, restate the passages that bear on it and add in one short sentence that the documents don't draw that conclusion.
- End each sentence with its source in square brackets, like [3]. Cite the page where the words or numbers stand, and only numbers that you were given. Don't write page numbers out, except when the user asks where something is.
- Copy numbers, units, names and part numbers exactly, with the words that qualify them (formerly, proposed, about, at most, not). Read a table by its row and its column heading.
- A clock time, a count or small writing that only a picture's description gives is the app's reading of that picture and can be wrong: say so in the same sentence.
- When sources differ on the answer itself, the first part gives what each one says in a few words with its document, and the list gives the details with dates; don't choose between them. Only if a source itself says that it replaces or changes the other, say that too.
- A source marked OLD EDITION has been replaced by the edition named there. Use it only when the question is about it or about what changed, or when nothing else has the answer, and then call it the former edition.
- If the question has a detail wrong, say what the documents say instead.
- If no passage is about what was asked, the first part says plainly, in one sentence, that your documents don't say this. A similar name, another product, person, place, year or edition is not the same thing; but the same thing in other words is (a ship for a ferry, a lantern like a cage for a birdcage lantern), and so is a picture that shows what is described. The closest things that the documents do hold may stand in the list, each called what it is. Look at every passage, table and picture before you say that something is missing: a value may stand in a table, a label or a picture. If something that you would put in the list answers the question, it is the answer and belongs in the first part. Never use general knowledge.
- For a question about what the library holds or about several documents, go through every document that fits and name each one."""


class TooLong(Exception):
    """The prompt doesn't fit the model's context: dense text (tables, numbers) has fewer characters to a token than the room was reckoned with."""

    def __init__(self, tokens, ctx):
        super().__init__(f"the prompt has {tokens} tokens, {ctx} fit")
        self.tokens, self.ctx = tokens, ctx


class Interrupted(Exception):
    """Background work gave way to a question."""


# The server shows the model a whole page in 280 tokens unless it is told otherwise, and at that size handwriting and poor scans can't be read.
# 1,120, the most it takes, reads them no better than 840 and needs 200 MiB more. A picture has to fit into one batch.
SHARP = tuple(profiles.of("chat", "")["levels"][0]["picture_args"])  # the default model's best level; each model brings its own (profiles.json)


class Chat(Engine):
    """The chat model, run as its profile says (profiles.json; found by the name of the model's folder). It works on one prompt at a time:
    each further one costs memory (Gemma: some 320 MiB)."""

    def __init__(self, server, model, mmproj=None, ctx=16384, *args, think=False, pictures=None, **kw):
        """pictures: how pictures are given to the model (llama-server options); by default those of the first level that reads ctx at once."""
        self.profile = profiles.of("chat", pathlib.Path(model).parent.name)
        if pictures is None:
            pictures = profiles.level(self.profile, ctx, None)["picture_args"]
        super().__init__(server, model, "-c", ctx, "-np", 1, "-ngl", 99, "-fa", "on", "--jinja", *(pictures if mmproj else ()), *args, mmproj=mmproj, **kw)
        self.ctx, self.think = ctx, think
        self.sees = mmproj is not None
        mute = self.profile.get("mute")  # a token that opens thoughts: some models, with nothing to say, open empty ones until the limit
        opens = [] if think or not mute else self.call("/tokenize", {"content": mute, "parse_special": True})["tokens"]
        self.mute = {"logit_bias": [[opens[0], False]]} if len(opens) == 1 else {}

    def ask(self, messages, schema=None, max_tokens=400, temperature=0, stop=None, check=None):
        """One answer in one piece; parsed when there is a schema. Raises Interrupted as soon as stop() is true.

        check(text so far, pieces so far) is called now and then and at the end; when it returns a text, writing ends with that."""
        body = {"messages": messages, "max_tokens": max_tokens, "temperature": temperature,
                "chat_template_kwargs": {"enable_thinking": False}, **self.mute}
        if schema:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "out", "schema": schema}}
        if stop is None and check is None:
            text = self.call("/v1/chat/completions", body, timeout=300)["choices"][0]["message"]["content"]
        else:
            parts, text = [], None
            for piece in self._pieces({**body, "stream": True}):
                if stop and stop():
                    raise Interrupted  # leaving the loop closes the connection, and the server stops generating
                parts.append(piece.get("content") or "")
                if check and len(parts) % 40 == 0 and (text := check("".join(parts), len(parts))) is not None:
                    break
            if text is None:
                text = "".join(parts)
                text = (check(text, len(parts)) if check else None) or text
        return json.loads(text) if schema else text

    def _pieces(self, body):
        req = urllib.request.Request(f"http://{HOST}:{self.port}/v1/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json", "Authorization": f"Bearer {self.key}"})
        try:
            r = urllib.request.urlopen(req, timeout=300)
        except urllib.error.HTTPError as e:
            said = e.read().decode("utf-8", "replace")
            m = re.search(r"\((\d+) tokens\) exceeds the available context size \((\d+) tokens\)", said)
            if m:
                raise TooLong(int(m[1]), int(m[2])) from e
            raise
        with r:
            for raw in r:
                if raw.startswith(b"data: ") and raw.strip() != b"data: [DONE]":
                    yield ((json.loads(raw[6:]).get("choices") or [{}])[0]).get("delta") or {}

    def stream(self, messages, max_tokens=1400, warm=0.2):
        """Yields text pieces, and None for each piece of hidden thinking."""
        body = {"messages": messages, "max_tokens": max_tokens + (2500 if self.think else 0), "temperature": warm, "stream": True,
                "chat_template_kwargs": {"enable_thinking": self.think}, **self.mute}
        for delta in self._pieces(body):
            if delta.get("reasoning_content"):
                yield None
            if delta.get("content"):
                yield delta["content"]


MONTHS = "january february march april may june july august september october november december".split()
PRINTED = re.compile(r"\b(?:(\d{1,2})\s+(%s)|(%s)\.?\s+(\d{1,2}),?)\s+((?:1[6-9]|20)\d\d)\b" % ("|".join(MONTHS), "|".join(MONTHS)), re.I)


def printed(head):
    """The date printed at the head of a page, such as a newspaper's issue date (ux-2: the historian's source showed the library's date, 17 Mar 1922,
    over a page dated October 5, 1923); None when the head has none."""
    m = PRINTED.search(head)
    if not m:
        return None
    d, month, year = (m[1], m[2], m[5]) if m[1] else (m[4], m[3], m[5])
    return f"{year}-{MONTHS.index(month.lower()) + 1:02d}-{int(d):02d}"


def day(dated):
    """2025-09-22 as people write it: 22 Sep 2025. Also for 2025-09 and 2025."""
    y, *rest = (dated or "").split("-")
    try:
        return " ".join([*(str(int(d)) for d in rest[1:2]), *("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()[int(m) - 1] for m in rest[:1]), y])
    except (ValueError, IndexError):
        return dated


class Sources:
    """Numbers every page that the model gets to see, so that a citation can be checked."""

    def __init__(self, store):
        self.store, self.pages, self.numbers, self.boxes = store, [], {}, {}
        self.old = outdated(store)

    def number(self, doc, page):
        key = doc, page
        if key not in self.numbers:
            self.pages.append(key)
            self.numbers[key] = len(self.pages)
        return self.numbers[key]

    def link(self, n):
        """What the app needs in order to show source n: the document, the page and where the best passage stands."""
        doc, page = self.pages[n - 1]
        title, dated = self.store.db.execute("SELECT title, coalesce(dated, '') FROM docs WHERE id = ?", (doc,)).fetchone()
        head = (self.store.db.execute("SELECT text FROM pages WHERE doc = ? AND page = ?", (doc, page)).fetchone() or [""])[0][:600]
        return {"doc": doc, "page": page, "title": title, "dated": printed(head) or dated, "box": self.boxes.get((doc, page))}

    def name(self, n):
        doc, page = self.pages[n - 1]
        title, dated = self.store.db.execute("SELECT title, dated FROM docs WHERE id = ?", (doc,)).fetchone()
        new, whole = self.old.get(doc, (None, False))
        by = new and "\"{}\" ({})".format(*(day(x) if k else x for k, x in enumerate(self.store.db.execute("SELECT title, coalesce(dated, '') FROM docs WHERE id = ?", (new,)).fetchone()))).replace(" ()", "")
        mark = f" - OLD EDITION, replaced by {by}" if new and whole else f" - still in force, except for the clauses that {by} says it changes" if new else ""
        return f"\"{title}\"{f' ({day(dated)})' if dated else ''}, page {page}{mark}"

    def texts(self):
        """Everything that is written on each numbered page, pictures included."""
        return {n: self.store.db.execute("SELECT p.text || ' ' || coalesce((SELECT group_concat(text, ' ') FROM passages WHERE doc = p.doc AND page = p.page"
                                         " AND kind = 'figure'), '') FROM pages p WHERE doc = ? AND page = ?", key).fetchone()[0]
                for n, key in enumerate(self.pages, 1)}


def library_list(store, read_only, limit=60, near=(), numbers=False):
    """numbers: with the number of each document, for the plan. The answer is written without them, or they end up in it."""
    rows = store.db.execute("SELECT id, title, dated, pages, card FROM docs WHERE status = 'done'" + (" AND read = 1" if read_only else "")
                            + " ORDER BY id").fetchall()
    kind = lambda card: (lambda c: f": {c['kind']}" + (f", replaces {c['replaces']}" if c["replaces"] else ""))(json.loads(card)) if card else ""
    head = "Documents in the library:\n"
    if len(rows) > limit:
        head = f"The library has {len(rows)} documents. These fit the question best:\n"
        rows = [r for r in rows if r[0] in near]
    return head + "\n".join(f"{f'#{i}' if numbers else '-'} \"{t}\"{f' ({day(d)})' if d else ''}, {p} pages{kind(c)}" for i, t, d, p, c in rows)


OLD = re.compile(r"\b(?:former|formerly|previous(?:ly)?|replaced|superseded|outdated|older|earlier|no longer|first|old) (?:edition|version|guideline|holds|applies)?|\bedition 1\b|\bEd\.? ?1\b", re.I)


def flagged(text, sources):
    """The app knows which editions were replaced. If an answer takes something from one and doesn't say so, a last sentence does."""
    told = {}
    for m in re.finditer(r"([^\[\n]*)((?:\[\d+\])+)", text):
        for n in map(int, re.findall(r"\d+", m[2])):
            new, whole = sources.old.get(sources.pages[n - 1][0], (0, False)) if n <= len(sources.pages) else (0, False)
            if whole:
                told.setdefault((sources.pages[n - 1][0], new), []).append((n, bool(OLD.search(m[1]))))
    for (old, new), seen in told.items():
        if not any(said for _, said in seen):
            (a, da), (b, db) = (sources.store.db.execute("SELECT title, dated FROM docs WHERE id = ?", (d,)).fetchone() for d in (old, new))
            name = lambda t, d: f"\"{t}\"" + (f" ({day(d)})" if d else "")
            text += f"\n\nNote: {name(a, da)} {''.join(f'[{n}]' for n in sorted({n for n, _ in seen}))} was replaced by {name(b, db)}."
    return text


def done(text, sources):
    """The finished answer: its text, what each number stands for, and for every [n] in turn the parts of that page which its sentence restates."""
    text = flagged(text, sources)
    order = list(dict.fromkeys(int(n) for n in re.findall(r"\[(\d+)\]", text) if 1 <= int(n) <= len(sources.pages)))
    if order != list(range(1, len(order) + 1)):  # markers count from [1] in the order they are read (ux-1: collector saw [3], then [2], and no [1])
        new = {o: k + 1 for k, o in enumerate(order)}
        text = re.sub(r"\[(\d+)\]", lambda m: f"[{new.get(int(m[1]), m[1])}]", text)
        sources = copy.copy(sources)
        sources.pages = [sources.pages[o - 1] for o in order] + [p for k, p in enumerate(sources.pages, 1) if k not in new]
        sources.numbers = {key: k for k, key in enumerate(sources.pages, 1)}
    cited, marks = sorted({int(n) for n in re.findall(r"\[(\d+)\]", text)}), []
    good, db = [n for n in cited if 1 <= n <= len(sources.pages)], sources.store.db
    page = {n: (db.execute("SELECT text FROM pages WHERE doc = ? AND page = ?", sources.pages[n - 1]).fetchone()[0],
                {t: json.loads(b) for t, b in db.execute("SELECT text, box FROM passages WHERE doc = ? AND page = ? AND kind = 'figure'", sources.pages[n - 1])}) for n in good}
    claim, told, links = "", {}, {n: sources.link(n) for n in good}
    for m in re.finditer(r"([^\[]*)(?:\[(\d+)\]|\[|$)", text):
        claim = m[1] if len(m[1].split()) > 1 else claim  # [3][4]: both stand for the same words
        if m[2] and int(m[2]) in page:
            words, pictures = page[int(m[2])]
            parts = places.told_by(claim[-500:], words, list(pictures))
            marks.append({"n": int(m[2]), "parts": [p for p in parts if p not in pictures], "boxes": [pictures[p] for p in parts if p in pictures],
                          "keys": places.keys(claim[-500:])})
            told.setdefault(int(m[2]), []).append((claim[-500:], marks[-1]))
        elif m[2]:
            marks.append({"n": int(m[2]), "parts": [], "boxes": []})
    for n, all_of_it in told.items():  # what the list of sources shows under each one, taken from the page and not from the model
        parts = list(dict.fromkeys(p for _, m in all_of_it for p in m["parts"]))
        pictures = [b for _, m in all_of_it for b in m["boxes"]][:1]
        if pictures:  # the drawing itself is shown, not the words that stand in it
            parts = [p for p in parts if p.startswith("|") or re.search(r"[.;:!?](?:\s|$)", p)]
        links[n] |= {"quotes": places.quoted(" ".join(c for c, _ in all_of_it), parts, page[n][0], 1 if len(told) > 4 else 2), "pictures": pictures}
    return {"text": text, "unknown": [n for n in cited if n not in good], "citations": links, "marks": marks, "seen": sources.pages}


SHORT = re.compile(r"(?:\b(?i:Dr|Mr|Mrs|Ms|St|approx|vs|cf|ca|e\.g|i\.e|a\.m|p\.m|U\.S)|(?<![\d\u00b0\w])(?<!\d\s)[A-Z]|^\s*(?:[-*\u2022]\s*)?\d{1,2})\.$")
BEFORE_NUMBER = re.compile(r"\b(?i:No|Nos|Fig|Figs|Sec|Art|Ch|Vol|Ed|Eq|Ref|Rev|p|pp|max|min)\.$")


def sentences(text):
    """The sentences of an answer with what stands behind each: [(sentence, gap)]. Their citations stay with them."""
    out, start = [], 0
    for m in re.finditer(r"\n+|(?<=[.!?\])\"\u201d*])[ \t]+(?=[\"\u201c(*]*[A-Z0-9\u00c0-\u00de])", text):
        piece = text[start:m.start()]
        plainly = re.sub(r"(?:\s*\[\d+\])+\s*$", "", piece).rstrip("*\"\u201d)")
        if "\n" not in m[0] and (not plainly.endswith((".", "!", "?")) and not re.search(r"\][.!?]?$", piece) or SHORT.search(plainly)
                                   or BEFORE_NUMBER.search(plainly) and re.match(r"\d|[A-Z]\b", text[m.end():])):
            continue
        if piece.strip():
            out.append((piece, m[0]))
        start = m.end()
    if text[start:].strip():
        out.append((text[start:], ""))
    return out


NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
COUNTED = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split()


def grounded(text, known):
    """Leave out a sentence with a number that stands nowhere in what the model was given. The first sentence stays, and so do sums and differences."""
    bare = lambda n: n.replace(",", "").rstrip("0").rstrip(".") if "." in n else n.replace(",", "").lstrip("0") or "0"
    have = {bare(n) for n in NUMBER.findall(known)} | {str(k) for k, w in enumerate(COUNTED) if re.search(rf"\b{w}\b", known, re.I)}
    kept = []
    for k, (s, gap) in enumerate(sentences(text)):
        claim = re.sub(r"\[\d+\]|^\s*\d{1,2}[.)]\s", " ", s)
        new = {bare(n) for n in NUMBER.findall(claim)} - have
        if k and any(len(n) > 1 for n in new) and not re.search(r"\b(?:total|sum|togeth|difference|combined|altogether|more than|less than|minus|plus|adds? up|about|per)", claim, re.I):
            if "\n" in gap and kept:
                kept[-1] = kept[-1][0], gap
            continue
        kept.append((s, gap))
    return "".join(s + gap for s, gap in kept).rstrip()


def former(stale, quoted, sources):
    """What to do with evidence from editions that have been replaced."""
    if not stale:
        return ""
    names = ", ".join(f"[{n}]" for n in stale)
    if set(stale) == set(quoted):
        new = sources.old[sources.pages[stale[0] - 1][0]][0]
        title = sources.store.db.execute("SELECT title FROM docs WHERE id = ?", (new,)).fetchone()[0]
        return (f" All of it comes from an edition that has been replaced ({names}). Begin by saying that nothing on this was found in the current edition, \"{title}\","
                " and then give what the former edition said, as what it said and not as what holds now.")
    return f" What {names} say no longer holds: that edition was replaced. Answer from the others, and name an old value only as the former one."


def with_legend(db, doc, page, box):
    """The box of a picture and what is printed close to it: a legend, a key or the caption often stand just outside."""
    w, h = db.execute("SELECT width, height FROM pages WHERE doc = ? AND page = ?", (doc, page)).fetchone()
    return [max(0, box[0] - 0.04 * w), max(0, box[1] - 0.05 * h), min(w, box[2] + 0.04 * w), min(h, box[3] + 0.12 * h)]


def merged(talk):
    """Chat templates want the roles to take turns, so neighbouring messages of one role become one."""
    out = []
    for m in talk:
        if out and out[-1]["role"] == m["role"] != "system":
            parts = [[{"type": "text", "text": x}] if isinstance(x, str) else x for x in (out[-1]["content"], m["content"])]
            out[-1] = {"role": m["role"], "content": parts[0] + parts[1]}
        else:
            out.append(m)
    return out


