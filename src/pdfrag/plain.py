"""How a question is answered: one search, the best passages with their headings, one call of the chat model. Questions about whole documents: whole.py."""
import base64
import contextlib
import datetime
import json
import os
import re

from . import cites, editions, evidence, whole
from .answer import OTHERS, SYSTEM, Sources, TooLong, day, done, former, grounded, library_list, merged, sentences, with_legend
from .packs import Pack
from .reader import ReaderError
from .search import search, terms

PASSAGES = 40      # best passages that the answer is written from
ROOM = 30000       # characters of evidence, about 8,000 tokens
WIDE = 300         # characters to add round each passage, from under the same heading
KEEP = 0           # per cent: only documents whose passages among the found add up to at least that share of the strongest document's (0: all)
PER_DOC = 0        # at most that many passages from one document (0: no limit)
OTHER = 4          # passages from documents other than the one that leads, so that a second source on the subject and where it differs come into view
SCOPE = 0          # 1: the writer is told that a document counts only when it is about the same thing as the question (off until measured)
YEARS = 1          # 1: of documents for different years only the latest one's passages stand in front when the question names no year
NOTES = """

First write short notes: one line for each document that says something on exactly this question, with its name and date and everything it says on it, with all values, conditions and exceptions, and the [n]. Look through all passages for them, also tables and pictures. An amendment, another edition or a second document with another value gets a line of its own. At most eight lines. Then write "Answer:" on a new line and the answer for the person in its two parts: the direct answer from the note that answers best, then "Also in your documents:" with the other notes, one line each."""
AGAIN = 0.2  # the temperature of an answer that is asked for again, so that it can come out differently; every other answer is written at 0
#  (2026-12-18, 352 questions, 0 against 0.2: Neon +0.02 +- 0.11, Opus +0.03 +- 0.11, and no endless repetition against one)
DIFFER = 1  # 1: where notes on exactly the question give different values, the first part gives each with its document and date, the replacing one first
#  (replay notes3b, 2026-12-17: on 80 g14 answers at 5 or less +0.33 +- 0.34, on 60 at 8 or more +0.18 +- 0.27; measured as g18:
#  +0.07 +- 0.12 against g17, common +0.12 +- 0.16; the default since 2026-12-17; watch comparison questions)
WHO = 1  # 1: the notes keep who does what as the document says it, say when a value is the app's reading of a picture, and give no value for a time or case
#  the document doesn't cover (ux-2: the tenant answer reversed who gives notice; a fee "for the rest of the term" was stated for 2027; a clock time read
#  from a picture was stated as fact). Not yet measured on a full run: g20 measures it against g19.
WHO_TEXT = (" Keep who must do what, and to whom, exactly as the document says it. A value that only a picture shows gets \"(read from the picture)\"."
            " Where the documents give no value for the time or case asked about, say so, and don't take one from another time or case.")
NOTES_DIFFER = NOTES.replace(
    "the direct answer from the note that answers best, then",
    "the direct answer from the note that answers best (where notes on exactly this question give different values, the first part gives each"
    " with its document and date in a few words; where one says that it replaces or changes another, that one first), then")


SAME_THING = """A document counts for this question only when it is about the same thing: the same item, product, model, recipe, pattern, person, place, case or set of rules as the question, in the same country or programme. A passage that only shares words with the question is not about it: another machine's bolts, another country's tax rule, a public housing rule for a private lease, another recipe with the same ingredient. Leave such documents out of the notes, the answer and the list."""


def after_notes(pieces):
    """The answer without the notes before it; None for each hidden piece, so that the window can show that something is happening.

    The notes keep the model from saying that something isn't there before it has looked, and from forgetting the second document."""
    text, shown = "", False
    for piece in pieces:
        if piece is None or shown:
            yield piece
            continue
        text += piece
        start = re.search(r"(?:^|\n)\W*(?:The |Final )?Answer\**:\**\s*(?=\*+\s+\S|\*\*?[^\s*]|[^\s*])", text, re.I)
        if start:
            shown = True
            yield text[start.end():]
        else:
            yield None
    if not shown and text.strip():  # it has left the notes or the word out
        yield re.sub(r"^\W*Notes?\W*:\s*", "", text.strip(), flags=re.I)


PAST = re.compile(r"\b(former|old|older|previous\w*|original\w*|first edition|earlier|used to|before|chang\w+|differ\w*|updat\w+|replac\w+|supersed\w+|no longer|still)\b", re.I)
YEAR = re.compile(r"\b(?:19|20)\d\d\b")


def past(question):
    """Asks about the past: by its words, or by a year before this one (ux-3 tenant: a question about 2027 was taken for one about the past)."""
    return bool(PAST.search(question)) or any(int(y) < datetime.date.today().year for y in YEAR.findall(question))
FORMER = 6  # passages from replaced editions that are given when the question doesn't ask about the past


def apart(quotes, sources, question):
    """(passages that hold now, passages from replaced editions). Asked about the past, both are evidence of the same kind."""
    if past(question):
        return quotes, []
    old = [q for q in quotes if sources.old.get(sources.pages[q[0] - 1][0], (0, False))[1]]
    return ([q for q in quotes if q not in old], old[:FORMER]) if len(old) < len(quotes) else (quotes, [])


def by_year(quotes, sources, question):
    """The passages from documents that have a later one about the same thing for another year, such as the instructions for two tax years. Neither replaces the other, and both look right."""
    if PAST.search(question) or YEAR.search(question) or re.search(r"\b(?:years?|yrs?|compar\w+|vs|versus|all|every|each|ever)\b", question, re.I):
        return []
    found = {}
    for n, _, _ in quotes:
        title = sources.store.db.execute("SELECT title FROM docs WHERE id = ?", (sources.pages[n - 1][0],)).fetchone()[0]
        years = set(re.findall(r"(?<!\d)(?:19|20)\d\d(?!\d)", title))
        if len(years) == 1:  # "Papers 2025-2026" belong to both
            found[n] = years.pop(), editions.split(title)[0]
    # about the same thing: another firm's report has nothing to do with it
    earlier = {n for n, (year, words) in found.items() if any(year < y and len(words & w) > 2 for y, w in found.values())}
    return [q for q in quotes if q[0] in earlier]


VERDICT = re.compile(r"\b(?:not enough|is enough|insufficient|sufficient|faster|slower|better|worse|safer|cheaper|stricter|takes? precedence|prevails?|therefore|thus|consequently"
                     r"|(?:does not|doesn't|do not|don't) (?:meet|comply)|in breach|you(?: are|'re| aren't)(?: not)? (?:covered|entitled|eligible|allowed|compliant))\b", re.I)
UNDECIDED = re.compile(r"\b(?:documents?|sources?|passages?) (?:do|does|did)(?: not|n't)\b", re.I)
SIDE_BY_SIDE = """An answer about the user's own documents has to say what they say, and leave every conclusion to the user.

The question: {question}
The answer:
{text}

These words draw a conclusion that no document draws: {words}

Write the answer again without that conclusion: for each document what it says, with its value, its condition and its source number, side by side. Change nothing else, add nothing, and keep each number in square brackets with its statement. End with one short sentence that the documents don't decide this. Reply with the answer only."""


def verdicts(text, sources):
    """The words with which an answer decides something that none of its sources decides."""
    pages, out = sources.texts(), []
    for s, _ in sentences(text):
        if UNDECIDED.search(s):
            continue
        cited = " ".join(pages.get(int(n), "") for n in re.findall(r"\[(\d+)\]", s)).casefold()
        out += [m[0] for m in VERDICT.finditer(s) if m[0].casefold() not in cited]
    return list(dict.fromkeys(out))


def side_by_side(chat, question, text, sources):
    """The answer without a verdict of the model's own. It is sent back once; if that doesn't help, it stays as it was."""
    words = verdicts(text, sources)
    if not words:
        return text
    new = (chat.ask([{"role": "user", "content": SIDE_BY_SIDE.format(question=question, text=text, words=", ".join(f'"{w}"' for w in words))}], max_tokens=900) or "").strip()
    cited = lambda t: set(re.findall(r"\[\d+\]", t))
    return new if cited(new) and cited(new) <= cited(text) and len(verdicts(new, sources)) < len(words) else text


ALSO = re.compile(r"\n+\W*also in (?:your|the) documents\W*\n", re.I)
DENIAL = re.compile(r"^\W*(?:(?:your |the |these )?(?:documents?|library|passages?|sources?) (?:do|does|did)(?: not|n't) (?:say|mention|state|give|hold|contain|"
                    r"include|show|name|list|describe|cover|specify|have|provide|tell)|none of (?:your|the) (?:documents|passages)|there (?:is|are) no\b|"
                    r"i (?:can't|cannot|could not|couldn't) find|no (?:document|passage)s? )", re.I)
BUT = re.compile(r"[,;]?\s+(?:but|however|although|though|yet)\b", re.I)  # "documents don't give X, but Y was paid on Z [1]": a finding, not a denial
CLOSEST = 8  # passages that a denied answer is tried again with
LOOK = 0     # pictures among them that are shown themselves as well (g12: 10 of 17 wrong denials asked a detail that the description of a picture lacked)
FINE = 1800  # pixels of such a picture: with 1,000 the model took a brown ladle with an orange handle for an orange one
LOOKED = " The pictures above are those of the passages: look at them yourself. Where a description says something else than the picture shows, the picture is right."
RESTATE = """The question: {question}

These are the passages of the user's documents that come closest to it. Pictures are described in words.

{text}

Does one of them answer the question? The same thing in other words counts (a ship for a ferry), and so does a picture that shows what is asked about. A similar name,
another product, person, place, year or edition does not. If one does, set "answered" and write the direct answer in one or two sentences from them, with the [n] of
each passage that you use, as plainly as they say it. If none does, set "answered" to false and leave "answer" empty."""
RESTATED = {"type": "object", "properties": {"answered": {"type": "boolean"}, "answer": {"type": "string"}}, "required": ["answered", "answer"], "additionalProperties": False}


def parts(text):
    """(the direct answer, the rest: the list of the other documents with its heading, or "")."""
    m = ALSO.search(text)
    return (text[:m.start()], text[m.start():]) if m else (text, "")


SAME = 2     # each also-line from a document the first part doesn't cite is checked on its own: about the same thing, or only similar. 2, the milder question, is the
             # default since g17 (own libraries +0.02 +- 0.12 against g14, correct second sources 13 % to 13 %) and g17full (+0.08 +- 0.13 against g14full,
             # foreign also-lines 124 to 50); 1 dropped correct second sources (13 % to 3 %); 0 turns it off
SAME_MOST = 4  # lines checked at most; one short call each
SAME_ASK = """The question: {question}

The answer from the user's documents:
{first}

Another passage, from {name}:
{passage}

Is this passage about the same thing that the question asks about: the same product, machine, person, place, recipe, work, contract or rule, and the
same country or body that makes the rule, so that someone asking the question would want to see it beside the answer? A passage that only shares words
with the question, or is about another product, another person or place, another kind of thing, or another country's or body's rule, is not."""
SAME_ASK2 = """The question: {question}

The answer from the user's documents:
{first}

Another of the user's documents, {name}, says:
{passage}

Is this other document on the same subject as the question, so that the user would want it listed as another source? Yes when it is about the same item,
machine, recipe, person, place, task or rule, even when it gives other details or another value, is another edition, or disagrees. No only when it is
about something else that merely shares words with the question (another product or person, another kind of thing), or when it is the rule of another
country or body than the one the question or the answer is about."""
SAME_SCHEMA = {"type": "object", "properties": {"same": {"type": "boolean"}}, "required": ["same"], "additionalProperties": False}


def same_thing(chat, question, text, sources, quotes):
    """The list of other documents without those that are only similar. (g16full: the 58 answers that cite a public book beside the user's own lost 2.47
    each against the small libraries, the other 294 0.11; a rule in the writer's prompt trimmed them only from 66 to 58.) A line that cites only documents
    the first part cites stays; a line from another document is put to the model by itself, with the question, the first part and its own passages."""
    first, rest = parts(text)
    if not rest:
        return text
    doc = lambda n: sources.pages[n - 1][0] if 0 < n <= len(sources.pages) else None
    marks = lambda s: [int(n) for n in re.findall(r"\[(\d+)\]", s)]
    known = {doc(n) for n in marks(first)}
    head, *lines = rest.split("\n- ")
    kept, asked = [], 0
    for line in lines:
        ns = [n for n in marks(line) if doc(n) is not None]
        if not ns or {doc(n) for n in ns} <= known or asked >= SAME_MOST:
            kept.append(line)
            continue
        asked += 1
        given = [q for q in quotes if q[0] in ns]
        passage = evidence.pack(sources, given, question, 3000, WIDE) if given else line
        try:
            out = chat.ask([{"role": "user", "content": (SAME_ASK2 if SAME == 2 else SAME_ASK).format(question=question, first=re.sub(r"\s*\[\d+\]", "", first).strip(),
                                                                         name=sources.name(ns[0]), passage=passage)}], schema=SAME_SCHEMA, max_tokens=20)
        except (ValueError, KeyError, OSError):
            kept.append(line)
            continue
        if not isinstance(out, dict) or out.get("same", True):  # no verdict: the line stays
            kept.append(line)
    return first + ("\n- ".join([head, *kept]) if kept else "")


def restated(chat, question, text, sources, quotes, look=None, shown=None):
    """An answer whose first part says that the documents don't hold it, while passages close to the question were given: those passages alone are put to the model
    once more, with only the question whether one of them answers it. A denial that it keeps, or an answer that cites none of them, leaves the text as it was.
    (g12: 17 of the 78 answers at 5 or less denied what their own passages held.) look(close): [(source number, PNG)] of the pictures among them, shown as
    well when LOOK; the numbers of those shown are added to shown, since what the model reads in a picture stands in no text."""
    first, rest = parts(text)
    if not DENIAL.search(first) or not quotes:
        return text
    close = [q for q in quotes if not sources.old.get(sources.pages[q[0] - 1][0], (0, False))[1]][:CLOSEST]
    given = evidence.pack(sources, close, question, 12000, WIDE)
    pictures = look(close) if look and LOOK and getattr(chat, "sees", False) else []
    ask = RESTATE.format(question=question, text=given) + (LOOKED if pictures else "")
    content = [x for n, png in pictures for x in ({"type": "text", "text": f"The picture on page [{n}], {sources.name(n)}:"},
                                                     {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}})]
    try:
        out = chat.ask([{"role": "user", "content": content + [{"type": "text", "text": ask}] if content else ask}], schema=RESTATED, max_tokens=300)
    except (ValueError, KeyError, OSError):
        return text
    new = (out.get("answer") or "").strip()
    if not out.get("answered") or DENIAL.search(new) or not {int(n) for n in re.findall(r"\[(\d+)\]", new)} & {n for n, _, _ in close}:
        return text
    if shown is not None:
        shown.extend(n for n, _ in pictures)
    return new + rest


def repeated(text):
    """Also-lines that cite only pages the direct answer cites already say nothing new: they go (ux-2: tenant's list repeated its [1])."""
    first, rest = parts(text)
    have = set(re.findall(r"\[(\d+)\]", first))
    if not rest or not have:
        return text
    head, *lines = rest.split("\n")
    kept = [l for l in lines if not (set(re.findall(r"\[(\d+)\]", l)) and set(re.findall(r"\[(\d+)\]", l)) <= have)]
    return first + "\n".join([head, *kept]) if len(kept) != len(lines) else text


def unmarked(text):
    """A direct answer that only says the documents don't hold it carries no marker: on "Your documents do not say what X is. [1]" the
    student took [1], an unrelated page, for evidence, and the saved conversation listed it as a source (ux-3, two blockers). Without it the
    window offers the closest pages beside the denial. "There is no ..." is left alone: with a marker it is a finding (no pets allowed [1])."""
    first, rest = parts(text)
    said = [s for s in re.split(r"(?<=[.!?])\s+", re.sub(r"\s*\[\d+\]", "", first).strip()) if s]
    if not said or not all(DENIAL.search(s) and not BUT.search(s) and not re.match(r"\W*there (?:is|are) no\b", s, re.I) for s in said):
        return text
    return re.sub(r"\s*\[\d+\]", "", first) + rest


def told_apart(text, sources):
    """When the direct answer draws on two documents of the same kind, each sentence names its document (ux-4 tenant: the residential and the
    commercial lease were joined in one paragraph as "the Landlord" and "the Tenant"; the writer did not follow a rule asking for it)."""
    first, rest = parts(text)
    said = re.split(r"(?<=[.!?\]])\s+(?=[A-Z])", first.strip())
    title = lambda n: sources.store.db.execute("SELECT title FROM docs WHERE id = ?", (sources.pages[n - 1][0],)).fetchone()[0]
    docs = [{sources.pages[int(n) - 1][0] for n in re.findall(r"\[(\d+)\]", s) if 1 <= int(n) <= len(sources.pages)} for s in said]
    if len(set().union(*docs) if docs else ()) < 2:
        return text
    titles = {d: t for s, ds in zip(said, docs) for d in ds for t in [title(next(int(n) for n in re.findall(r"\[(\d+)\]", s) if sources.pages[int(n) - 1][0] == d))]}
    kind = lambda t: {w.casefold() for w in re.findall(r"[A-Za-z]{4,}", t)}
    if not set.intersection(*(kind(t) for t in titles.values())):  # different kinds of document: the sentences tell them apart already
        return text
    out = []
    for s, ds in zip(said, docs):
        if len(ds) == 1:
            t = titles[next(iter(ds))]
            own = kind(t) - set.intersection(*(kind(x) for x in titles.values()))
            if own and not own & kind(s):  # the sentence doesn't name it yet
                short = re.split(r"\s+[—–:(]\s*", t)[0] if len(t) > 60 else t
                s = re.sub(r"(\s*(?:\[\d+\])+)([.!?]?)$", lambda m: f" (\"{short}\"){m[1]}{m[2]}", s, count=1) if re.search(r"\[\d+\][.!?]?$", s) else s
        out.append(s)
    return " ".join(out) + ("\n\n" + rest.lstrip() if rest else "")


CHECK = 0  # 1: a short direct answer is checked once against the passage it cites for a condition, limit, exception or second value that it
#  leaves out; only words copied from that passage are added. Measured 2026-12-18 at temperature 0 on the same model output (Astra): on the 71 of 352
#  answers it changes -0.28 +- 0.28 (29 worse, 8 better; lookup -0.48 +- 0.26): the added words are mostly beside the question. Stays off.
CHECK_ASK = """The question: {question}

The answer given: {answer}

The passage it cites, [{n}]:
{passage}

Does this passage state a condition, limit, exception, date or second value that belongs to exactly what the question asks and that the answer
leaves out? If so, copy those words from the passage exactly, at most 30 words, into "missing". If the answer already has it, or nothing is left out,
or it would need a calculation or a judgement, leave "missing" empty."""
CHECK_SCHEMA = {"type": "object", "properties": {"missing": {"type": "string"}}, "required": ["missing"], "additionalProperties": False}


def checked(chat, question, text, shown):
    """The direct answer with what its cited passage adds to it, copied word for word; unchanged when the model offers nothing or anything not
    standing in the passage."""
    first, rest = parts(text)
    said = [x for x in re.split(r"(?<=[.!?])\s+", first.strip()) if x]
    marks = [int(n) for n in re.findall(r"\[(\d+)\]", first)]
    if not marks or len(said) > 2 or DENIAL.search(first) or marks[0] not in shown:
        return text
    n = marks[0]
    passage = re.sub(r"^\s*\"[^\n]*\n", "", shown[n]).strip()
    try:
        out = chat.ask([{"role": "user", "content": CHECK_ASK.format(question=question, answer=re.sub(r"\s*\[\d+\]", "", first).strip(), n=n,
                                                                       passage=passage[:3000])}], schema=CHECK_SCHEMA, max_tokens=120)
    except (ValueError, KeyError, OSError, AttributeError, TypeError):  # a chat without short calls (some test doubles) leaves it as it is
        return text
    add = " ".join(((out if isinstance(out, dict) else {}).get("missing") or "").split()).strip(" .;,")
    flat = lambda t: " ".join(re.sub(r"[^\w%.,/-]+", " ", t.casefold()).split())
    if len(add) < 8 or flat(add) not in flat(passage):
        return text
    have = set(flat(first).split())
    if sum(w in have for w in flat(add).split()) >= 0.8 * len(flat(add).split()):
        return text
    add = add[0].upper() + add[1:]
    return first.rstrip() + f" {add} [{n}]." + ("\n\n" + rest.lstrip() if rest.strip() else "")


LOCATE = 1  # 1: a where or which-document question whose direct answer names no page gets the document, date and page of its first marker
#  in front (g23 and g24: find-source answers naming the page 8.40, n=15; the rest 7.32, n=75; the prompt asks for it and the writer mostly doesn't)
WHERE = re.compile(r"\bwhere(?:'s|\s+(?:is|was|are|were|did i|do i|can i|does it (?:say|mention|talk|give)))\b(?![^?.]{0,40}\b(?:go|goes|live|lives|put|send|sent|kept)\b)"
                   r"|\b(?:which|what) (?:doc|document|file|book|pdf|report|manual|guide|guideline|leaflet|paper|study|source|issue|letter|page|section)s?\b"
                   r"|\bwhich (?:\w+ )?(?:says?|mentions?|lists?|has|reported|spells?)\b|\bin which\b", re.I)
PAGED = re.compile(r"\b(?:pages?|pp?\.)\s*\d", re.I)


KINDS = (r"\d[\d.,]*\s?%", r"[£$€]\s?\d[\d.,]*\d|[£$€]\s?\d", r"\b{0}-?\d+\b")  # a share, an amount, a code ({0}: its letters, "P-")


def corrected(text):
    """"Your documents do not say that P-7 is yours", with "the assigned space is P-17 [1]" in the list under it: the listed line leads, as "Your documents
    give P-17, not P-7: ...". Only where the denied statement holds one value, and a cited line of the list holds one other value of the same kind and
    not the denied one, and for a share or an amount at least two of the statement's words (g24 to g26: two questions in each run, at 5 and 6; "anyone used a 15N tracer" and other plain denials stay as they are)."""
    first, rest = parts(text)
    m = re.match(r"\W*(?:your |the )?documents (?:do not|don't) (?:say|state|mention|show) (?:that|whether|if)\b(.*)", first.strip(), re.I | re.S)
    if not m or not rest:
        return text
    said = re.sub(r"\[\d+\]", "", m[1])
    code = re.search(r"\b([A-Z]{1,4}-)\d+\b", said)
    for kind in (KINDS[0], KINDS[1], *([KINDS[2].format(re.escape(code[1]).replace("\\-", "-"))] if code else [])):
        denied = {v.strip(" .,") for v in re.findall(kind, said)}
        if len(denied) != 1:
            continue
        old = denied.pop()
        for line in rest.splitlines():
            says = re.match(r"\s*[-*•]\s+.{3,250}?\)(?:, page \d+)?: (.*\[\d+\].*)", line)
            new = {v.strip(" .,") for v in re.findall(kind, says[1])} if says else set()
            about = lambda x: set(re.findall(r"[a-z]{5,}|\b\d{4}\b", x.lower()))  # noqa: E731
            if len(new) == 1 and old not in says[1] and (kind not in KINDS or len(about(said) & about(says[1])) >= 2):
                left = rest.replace(line, "", 1)
                left = re.sub(r"\n\s*\n(?=\s*[-*•])", "\n", left) if re.search(r"^\s*[-*•]", left, re.M) else ""
                return f"Your documents give {new.pop()}, not {old}: {says[1].strip()}" + ("\n\n" + left.strip() if left else "")
    return text


def stand_in(text, question, left, sources):
    """The question names a document by a word of its title ("did the replication find priming"), and the user left that document out of answers: the first
    part says so, and no sentence calls another document by that word (ux-3 and ux-5 researcher, a blocker for all three panelists: "The replication found
    a significant effect", from the field study, the opposite of what the replication found; the prompt's rule against it was not followed)."""
    first, rest = parts(text)
    words = lambda s: {w.rstrip("s") for w in re.findall(r"[a-z]{5,}", s.lower())}  # noqa: E731
    title = lambda n: sources.store.db.execute("SELECT title FROM docs WHERE id = ?", (sources.pages[n - 1][0],)).fetchone()[0]  # noqa: E731
    cited = [int(n) for n in re.findall(r"\[(\d+)\]", text) if 1 <= int(n) <= len(sources.pages)]
    for t in left:
        named = (words(question) & words(t)) - set().union(*(words(title(n)) for n in cited))
        if not named or re.search(r"left out", first):
            continue
        role = re.compile(r"\b(?:the|this|that)\s+(?:\d{4}\s+)?(?:" + "|".join(map(re.escape, sorted(named))) + r")s?(?:\s+(?:study|paper|report|trial|article))?\b", re.I)
        said = []
        for s in re.split(r"(?<=[.!?\]])\s+(?=[A-Z\"“])", first.strip()):
            m = re.search(r"\[(\d+)\]", s)
            said.append(role.sub(lambda _, m=m: f'"{title(int(m[1]))}"', s) if m and 1 <= int(m[1]) <= len(sources.pages) else s)
        lead = f'You left "{t}" out of answers, and the question seems to be about it: none of the documents in use is it.'
        return f"{lead}" + (f" They say: {' '.join(said)}" if cited and not DENIAL.search(first) else "") + ("\n\n" + rest.lstrip() if rest else "")
    return text


def matched(text, sources, pages, question):
    """A payment found by the invoice's firm and amount, on a bank line that doesn't name the invoice, is the probable one, and the answer says so (ux-5
    bookkeeper: "F-2291 was paid on 14 March" stood as a fact; the prompt asks for it and the writer left it out)."""
    first, rest = parts(text)
    code = re.search(r"\b[A-Z]{1,4}-?\d{2,}\b", question, re.I)
    cited = {sources.pages[int(n) - 1] for n in re.findall(r"\[(\d+)\]", first) if 1 <= int(n) <= len(sources.pages)} & pages
    if not cited or not code or DENIAL.search(first) or re.search(r"probabl|likely|(?:n't|not) (?:name|mention|give|show|state)", first, re.I):
        return text
    flat = lambda s: re.sub(r"[^0-9a-z]", "", s.casefold())  # noqa: E731
    if any(flat(code[0]) in flat(sources.store.db.execute("SELECT text FROM pages WHERE doc = ? AND page = ?", p).fetchone()[0]) for p in cited):
        return text
    return f"{first.rstrip()} This is the probable payment: the bank line has the same firm and amount but doesn't name {code[0].upper()}." + ("\n\n" + rest.lstrip() if rest else "")


def paged(text, sources):
    """A line that opens with a document and its page ("Commercial Lease" (15 Feb 2024), page 10: ... [2]) gives the page that it cites: the writer's own
    page number was another one in 4 of 68 such lines of g26 to g28 (the citation had been moved to the page that holds the words)."""
    titles = dict(sources.store.db.execute("SELECT id, title FROM docs").fetchall())

    def name(line):  # "- Commercial Lease: ... [2]" where [2] is its amendment (ux-5 tenant): the line gets the name of the document it cites
        m = re.match(r"(\W*)(.{8,200}?)\"?(?: \([^)]*\d{4}\))?(?:, page \d+)?:\s", line)
        cited = list(dict.fromkeys(int(n) for n in re.findall(r"\[(\d+)\]", line) if 1 <= int(n) <= len(sources.pages))) if m and line.lstrip()[:1] in "-*•" else []
        of = {d for d, t in titles.items() if cited and t.casefold() == m[2].strip(" \"“”").casefold()}
        if not of or {sources.pages[n - 1][0] for n in cited} & of:
            return line
        return f"- {re.sub(r', page \d+.*$', '', sources.name(cited[0]))}: {line[m.end():]}"

    def put(line):
        line = name(line)
        m = re.match(r"(\W*(?:In )?\"?)(.{3,200}?)(\"?(?: \([^)]*\))?, page )(\d+)(?=(?: \(parts dated[^)]*\))?:)", line)
        cited = [sources.pages[int(n) - 1] for n in re.findall(r"\[(\d+)\]", line) if 1 <= int(n) <= len(sources.pages)] if m else []
        own = [p for d, p in cited if titles.get(d, "").casefold().startswith(m[2].casefold()[:60])]
        return line if not own or int(m[4]) in own else f"{m[1]}{m[2]}{m[3]}{own[0]}{line[m.end():]}"
    return "\n".join(map(put, text.split("\n")))


def located(text, sources, question):
    first, rest = parts(text)
    if not WHERE.search(question) or PAGED.search(first) or DENIAL.search(first) or not (m := re.search(r"\[(\d+)\]", first)):
        return text
    n = int(m[1])
    if not 1 <= n <= len(sources.pages):
        return text
    where = re.sub(r"(?: \(parts dated [^)]*\))?(?: - (?:OLD EDITION|still in force).*)?$", "", sources.name(n))
    cited = dict.fromkeys(int(x) for x in re.findall(r"\[(\d+)\]", first))
    also = sorted({sources.pages[x - 1][1] for x in cited if 1 <= x <= len(sources.pages) and sources.pages[x - 1][0] == sources.pages[n - 1][0]})
    if len(also) > 1:  # four statements' account numbers stood under "page 6" (g26 finance-14)
        where = re.sub(r", page \d+$", f", pages {', '.join(map(str, also[:-1]))} and {also[-1]}" if len(also) <= 5 else "", where)
    title = re.match(r'"(.*?)"', where)
    own = {w.casefold() for w in re.findall(r"[^\W\d_]{4,}", title[1])} if title else set()
    named = own and len(own & {w.casefold() for w in re.findall(r"[^\W\d_]{4,}", first)}) >= 0.6 * len(own)
    if named:  # the answer names the document already (g24 offline: the title twice cost a point in 7 of 34, "On page N:" alone -0.18 +- 0.35)
        return text
    return f"In {where}: {first.lstrip()}" + rest


def closest(text, sources, quotes, most=3, question=""):
    """For a denial: the source numbers of the pages that came closest, and how pictures were searched, for the window to offer beside the answer
    (ux-1: collector and bookkeeper were left with a dead end). Not in the answer's text: g19 put them there, and graders took them for evidence,
    unanswerable questions -1.52 against g18 ("lists unrelated pages", "an unnecessary picture-search disclaimer")."""
    first, rest = parts(text)
    if not DENIAL.search(first) or re.search(r"\[\d+\]", first) or not quotes:
        return [], ""
    # each thing the question names gets a page first, in the order found (ux-3 collector: the two lighthouse pages came first and the clock page,
    # whose description says clock but not lighthouse, was not offered); then the rest in that order
    words = {t.casefold() for t in terms(question) if len(t) >= 4 and not YEAR.fullmatch(t)} if question else set()
    named = lambda text: {w for w in words if re.search(rf"\b{re.escape(w)}(?:e?s)?\b", text or "", re.I)}
    order, seen = [], {}
    for n, text, kind in quotes:
        doc, page = sources.pages[n - 1]
        if sources.old.get(doc, (0, False))[1]:
            continue
        if (doc, page) in seen:  # a page quoted twice names what either quote names
            seen[doc, page][2].update(named(text))
            continue
        seen[doc, page] = (n, doc, named(text))
        order.append(seen[doc, page])
    # ux-4 collector: after the first page (the setting the search matched: lighthouse) the rest go to the details the question asks about
    # (clock, time), pages in the first pages' documents first (only for those details: the bookkeeper's bank page must stay beside the invoices): a lecture page that says clock and time came before the lamp room and the clock
    # page of the lighthouse story, and the clock page was left out for a second lighthouse page
    picks, got, docs, first = [], set(), set(), None
    while words and len(picks) < most and len(picks) < len(order):
        rest = [(i, o) for i, o in enumerate(order) if o[0] not in picks]
        if first is None:
            i, (n, doc, has) = next(((i, o) for i, o in rest if o[2]), rest[0])
            first = has
        else:
            i, (n, doc, has) = max(rest, key=lambda r: (bool(r[1][2] - got), bool(r[1][2] - first), bool(r[1][2] - first) and r[1][1] in docs, -r[0]))
        picks.append(n)
        got |= has
        docs.add(doc)
    picks += [n for n, _, _ in order if n not in picks][:most - len(picks)]
    picks.sort(key=[n for n, _, _ in order].index)
    pictures = any(kind in ("picture", "figure") for _, _, kind in quotes[:CLOSEST])
    how = ("Pictures were searched by their descriptions, which can miss fine details such as small writing, counts or the hands of a clock."
           if pictures and not LOOK else "The closest pictures were looked at as well." if pictures else "")
    return picks, how


SIDES = """The question: {question}

An answer from the user's documents:
{text}

Do two different documents give a different value, limit, date, name or rule for exactly what was asked? Not when one only adds detail, or answers something else.
If they do, set "differ" and give each side: the number in square brackets of its source, and what that source says on the question, in a few words with its value."""
SIDES_SCHEMA = {"type": "object", "properties": {"differ": {"type": "boolean"}, "sides": {"type": "array", "maxItems": 3, "items": {
    "type": "object", "properties": {"source": {"type": "integer"}, "says": {"type": "string"}}, "required": ["source", "says"], "additionalProperties": False}}},
    "required": ["differ", "sides"], "additionalProperties": False}


TWO_WAYS = re.compile(r"\?\?|\b(?:conflict\w*|differ\w*|disagree\w*|contradict\w*|which (?:one )?is (?:right|correct)|right\?|correct\?)|\S\s+or\s+\S[^?]*\?", re.I)


def both_sides(chat, question, text, sources):
    """When the documents disagree on what was asked, the answer begins with both sides: a sentence made from a template that names each document with its date, and
    the model gives only what each one says. A replaced edition is called that. A first part that already cites every side stays as it is.
    (g12: 14 of the 78 answers at 5 or less gave one side as the answer and left the other to the list.)"""
    cited = [int(n) for n in re.findall(r"\[(\d+)\]", text) if 0 < int(n) <= len(sources.pages)]
    # Only for a question that asks which of two holds: asked of every answer with two documents, Gemma found a disagreement in 13 of 64 (g13,
    # visual and historical), mostly between two different things (two posters, a lease and a cottage advert), and those answers lost 1.6 on average.
    if not TWO_WAYS.search(question) or len({sources.pages[n - 1][0] for n in cited}) < 2:
        return text
    try:
        out = chat.ask([{"role": "user", "content": SIDES.format(question=question, text=text)}], schema=SIDES_SCHEMA, max_tokens=300)
    except (ValueError, KeyError, OSError):
        return text
    sides, docs = [], set()
    for x in out.get("sides") or []:
        n, says = x.get("source"), (x.get("says") or "").strip().rstrip(".")
        if n in cited and says and sources.pages[n - 1][0] not in docs:
            docs.add(sources.pages[n - 1][0])
            sides.append((n, says))
    first, rest = parts(text)
    if not out.get("differ") or len(sides) < 2 or len({s.casefold() for _, s in sides}) < 2:
        return text
    if {sources.pages[n - 1][0] for n, _ in sides} <= {sources.pages[int(m) - 1][0] for m in re.findall(r"\[(\d+)\]", first) if 0 < int(m) <= len(sources.pages)}:
        return text

    def named(n):
        doc = sources.pages[n - 1][0]
        title, dated = sources.store.db.execute("SELECT title, coalesce(dated, '') FROM docs WHERE id = ?", (doc,)).fetchone()
        old = sources.old.get(doc, (None, False))[1]
        return f"{'the former edition ' if old else ''}\"{title}\"{f' ({day(dated)})' if dated else ''}"
    sides.sort(key=lambda s: sources.old.get(sources.pages[s[0] - 1][0], (None, False))[1])  # what holds now first
    said = "; ".join(f"{named(n)} says {says} [{n}]" for n, says in sides)
    return f"Your documents differ: {said[0].upper()}{said[1:]}." + rest


def second(store, embedder, queries, read_only, sources, quotes, passages, seen):
    """At least OTHER passages from other documents than the one that leads, in place of the leading document's weakest ones: a second
    document on the same subject has to be seen to show where they differ. When the first search found no other document, a wider one looks."""
    if not quotes:
        return quotes
    doc = lambda q: sources.pages[q[0] - 1][0]
    lead = doc(quotes[0])
    have = sum(doc(q) != lead for q in quotes)
    if have >= OTHER:
        return quotes
    pool = [(h, p) for _, h, p in passages if h["doc"] != lead]
    if not pool:
        pool = [(h, p) for h in search(store, embedder, queries, k=80, read_only=read_only) if h["doc"] != lead
                for p in sorted(h["passages"], key=lambda p: -p["score"]) if p["kind"] != "card"]
    added = []
    for h, p in pool:
        picture = p["kind"] in ("picture", "figure")
        if not p["text"] or (picture, p["text"]) in seen:
            continue
        seen.add((picture, p["text"]))
        sources.boxes.setdefault((h["doc"], h["page"]), p["box"])
        added.append((sources.number(h["doc"], h["page"]), p["text"], "picture" if picture else "passage"))
        if len(added) >= OTHER - have:
            break
    drop = {id(q) for q in [q for q in quotes if doc(q) == lead][::-1][:max(0, len(quotes) + len(added) - PASSAGES)]}
    return [q for q in quotes if id(q) not in drop] + added


def kept(passages):
    """The found passages [(score, hit, passage)], best first, without those of weak documents (KEEP) and beyond PER_DOC from one document. In a library
    of 300 books, 60 % of the passages given came from books unrelated to the question, and the proof was given less often (g13full)."""
    mass = {}
    for score, h, _ in passages:
        mass[h["doc"]] = mass.get(h["doc"], 0.0) + score
    top = max(mass.values(), default=0.0)
    out, count = [], {}
    for x in passages:
        d = x[1]["doc"]
        if mass[d] * 100 < KEEP * top or (PER_DOC and count.get(d, 0) >= PER_DOC):
            continue
        count[d] = count.get(d, 0) + 1
        out.append(x)
    return out


def unnamed(question, text):
    """Part numbers, model names and codes in the question that no passage has: then the passages may be about something with a similar name."""
    flat = re.sub(r"[^0-9a-z]", "", text.casefold())
    codes = [w for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9./-]*[A-Za-z0-9]", question) if re.search(r"\d", w) and re.search(r"[A-Za-z]", w)
             and not re.fullmatch(r"(?:fy|q|h|yr|y)\d{1,4}|\d+(?:st|nd|rd|th|s|am|pm|k|m|kg|g|mm|cm|km|ml|l|v|w|kw|h|hrs?|mins?|yrs?|days?|%)", w, re.I)]
    return [w for w in dict.fromkeys(codes) if re.sub(r"[^0-9a-z]", "", w.casefold()) not in flat]


def unyeared(question, text):
    """Years that the question names and no passage on its subject does (ux-3 tenant: asked about 2027, the answer gave a fee "for the rest of
    the term" as fact). A passage counts when it shares a word with the question besides the year: the tenant's evidence also held a tax
    leaflet's "31 January 2027", which kept this from firing."""
    stems = {t.casefold()[:5] for t in terms(question) if len(t) >= 4 and not YEAR.fullmatch(t)}

    def about(part):
        return not stems or any(w[:len(s)] == s for w in re.findall(r"[^\W_]{4,}", part.casefold()) for s in stems)
    near = [p for p in re.split(r"\n\s*\n", text) if about(p)]
    return [y for y in dict.fromkeys(YEAR.findall(question)) if not any(re.search(rf"\b{y}\b", p) for p in near)]


LABEL = re.compile(r"\b(?:labell?ed|marked|captioned|on (?:the|a|its) (?:map|plan|plat|drawing|diagram|chart|picture|photo\w*|figure|sketch))\b", re.I)
HOP = 1  # 1: a question that names a code (an invoice number) also searches for the name and the amount on the page that holds the code, since a
#  bank statement or a ledger writes the payment without the code (ux-3 bookkeeper: the statement row was never found, only the invoice)
MONEY = re.compile(r"\b\d{1,3}(?:,\d{3})*\.\d{2}\b")
LEAD = re.compile(r"^(?:(?:Supplier|Vendor|Seller|From|Payee|Bill|Billed|Sold|By|To|Invoice|Remit|Pay)\s+)+")
SUFFIX = re.compile(r"\s+(?:Ltd|Limited|Inc|LLC|LLP|plc|Co|Company|GmbH|Corp|Corporation)\b\.?$", re.I)
TOTAL = re.compile(r"\btotal\b[^0-9\n]{0,30}?(\d{1,3}(?:,\d{3})*\.\d{2})\b", re.I)
FIRM = re.compile(r"\b((?:[A-Z][\w&'-]*\s+){1,4}(?:Ltd|Limited|Inc|LLC|LLP|plc|Co|Company|GmbH|Corp|Corporation)\b\.?)")


def hop(question, hits, page=lambda doc, n: ""):
    """One more query from the page that holds a code the question names: the firm named after the code (else the document's name without the
    code) and the invoice's total (else its largest amount); or None. Reads on from the code, onto the next page while no total has come (ux-3
    bookkeeper, 02:33: F-2291 starts at the foot of page 7, below the previous invoice's 7,920.00, and its total of 2,580.00 is on page 8)."""
    if not HOP:
        return None
    codes = [w for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9./-]*[A-Za-z0-9]", question) if re.search(r"\d", w) and re.search(r"[A-Za-z]", w) and len(w) >= 4]
    for h in hits[:5]:
        text = " ".join(p["text"] or "" for p in h["passages"])
        code = next((c for c in codes if c.casefold() in text.casefold()), None)
        if not code:
            continue
        whole = page(h.get("doc"), h.get("page")) or ""
        at = whole.casefold().find(code.casefold())
        rest = whole[at:] if at >= 0 else text
        if not TOTAL.search(rest):
            rest += " " + (page(h.get("doc"), (h.get("page") or 0) + 1) or "")[:3000]
        totals = TOTAL.findall(rest)
        amounts = totals or MONEY.findall(rest) or MONEY.findall(text)
        if not amounts:
            continue
        big = totals[0] if totals else max(amounts, key=lambda a: float(a.replace(",", "")))
        named = lambda s: [f for f in (LEAD.sub("", f) for f in FIRM.findall(s)) if f.casefold() not in h["title"].casefold()]
        firms = named(rest[:400])[:1] or (named(whole[max(0, at - 150):at])[-1:] if at > 0 else []) or named(rest)[:1]  # nearest the code: just
        # after it (a heading "Invoice F-2291" over "Fenwright Fixings Ltd"), else just before it ("Supplier Fenwright Fixings Ltd, Invoice F-2291")
        if firms:
            return f"{SUFFIX.sub('', firms[0]).strip()} {big}"
        name = re.sub(re.escape(code), " ", h["title"], flags=re.I)
        name = re.sub(r"\b(?:invoice|receipt|no|number|ref)\b\.?|[#:]", " ", name, flags=re.I)
        return " ".join(name.split() + [big])
    return None


CLOCK = re.compile(r"\b\d{1,2}:\d{2}\b(?:\s?[ap]\.?m\.?)?|\b\d{1,2}\s?(?:[ap]\.m\.|[ap]m\b|o'clock)", re.I)


def pictured(text, quotes):
    """A clock time that only a picture's description holds is the app's reading of the picture, which can be wrong (BRIEF: clock hands are a known
    limit); the sentence says so (ux-3 collector: 4:15 and 3:45 read from pictures were stated as fact)."""
    plain_text = " ".join(re.sub(r"\[picture:[^\]]*\]", " ", t) for _, t, kind in quotes if kind != "picture")
    out = []
    for s, gap in sentences(text):
        times = [t for t in CLOCK.findall(s) if t not in plain_text]
        if times and not re.search(r"\b(?:picture|photo|image|drawing|illustration|reading|appears|seems)\b", s, re.I):
            m = re.search(r"(\s*(?:\[\d+\])+)?(\W*)$", s)
            s = s[:m.start()] + " (the app's reading of a picture; clock hands are often misread)" + s[m.start():]
        out.append(s + gap)
    return "".join(out).rstrip()


def notes_text():
    """What the writer is told about its notes and the two parts, with the settings that are on."""
    return (NOTES_DIFFER if DIFFER else NOTES).replace("At most eight lines.", (WHO_TEXT.strip() + " " if WHO else "") + "At most eight lines.")


def asking(talk, more):
    last = talk[-1]["content"]
    return talk[:-1] + [{**talk[-1], "content": last + more if isinstance(last, str) else last + [{"type": "text", "text": more}]}]


def answer(store, embedder, chat, question, history=(), read_only=True, trace=False, pack=Pack(), crop=None, again=False):
    """See written(). A prompt that turns out too long for the context (dense tables: fewer characters to a token than reckoned) is made again once,
    with as much less evidence as it was over and a tenth more."""
    try:
        yield from written(store, embedder, chat, question, history, read_only, trace, pack, crop=crop, again=again)
    except TooLong as e:
        fit = max(0.3, 1 - 1.1 * (e.tokens - e.ctx + 1400) / max(1, (e.ctx - OTHERS)))
        yield from written(store, embedder, chat, question, history, read_only, trace, pack, fit, crop, again)


def left_out(store, embedder, queries, read_only, hits, most=2):
    """Titles of documents left out of answers (unread) that match the question better than everything searched (ux-3: the researcher asked about
    "the replication", which was left out, and the answer called another paper the replication)."""
    if not read_only or not store.db.execute("SELECT EXISTS(SELECT 1 FROM docs WHERE read = 0 AND status = 'done')").fetchone()[0]:
        return []
    best = max((h["score"] for h in hits), default=float("-inf"))
    unread = {i for (i,) in store.db.execute("SELECT id FROM docs WHERE read = 0")}
    words = lambda s: {w.rstrip("s") for w in re.findall(r"[a-z]{5,}", s.lower())}
    # Also when the question names the document by a word of its title that no searched document has in its own (ux-3 again, 02:13: the field
    # trial's passage scored as high as the replication's, so the score alone missed it, and the answer called the field trial the replication).
    named = words(queries[0]) - set().union(*(words(h["title"]) for h in hits))
    found = [h for h in search(store, embedder, queries[:1], k=most + 2, read_only=False)[:most + 2]
             if h["doc"] in unread and (h["score"] > best or named & words(h["title"]))]
    found.sort(key=lambda h: -len(named & words(h["title"])))  # the title that has most of the question's own words first (stable: then by score)
    return list(dict.fromkeys(h["title"] for h in found))[:most]


def written(store, embedder, chat, question, history=(), read_only=True, trace=False, pack=Pack(), fit=1.0, crop=None, again=False):
    """Yields events: {"hits": [...]}, {"searches": [...], "whole": [documents]}, {"reading": [...]} or {"evidence": [(source, text, kind)]}, {"text": "..."} and last {"done": {...}}.

    history: earlier (question, answer) pairs. crop(doc, page, box, most): PNG of a part of a page, for the pictures a denial is tried again with. again: the same question was just answered, so it is written at AGAIN. trace: also yields {"prompt": [...]}, what the answer is written from, and {"raw": the text as it was written}.

    Tried and dropped, each measured against this: good answers as examples in the prompt (-0.16 +- 0.31), the two best pictures in the prompt (+0.33 +- 0.45)
    or each looked at again for the question (+0.07 +- 0.56), notes taken from one document after the other (-0.44 +- 0.52),
    and one answer made out of three drafts (no better, and twice as slow)."""
    before = [q for q, _ in history][-1:]
    queries = [question] + [f"{b} {question}" for b in before] + pack.queries(question)
    hits = search(store, embedder, queries, k=max(20, PASSAGES), read_only=read_only)
    if more := hop(question, hits, lambda doc, n: (store.db.execute("SELECT text FROM pages WHERE doc = ? AND page = ?", (doc, n)).fetchone() or [""])[0]):
        queries = queries + [more]
        hits = search(store, embedder, queries, k=max(20, PASSAGES), read_only=read_only)
        # the record of the payment is in another document (a bank statement), whose page scores only on this query: its best passage leads
        # (ux-3 bookkeeper: the statement row was found but fell below the 40 passages of the invoice bundle)
        sums = MONEY.findall(more)  # only a page that writes the amount itself (the search alone also brings near misses from anywhere)
        lead = [h for h in search(store, embedder, [more], k=40, read_only=read_only) if h["doc"] not in {x["doc"] for x in hits[:3]}
                and any(m in (p["text"] or "") for p in h["passages"] for m in sums)][:2]
        got = {(h["doc"], h["page"]) for h in lead}
        hits = hits[:1] + lead + [h for h in hits[1:] if (h["doc"], h["page"]) not in got]
        payments = {(h["doc"], h["page"]) for h in lead}
        lead = {h["passages"][0]["id"] for h in lead if h["passages"]}
    else:
        lead, payments = set(), set()
    drawn = LABEL.search(question)
    if drawn:  # asked what a plan, map or picture shows: the pages whose pictures fit lead (ux-3 historian: the answer came from prose about the plan)
        pics = search(store, embedder, queries[:1], k=5, read_only=read_only, pictures=True)
        got = {(p["doc"], p["page"]) for p in pics}
        hits = pics + [h for h in hits if (h["doc"], h["page"]) not in got]
    yield {"hits": hits}
    near = {h["doc"] for h in hits}
    listing = library_list(store, read_only, near=near)
    known = {i for (i,) in store.db.execute("SELECT id FROM docs WHERE status = 'done'" + (" AND read = 1" if read_only else ""))}
    docs = whole.meant(chat, library_list(store, read_only, near=near, numbers=True), question, before, known)
    yield {"searches": queries[1:], "whole": docs}
    sources, quotes, seen, boxes = Sources(store), [], set(), {}
    passages = kept(sorted(((p["score"], h, p) for h in hits for p in h["passages"] if p["kind"] != "card"), key=lambda x: (x[2].get("id") not in lead, -x[0])))
    for doc, page, text, box in pack.look_up(store, question, known)[:PASSAGES // 2]:  # asked for by name or by a value: that leads
        sources.boxes.setdefault((doc, page), box)
        seen.add((False, text))
        quotes.append((sources.number(doc, page), text, "passage"))
    for _, h, p in passages:
        picture = p["kind"] in ("picture", "figure")  # found by how it looks or by its description, which is what the answer needs
        text = p["text"] or next((t for (t,) in store.db.execute("SELECT text FROM passages WHERE doc = ? AND page = ? AND kind = 'figure' AND box = ?", (h["doc"], h["page"], json.dumps(p["box"])))), "")
        if text and (picture, text) not in seen and len(quotes) < PASSAGES:
            seen.add((picture, text))
            sources.boxes.setdefault((h["doc"], h["page"]), p["box"])
            quotes.append((sources.number(h["doc"], h["page"]), text, "picture" if picture else "passage"))
            if picture:
                boxes.setdefault(quotes[-1][0], p["box"])
    quotes = second(store, embedder, queries, read_only, sources, quotes, passages, seen)
    if docs:
        yield {"reading": [(d, None) for d in docs]}
        text, how = whole.read(chat, sources, docs, question, int((chat.ctx - OTHERS) * 3 * fit))
        quotes = []
    else:
        yield {"evidence": quotes}
        quotes, old = apart(quotes, sources, question)
        earlier = by_year(quotes, sources, question) if YEARS else []
        quotes = [q for q in quotes if q not in earlier]
        most = int((chat.ctx - OTHERS) * 3 * fit)  # characters that fit
        aside = {"old": min(5000, most // 5) if old else 0, "earlier": min(10000, most // 4) if earlier else 0}
        text = evidence.pack(sources, quotes, question, min(ROOM, most - sum(aside.values())), WIDE) or "nothing"
        if old:
            text += ("\n\nFROM FORMER EDITIONS. They have been replaced, and what they say doesn't hold any more. Use them only if nothing above has the answer, and then say in the same sentence that it comes from the former edition:\n\n"
                     + evidence.pack(sources, old, question, aside["old"], WIDE))
        if earlier:
            text += ("\n\nFROM DOCUMENTS FOR AN EARLIER YEAR. The question names no year, so the later ones above count. Where the later ones say something on the question, leave these out. What only these say belongs in the answer, with its year:\n\n"
                     + evidence.pack(sources, earlier, question, aside["earlier"], WIDE))  # all of them: opening hours may stand only there
        quotes = quotes + old + earlier
        how = (" Read each clause to its end: its conditions, exceptions and cases belong to it. Many passages only look"
               " similar: use what answers the question and leave out the rest.")
    talk = [{"role": "system", "content": SYSTEM + "".join(f"\n{r}" for r in (pack.rules, getattr(chat, "profile", {}).get("rules"), SCOPE and "- " + SAME_THING) if r) + "\n\n" + listing}]
    for q, a in list(history)[-3:]:
        talk += [{"role": "user", "content": q}, {"role": "assistant", "content": re.sub(r"\s*\[\d+\]", "", a)[:1500]}]
    stale = sorted({n for n, _, _ in quotes if sources.old.get(sources.pages[n - 1][0], (0, False))[1]})
    today = datetime.date.fromisoformat(os.environ["PDFRAG_TODAY"]) if os.environ.get("PDFRAG_TODAY") else datetime.date.today()  # eval runs pin it: a run across midnight gave the model another prompt in its second half
    given = f"The question is: {question}\n\n{'What the documents say, page by page' if docs else 'Passages from the library that fit the question best'}:\n\n{text}\n\nToday is {today.day} {today:%B %Y}."
    left = left_out(store, embedder, queries, read_only, hits)
    if left:
        how += (f" The user left {' and '.join(chr(34) + t + chr(34) for t in left)} out of answers; it fits the question better than these passages. If the"
                " question is about it, the first part says first that it is left out of answers, and never presents another document as it.")
    if lead:  # ux-3 bookkeeper: the statement row was in the evidence, but without the invoice's code the writer did not take it for the payment
        how += (f" The invoice's firm and amount are {more}. A bank statement or ledger line that pays that firm that amount is the payment of it even"
                " without the invoice's code: give its date first (not opening with what the documents don't say), cite the line, and say that it doesn't name the code. Name the firm and"
                " amount as the line writes them: no company ending or currency the line and its table don't show.")
    if drawn:
        how += (" The question asks what a picture, plan or map shows: answer from the [picture: ...] descriptions. If no description holds it, say that"
                " first, and give other text only as what that text says.")
    if years := unyeared(question, text):
        how += (f" None of the passages names {' or '.join(years)}: unless they give dates that cover it, the first part says that your documents don't settle"
                " it for that year, and gives what they do say with the period it covers. \"For the rest of the term\" or \"from now on\" covers no named"
                " year: give the term's dates if a passage has them.")
    missing = unnamed(question, text)
    if missing:
        how += f" None of the passages names {' or '.join(chr(34) + w + chr(34) for w in missing)}: if none of them is about it, the first part says that your documents don't mention it."
    ask = (given + f" Now answer this question by the rules: {question}\nAnswer only from these passages (and the list of documents, if they ask"
           " what the library holds) and cite their numbers." + how + former(stale, {n for n, _, _ in quotes}, sources))
    talk = merged(talk + [{"role": "user", "content": ask}])
    if trace:
        yield {"prompt": talk}
    text, noted = "", [0]

    def counting(pieces):  # the window counts the notes as they come (ux-1: one unchanging line during 10 to 20 s)
        for piece in pieces:
            noted[0] += (piece or "").count("\n")
            yield piece
    warm = {"warm": AGAIN} if again else {}
    for piece in chat.stream(talk, **warm) if docs else after_notes(counting(chat.stream(asking(talk, notes_text()), **warm))):
        if piece is None:
            yield {"thinking": True, "notes": noted[0]}
        else:
            text += piece
            yield {"text": piece}
    if trace:
        yield {"raw": text}
    shown = []
    yield {"checking": True}
    if not docs:
        def look(close):
            out = []
            for n in dict.fromkeys(n for n, _, kind in close if kind == "picture" and n in boxes):
                doc, page = sources.pages[n - 1]
                with contextlib.suppress(ReaderError, OSError, KeyError):  # the file may be gone
                    out.append((n, crop(doc, page, with_legend(store.db, doc, page, boxes[n]), FINE)))
                if len(out) >= LOOK:
                    break
            return out
        text = restated(chat, question, text, sources, quotes, look if crop else None, shown)
    seen_in = [s for s, _ in sentences(cites.plain(text)) if any(f"[{n}]" in s for n in shown)]  # what it read in a picture stands in no text
    text = cites.mend(grounded(cites.plain(text), " ".join([listing, given, question, *seen_in, *(x for turn in history for x in turn)])), cites.shown_in(given))
    if SAME and not docs:
        text = same_thing(chat, question, text, sources, quotes)
    text = side_by_side(chat, question, text, sources)
    text = both_sides(chat, question, text, sources)
    text = repeated(text)
    text = re.sub(r"\n+\W*also in (?:your|the) documents\W*$", "", text, flags=re.I)  # each of its lines was left out
    text = unmarked(text)
    if not docs:
        text = corrected(pictured(text, quotes))
    first, _ = parts(text)
    pics = {n for n, _, kind in quotes if kind == "picture"}
    if drawn and pics and not DENIAL.search(first) and not {int(n) for n in re.findall(r"\[(\d+)\]", first)} & pics:  # ux-3 historian: the label came from prose
        text = "The descriptions of the pictures in your documents don't show this; the text says: " + text
        first, _ = parts(text)
    if years and not DENIAL.search(first) and not any(y in first for y in years):  # the writer took "for the rest of the term" as covering it (ux-3 tenant)
        text = f"Your documents don't settle this for {' or '.join(years)}: none of them names that year. " + text
    if not docs:
        text = told_apart(text, sources)
        if LOCATE:
            text = located(text, sources, question)
        text = matched(paged(text, sources), sources, payments, question)
        text = stand_in(text, question, left, sources)
        if CHECK:
            before = text
            text = checked(chat, question, text, cites.shown_in(given))
            if trace and text != before:
                yield {"unchecked": done(before, sources)["text"]}  # with the markers as the user would have seen them
    near, how = closest(text, sources, quotes, question=question) if not docs else ([], "")
    finished = done(text, sources)
    if near:
        finished |= {"closest": [sources.link(n) for n in near], "searched": how}
    yield {"done": finished}
