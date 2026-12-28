"""What an answer is made of: the chat model and its rules, the numbered sources, and the finished text with its citations. plain.py writes it."""
import copy
import datetime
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


class Read(str):
    share = 0.0

    @classmethod
    def of(cls, progress):
        new = cls()
        kept = progress.get("cache") or 0
        new.share = min(1.0, max(0.0, (progress["processed"] - kept) / max(1, progress["total"] - kept)))
        return new


class Chat(Engine):
    """The chat model, run as its profile says (profiles.json; found by the name of the model's folder). It works on one prompt at a time:
    each further one costs memory (Gemma: some 320 MiB)."""
    effort = ""

    def __init__(self, server, model, mmproj=None, ctx=16384, *args, think=False, pictures=None, **kw):
        """pictures: how pictures are given to the model (llama-server options); by default those of the first level that reads ctx at once."""
        self.profile = profiles.of("chat", pathlib.Path(model).parent.name)
        if pictures is None:
            pictures = profiles.level(self.profile, ctx, None)["picture_args"]
        self.effort = self.profile.get("reasoning_effort") or ""
        extra = ("--reasoning-effort", self.effort) if self.effort else ()
        super().__init__(server, model, "-c", ctx, "-np", 1, "-ngl", 99, "-fa", "on", "--jinja", *extra, *self.profile.get("quick", ()), *(pictures if mmproj else ()), *args, mmproj=mmproj, **kw)
        self.ctx, self.think = ctx, think
        self.sees = mmproj is not None
        mute = self.profile.get("mute")  # a token that opens thoughts: some models, with nothing to say, open empty ones until the limit
        opens = [] if think or self.effort or not mute else self.call("/tokenize", {"content": mute, "parse_special": True})["tokens"]
        self.mute = {"logit_bias": [[opens[0], False]]} if len(opens) == 1 else {}

    def _template_kwargs(self, thinking=False):
        return {"reasoning_effort": self.effort} if self.effort else {"enable_thinking": thinking}

    @staticmethod
    def _clean_content(text):
        if "<|channel|>final<|message|>" in text:
            text = text.rsplit("<|channel|>final<|message|>", 1)[1]
        return text.replace("<|return|>", "").replace("<|end|>", "")

    def ask(self, messages, schema=None, max_tokens=400, temperature=0, stop=None, check=None):
        """One answer in one piece; parsed when there is a schema. Raises Interrupted as soon as stop() is true.

        check(text so far, pieces so far) is called now and then and at the end; when it returns a text, writing ends with that."""
        limit = max_tokens + (1024 if self.effort else 0)
        body = {"messages": messages, "max_tokens": limit, "temperature": temperature,
                "chat_template_kwargs": self._template_kwargs(False), **self.mute}
        if schema:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "out", "schema": schema}}
        if stop is None and check is None:
            text = self._clean_content(self.call("/v1/chat/completions", body, timeout=300)["choices"][0]["message"].get("content") or "")
        else:
            parts, text = [], None
            for piece in self._pieces({**body, "stream": True}):
                if stop and stop():
                    raise Interrupted  # leaving the loop closes the connection, and the server stops generating
                parts.append(piece.get("content") or "")
                if check and len(parts) % 40 == 0 and (text := check(self._clean_content("".join(parts)), len(parts))) is not None:
                    break
            if text is None:
                text = self._clean_content("".join(parts))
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
                    said = json.loads(raw[6:])
                    if said.get("prompt_progress"):
                        yield {"progress": said["prompt_progress"]}
                    yield ((said.get("choices") or [{}])[0]).get("delta") or {}

    def stream(self, messages, max_tokens=1400, warm=0):
        """Yields text pieces, and None for each piece of hidden thinking. warm: the temperature; see plain.AGAIN."""
        limit = max_tokens + (2500 if (self.think or self.effort) else 0)
        body = {"messages": messages, "max_tokens": limit, "temperature": warm, "stream": True, "return_progress": True,
                "chat_template_kwargs": self._template_kwargs(self.think), **self.mute}
        for delta in self._pieces(body):
            if delta.get("progress"):
                yield Read.of(delta["progress"])
            if delta.get("reasoning_content"):
                yield None
            if delta.get("content"):
                piece = delta["content"].replace("<|return|>", "").replace("<|end|>", "")
                if piece:
                    yield piece


MONTHS = "january february march april may june july august september october november december".split()
PRINTED = re.compile(r"\b(?:(\d{1,2})\s+(%s)|(%s)\.?\s+(\d{1,2}),?)\s+((?:1[6-9]|20)\d\d)\b" % ("|".join(MONTHS), "|".join(MONTHS)), re.I)


NOT_ISSUE = re.compile(r"\b(?:due|until|before|after|deadline|exams?|expir\w*|effective|valid|from|closing|opens?|starts?|ends?|ending|received|paid|"
                       r"payable|takes? place|held|reopened|on or|begins?|beginning|commenc\w*|runs?|dispatch\w*|deliver\w*|shipped|ordered|order date|charging|charges?|birth|born|retire\w*|renewal|renews?)\b", re.I)
WEEKDAY = re.compile(r"\b(?:mon|tues|wednes|thurs|fri|satur|sun)day\b,?", re.I)
SPAN = re.compile(r"\b((?:1[6-9]|20)\d\d)\s*[-\u2013\u2014]\s*((?:1[6-9]|20)\d\d)\b")
DATE_LABEL = re.compile(r"\b(?:statement\s+|invoice\s+|meeting\s+|issue\s+)?date\s*:\s*$", re.I)


def printed(text, last=False):
    """The first date, or the last, that the text prints as its own; see issue_dates."""
    found = None
    for _, found in issue_dates(text):
        if not last:
            break
    return found


def issue_dates(text):
    """(where its line ends, the date) for each date that a page prints as its own, such as a newspaper's issue date (ux-2: the historian's source showed the library's date, 17 Mar 1922,
    over a page dated October 5, 1923). Only a date that heads something counts: a heading, a masthead (Vol. ..., a line
    in capitals), "Issued ...", or a line that is little more than the date (a letter's "Corriwen Falls, 6 May 1921"). ux-4: the first date on a
    page stood for it, so an invoice's due date, an exam date inside a slide and a date in an article's text were shown as the source's date."""
    for m in PRINTED.finditer(text):
        start, end = text.rfind("\n", 0, m.start()) + 1, text.find("\n", m.end()) % (len(text) + 1)
        line = text[start:end].strip()
        if not line.startswith("|"):  # a cell of a picture's text ([picture: ... | Corriwen Falls, 6 May 1921 | My own dear ...]); a table row stays whole
            line = next(c for c in re.split(r"(?<=\|)|(?=\|)", line) if m[0] in c).strip(" |")
        before = line[:line.find(m[0])]
        rest = re.sub(r"[\W\d_]+", " ", WEEKDAY.sub("", line.replace(m[0], ""))).strip()
        if re.search(r"\b(?:birth|born|retire\w*)\W*$", before, re.I) or re.search(r"\b(?:birth|retirement)\s+date\W*$", before, re.I):
            continue
        issued = (re.match(r"\W*(?:issued|dated|published)\b|#{1,2}\s|\W*V[oa]l\.\s*[XVILC\d]+", line, re.I)
                  or (DATE_LABEL.search(before) and not NOT_ISSUE.search(before[max(0, len(before) - 25):])))
        head = re.sub(r"[\W\d_]+", " ", WEEKDAY.sub("", before)).strip()
        opens = len(head) <= 30 and not NOT_ISSUE.search(head)  # "Regular Meeting, Monday, 9 October 1922 Called to order ..."
        if not (issued or opens or not NOT_ISSUE.search(line) and (rest and rest == rest.upper() or len(rest) <= 30)):
            continue
        d, month, year = (m[1], m[2], m[5]) if m[1] else (m[4], m[3], m[5])
        if int(year) <= datetime.date.today().year + 1:
            yield end, f"{year}-{MONTHS.index(month.lower()) + 1:02d}-{int(d):02d}"


def day(dated):
    """2025-09-22 as people write it: 22 Sep 2025. Also for 2025-09 and 2025."""
    y, *rest = (dated or "").split("-")
    try:
        return " ".join([*(str(int(d)) for d in rest[1:2]), *("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()[int(m) - 1] for m in rest[:1]), y])
    except (ValueError, IndexError):
        return dated


BUNDLE = 1  # 1: a passage from a bundle of dated parts is named with the date of its part, as the window's citation shows it, and not with the bundle's


class Sources:
    """Numbers every page that the model gets to see, so that a citation can be checked."""

    def __init__(self, store):
        self.store, self.pages, self.numbers, self.boxes, self.issues, self.parts = store, [], {}, {}, {}, {}
        self.old = outdated(store)

    def number(self, doc, page):
        key = doc, page
        if key not in self.numbers:
            self.pages.append(key)
            self.numbers[key] = len(self.pages)
        return self.numbers[key]

    def _part_date(self, dates, page, text, at):
        line = text.find("\n", at + 1) % (len(text) + 1)  # a passage that opens with the date is under it
        when = next((w for p, end, w in reversed(dates) if p < page or p == page and end <= line), None)
        for p, end, w in dates:
            if p == page and line < end <= at + 600:
                if "\n|" not in text[at:text.rfind("\n", 0, end - 1) + 1] and text[at:at + 1] != "|" and re.search(r"\bdate\b", text[text.rfind("\n", 0, end - 1) + 1:end], re.I):
                    when = w
                break
        return when

    def link(self, n, at=None):
        """What the app needs in order to show source n: the document, the page and where the best passage stands. at: where on the page the
        quoted words stand; for a bundle of dated parts (issued()), or an undated document, the date is the part's date at or above that line
        (or a header date shortly below it); for any other dated document, the document's own date stays."""
        doc, page = self.pages[n - 1]
        title, dated = self.store.db.execute("SELECT title, coalesce(dated, '') FROM docs WHERE id = ?", (doc,)).fetchone()
        when = None
        dates = self.issued(doc) if BUNDLE else []
        years = SPAN.search(title)  # "four issues, 1922-1925", dated 1922: that is its first part's date, and says nothing about a page that prints none
        first = bool(years and not dates and dated and years[1] <= dated[:4] < years[2])  # (ux-6 historian: wages of 1923 under 17 March 1922)
        if first:
            dated = f"{years[1]}-{years[2]}"
        if dates or first or not dated:
            own = (self.store.db.execute("SELECT text FROM pages WHERE doc = ? AND page = ?", (doc, page)).fetchone() or ("",))[0] or ""
            if not dates:
                dates = [(page, end, w) for end, w in issue_dates(own)]
            if at is not None:
                when = self._part_date(dates, page, own, at)
            else:
                when = next((w for p, end, w in dates if p == page and end <= 600), None)
        return {"doc": doc, "page": page, "title": title, "dated": when or dated, "box": self.boxes.get((doc, page))}

    def issued(self, doc):
        """[(page, where its line ends, date)] of a document that is a bundle of dated parts: a year of bank statements, letters, minutes, a paper's
        issues, a garden diary. [] for any other: it has four dates of its own at least, and one for every other page (annual reports print four)."""
        if doc not in self.issues:
            found = [(p, at, when) for p, text in self.store.db.execute("SELECT page, text FROM pages WHERE doc = ? ORDER BY page", (doc,))
                     for at, when in issue_dates(text or "")]
            pages = self.store.db.execute("SELECT count(*) FROM pages WHERE doc = ?", (doc,)).fetchone()[0]
            self.issues[doc] = found if len({when for *_, when in found}) >= max(4, pages / 2) else []
        return self.issues[doc]

    def part(self, n, text, starts):
        """Notes which dated parts of its document the passages of page n belong to: the last date printed at or above each (starts: where they begin in text),
        or the one of a line such as "Statement date: ..." shortly under it, when it is the head of that statement."""
        doc, page = self.pages[n - 1]
        if BUNDLE and (dates := self.issued(doc)):
            for at in sorted(starts):
                when = self._part_date(dates, page, text, at)
                if when and when not in self.parts.setdefault((doc, page), []):
                    self.parts[doc, page].append(when)

    def name(self, n):
        doc, page = self.pages[n - 1]
        title, dated = self.store.db.execute("SELECT title, dated FROM docs WHERE id = ?", (doc,)).fetchone()
        own = self.parts.get((doc, page), [])
        dated = own[0] if len(own) == 1 else "" if len(own) > 1 else dated
        new, whole = self.old.get(doc, (None, False))
        by = new and "\"{}\" ({})".format(*(day(x) if k else x for k, x in enumerate(self.store.db.execute("SELECT title, coalesce(dated, '') FROM docs WHERE id = ?", (new,)).fetchone()))).replace(" ()", "")
        mark = f" - OLD EDITION, replaced by {by}" if new and whole else f" - still in force, except for the clauses that {by} says it changes" if new else ""
        return f"\"{title}\"{f' ({day(dated)})' if dated else ''}, page {page}{f' (parts dated {", ".join(map(day, own))})' if len(own) > 1 else ''}{mark}"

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


def _prune_clusters(text, sources):
    """In a multi-marker cluster [a][b], drop markers whose page only matches a table's column-name row, or adds no real support beyond the kept marker(s)."""
    from .evidence import words as _words
    from .search import STOP as _STOP

    db, cache = sources.store.db, {}
    stems = lambda t: {w if places.NUMBER.search(w) else w[:5] for w in _words(re.sub(r"\[\d+\]", " ", t)) if (len(w) > 1 and w not in _STOP) or places.NUMBER.search(w)}

    def page_of(n):
        if n not in cache:
            key = sources.pages[n - 1]
            row = db.execute("SELECT text FROM pages WHERE doc = ? AND page = ?", key).fetchone()
            pics = {t: json.loads(b) for t, b in db.execute("SELECT text, box FROM passages WHERE doc = ? AND page = ? AND kind = 'figure'", key)}
            ptxt = row[0] if row else ""
            cache[n] = (ptxt, pics, places.headers_of(ptxt))
        return cache[n]

    def keep(m):
        lead, raw = m[1], m[2]
        nums = list(dict.fromkeys(int(x) for x in re.findall(r"\d+", raw)))
        valid = [n for n in nums if 1 <= n <= len(sources.pages)]
        if len(valid) < 2:
            return m[0]
        claim = lead[-500:]
        clean = places.clean_claim(claim)
        c_stems = stems(clean)
        c_nums = places.num_keys(re.sub(r'"[^"\n]{3,200}"', " ", clean))
        info, hdr_only = {}, set()
        for n in valid:
            ptxt, pics, hdrs = page_of(n)
            parts = places.told_by(claim, ptxt, list(pics))
            has_pic = any(p in pics for p in parts)
            non_hdr = [p for p in parts if p not in pics and p not in hdrs]
            if not has_pic and parts and not non_hdr:
                hdr_only.add(n)
            info[n] = {
                "pic": has_pic,
                "stems": (set().union(*(stems(p) for p in non_hdr)) if non_hdr else set()) & c_stems,
                "page_stems": stems(ptxt) & c_stems,
                "nums": (set().union(*(places.num_keys(p) for p in non_hdr)) if non_hdr else set()) & c_nums,
            }
        drop = set(hdr_only) if len(hdr_only) < len(valid) else set()
        rem = [n for n in valid if n not in drop]
        if len(rem) >= 2 and len(c_stems) >= 4:
            order = sorted(rem, key=lambda n: (info[n]["pic"], len(info[n]["nums"]), len(info[n]["stems"])), reverse=True)
            kept, kept_stems, kept_nums = [], set(), set()
            for n in order:
                it = info[n]
                if not kept or it["pic"]:
                    kept.append(n)
                    kept_stems |= it["stems"]
                    kept_nums |= it["nums"]
                    continue
                kept_cov = len(kept_stems) / len(c_stems)
                strong_kept = bool(c_nums) and c_nums <= kept_nums and kept_cov >= 0.35
                cov = len(it["stems"]) / len(c_stems)
                adds_on_page = bool((c_stems - kept_stems) & it["page_stems"])
                if strong_kept and not it["nums"] and not adds_on_page and not (it["stems"] - kept_stems) and (len(it["stems"]) <= 2 or cov < 0.25):
                    drop.add(n)
                else:
                    kept.append(n)
                    kept_stems |= it["stems"]
                    kept_nums |= it["nums"]
        if not drop:
            return m[0]
        kept_out = [n for n in nums if n not in drop]
        return lead + "".join(f"[{n}]" for n in kept_out)

    return re.sub(r"([^\[\n]{8,})((?:\[\d+\]){2,})", keep, text)


def done(text, sources, skip=()):
    """The finished answer: its text, what each number stands for, and for every [n] in turn the parts of that page which its sentence restates."""
    text = text if "flagged" in skip else flagged(text, sources)
    text = text if "prune_clusters" in skip else _prune_clusters(text, sources)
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
    claim, told, links, denials = "", {}, {n: sources.link(n) for n in good}, []
    for m in re.finditer(r"([^\[]*)(?:\[(\d+)\]|\[|$)", text):
        claim = m[1] if len(m[1].split()) > 1 else claim  # [3][4]: both stand for the same words
        if m[2] and int(m[2]) in page:
            words, pictures = page[int(m[2])]
            denial = places.not_given(claim[-500:])
            parts = places.told_by(claim[-500:] if denial is None else denial, words, list(pictures))
            marks.append({"n": int(m[2]), "parts": [p for p in parts if p not in pictures], "boxes": [pictures[p] for p in parts if p in pictures],
                          "keys": places.keys(claim[-500:] if denial is None else denial)})
            if denial is not None:
                denials.append(marks[-1])
            told.setdefault(int(m[2]), []).append((claim[-500:], marks[-1]))
        elif m[2]:
            marks.append({"n": int(m[2]), "parts": [], "boxes": []})
    for d in denials:  # a sentence that says the page gives no number is marked where another sentence citing that page says what it does give
        after = marks[marks.index(d) + 1:] + marks[:marks.index(d)][::-1]
        if other := next((o for o in after if o["n"] == d["n"] and o not in denials and (o.get("parts") or o.get("boxes"))), None):
            d.update(parts=list(other["parts"]), boxes=list(other["boxes"]), keys=list(other.get("keys", [])))
        else:
            d.update(parts=[], boxes=[], keys=[])
    for n, all_of_it in told.items():  # what the list of sources shows under each one, taken from the page and not from the model
        parts = list(dict.fromkeys(p for _, m in all_of_it for p in m["parts"]))
        pictures = [b for _, m in all_of_it for b in m["boxes"]][:1]
        if pictures:  # the drawing itself is shown, not the words that stand in it
            parts = [p for p in parts if p.startswith("|") or re.search(r"[.;:!?](?:\s|$)", p)]
        if not parts and not pictures and all(m in denials for _, m in all_of_it):
            links[n] |= {"quotes": [], "pictures": []}
            continue
        quotes = places.quoted("\n".join(c for c, _ in all_of_it), parts, page[n][0], 1 if len(told) > 4 else 2, 330, links[n].get("title", ""))
        for c, m in all_of_it[1:]:  # each sentence that cites this page gets its own line (ux-4 game master: the DC 16 sentence had none under [1])
            own = places.quoted(c, [p for p in m["parts"] if p in parts], page[n][0], 1)
            if own and own[0] not in quotes and len(quotes) < 4 and places.quote_worth(c, own[0]) >= 3:
                quotes.append(own[0])
        at = [page[n][0].find(q.strip("… ")[:40]) for q in quotes if q.strip("… ")]
        if at := [x for x in at if x >= 0]:  # ux-5 historian: one quote of two was not found, and the page printing 5 Oct 1923 was dated with the paper's first issue
            links[n] = sources.link(n, min(at))
        elif len(own := sources.parts.get(sources.pages[n - 1], [])) == 1:
            links[n]["dated"] = own[0]
        links[n] |= {"quotes": quotes, "pictures": pictures}
    return {"text": text, "unknown": [n for n in cited if n not in good], "citations": links, "marks": marks, "seen": sources.pages}


SHORT = re.compile(r"(?:\b(?i:Dr|Mr|Mrs|Ms|St|approx|vs|cf|ca|e\.g|i\.e|a\.m|p\.m|U\.S)|\((?i:incl?|excl?|ex)|(?<![\d\u00b0\w])(?<!\d\s)[A-Z]|^\s*(?:[-*\u2022]\s*)?\d{1,2})\.$")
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
COUNTED = {w: k for k, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split())}
COUNTED |= {w: 10 * k for k, w in enumerate("thirty forty fifty sixty seventy eighty ninety".split(), 3)}
IN_WORDS = re.compile(r"\b(?:{0}|hundred|thousand)(?:(?:[ -]|(?<=hundred) and |(?<=thousand) and )(?:{0}|hundred|thousand))*\b".format("|".join(sorted(COUNTED, key=len, reverse=True))), re.I)
SPACED = re.compile(r"(?<=\d)[ \u00a0\u2009\u202f](?=\d{3}\b)")
GROUPS = re.compile(r"\d+(?:[ \u00a0\u2009\u202f]\d{3})+\b")
SHORT_DATE = re.compile(r"(?<![\d/-])(\d{1,2})([/-])(\d{1,2})\2(\d\d|\d{4})(?![\d/-])")


def figure(n):
    """A number as it is compared: 1,250.00 is 1250."""
    return n.replace(",", "").rstrip("0").rstrip(".") if "." in n else n.replace(",", "").lstrip("0") or "0"


def spelled(text):
    """The numbers that a text spells out: "one hundred and eighty" is 180, and each word of it counts as well."""
    out = set()
    for m in IN_WORDS.finditer(text):
        whole = part = 0
        for w in re.findall(r"[a-z]+", m[0].casefold()):
            if w == "thousand":
                whole, part = whole + 1000 * (part or 1), 0
            elif w == "hundred":
                part = 100 * (part or 1)
            elif w in COUNTED:
                part += COUNTED[w]
                out.add(str(COUNTED[w]))
        out.add(str(whole + part))
    return out


def figures(known):
    """Every number that a text gives, however it writes it: in digits, in words, grouped with spaces (120 000)."""
    return {figure(n) for t in (known, SPACED.sub("", known)) for n in NUMBER.findall(t)} | spelled(known)


def unread(text, have):
    """The numbers of a text that figures() of its sources doesn't hold. 17/10/23 counts as the day 17 and the year 2023: its month may be written out there."""
    def date(m):
        year = m[4] if len(m[4]) == 4 else f"{'19' if int(m[4]) > 50 else '20'}{m[4]}"
        return m[0] if {figure(x) for x in (m[1], m[3], m[4])} <= have else " ".join([*(x for x in (m[1], m[3]) if int(x) > 12), year])
    text = GROUPS.sub(lambda m: m[0] if {figure(n) for n in NUMBER.findall(m[0])} <= have else SPACED.sub("", m[0]), SHORT_DATE.sub(date, text))
    return [n for n in dict.fromkeys(NUMBER.findall(text)) if figure(n) not in have]


def grounded(text, known):
    """Leave out a sentence with a number that stands nowhere in what the model was given. The first sentence stays, and so do sums and differences."""
    have = figures(known)
    kept = []
    for k, (s, gap) in enumerate(sentences(text)):
        claim = re.sub(r"\[\d+\]|^\s*\d{1,2}[.)]\s", " ", s)
        if k and any(len(figure(n)) > 1 for n in unread(claim, have)) and not re.search(r"\b(?:total|sum|togeth|difference|combined|altogether|more than|less than|minus|plus|adds? up|about|per)", claim, re.I):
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


