"""How a question is answered: one search, the best passages with their headings, one call of the chat model. Questions about whole documents: whole.py."""
import base64
import contextlib
import datetime
import json
import os
import re

from . import cites, editions, evidence, places, whole
from .answer import NUMBER, OTHERS, Read, SYSTEM, Sources, TooLong, day, done, figure, figures, former, grounded, library_list, merged, sentences, unread, with_legend
from .packs import Pack
from .reader import ReaderError
from .evidence import words
from .search import STOP, search, stem, terms

PASSAGES = 40      # best passages that the answer is written from
ROOM = 30000       # characters of evidence, about 8,000 tokens
WIDE = 300         # characters to add round each passage, from under the same heading
KEEP = 0           # per cent: only documents whose passages among the found add up to at least that share of the strongest document's (0: all)
PER_DOC = 0        # at most that many passages from one document (0: no limit)
OTHER = 4          # passages from documents other than the one that leads, so that a second source on the subject and where it differs come into view
SCOPE = 0          # 1: the writer is told that a document counts only when it is about the same thing as the question (off until measured)
YEARS = 1          # 1: of documents for different years only the latest one's passages stand in front when the question names no year
NOTES = """

First write short notes: one line for each document that says something on exactly this question, with its name and date and everything it says on it, with all values, conditions and exceptions, and the [n]. Look through all passages for them, also tables and pictures. An amendment, another edition or a second document covering the same item, period, and measure with another value or position gets a line of its own. At most eight lines. Then write "Answer:" on a new line and the answer for the person in its two parts: the direct answer from the note that answers best, then "Also in your documents:" with the other notes, one line each."""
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
    "the direct answer from the note that answers best (where notes on exactly this question give different values or positions, the first part gives each"
    " source and its position side by side with its document and date in a few words, presenting another passage as a conflict only when it covers the"
    " same item, period, and measure or when a later document explicitly amends it, the replacing one first), then")
DIRECT_ANSWER = (
    "\n\nWrite only the answer for the person in its two parts, with no Notes section and no \"Answer:\" heading: "
    "first the direct answer from the best source (where documents on exactly this question give different values, the first part gives each "
    "with its document and date in a few words; where one says that it replaces or changes another, that one first), "
    "then, only if other documents also say something on exactly this question or differ, \"Also in your documents:\" with one line per other document "
    "(leave that heading out completely when no other document applies; never write \"none\"). "
    "End every sentence and every bullet with its passage number in plain ASCII square brackets, like [1] or [1][2] "
    "(use only the passage numbers shown above, never a year or section number)."
)
ANSWER_HEAD = re.compile(r"(?:^|\n)[ \t#*>-]*(?:(?:The |Final |Direct )?Answer)\**(?::\**\s*|[ \t]*\n+)(?=\*+\s+\S|\*\*?[^\s*]|[^\s*])", re.I)


SAME_THING = """A document counts for this question only when it is about the same thing: the same item, product, model, recipe, pattern, person, place, case or set of rules as the question, in the same country or programme. A passage that only shares words with the question is not about it: another machine's bolts, another country's tax rule, a public housing rule for a private lease, another recipe with the same ingredient. Leave such documents out of the notes, the answer and the list."""


def after_notes(pieces):
    """The answer without the notes before it; None for each hidden piece, so that the window can show that something is happening.

    The notes keep the model from saying that something isn't there before it has looked, and from forgetting the second document."""
    text, shown = "", False
    for piece in pieces:
        if piece is None or shown or isinstance(piece, Read):
            yield piece
            continue
        text += piece
        start = ANSWER_HEAD.search(text)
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


def in_time(question, history):
    """The question with the year and the words about the past of the last of the three turns before it that has any, when it has none itself:
    "And when was the first instalment due?" after a question about 2024 is about 2024."""
    if PAST.search(question) or YEAR.search(question):
        return question
    said = next((q for q, _ in reversed(list(history)[-3:]) if PAST.search(q) or YEAR.search(q)), "")
    return " ".join([question, *(m[0] for m in PAST.finditer(said)), *YEAR.findall(said)])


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


VERDICTS = 0  # side_by_side off (2026-12-19): over nine g-runs it helped no saved answer and rewrote right ones (education-31, academic-25, education-20)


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
NONE_FOUND = re.compile(r"\W*there (?:is|are) no\b(?![^.\n]{0,80}\b(?:documents?|passages?|sources?|library|mention\w*|information|details?|stated|given|specified|listed|shown|provided)\b)[^\n]*\[\d+\]", re.I)
BUT = re.compile(r"[,;]?\s+(?:but|however|although|though|yet)\b", re.I)  # "documents don't give X, but Y was paid on Z [1]": a finding, not a denial
CLOSEST = 8  # passages that a denied answer is tried again with
MORE_PICTURES = 4  # further picture descriptions for a question about a photo (ux-8 cook: the blue bowl with the spoon was the ninth passage)
OF_PICTURE = re.compile(r"\b(?:photo\w*|pictures?|pics?|image|drawing|illustration|poster|cover|panel|sketch|map|diagram)\b", re.I)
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


SAME_LINE = re.compile(r"(?<=[.!?\])\"”])[ \t]+(?=(?:\*\*)?Also in (?:your|the) documents(?:\*\*)?:(?:\*\*)?[ \t]*\n)")


def own_line(text):
    return SAME_LINE.sub("\n\n", text, count=1)


DUTY = re.compile(r"\b(the (\w+)) (?:must|shall|has to|have to|is required to) (?:give|provide|serve|send|pay|supply|deliver)((?: [\w'’-]+){1,8}?)(?=(?: (?:for|to|before|within|when|if)\b| ?\[|[.,;]))"
                  r"((?:(?!,? (?:though|although|but|except|unless|however|while|and the)\b)[^.;\[]){0,300})(?=[.;\[]|,? (?:though|although|but|except|unless|however|while|and the)\b|$)", re.I)
RECIPIENT = re.compile(r"^\s*(?:(?:the|your|their|its|each|any) )?[\w'’-]+ with (?=(?:the|a|an|any|such|\w+) )", re.I)
CONDITION = r"\b(?:on|upon|after|with|following|subject to|on receipt of) "


def duty(text, sources):
    """"The Tenant must provide the notice required by law for repair", where the page says that the Tenant shall give access on that notice: the page's own clause takes its place.
    Only a clause that says what must be done, holds the numbers of the answer's sentence and one of the words after the thing owed does, and only where the page nowhere
    says that this party gives the thing or that it is due ("a receipt must be issued within 7 days")."""
    first, rest = parts(text)
    its = lambda t: {stem(w) for w in words(t) if w not in STOP}
    for s, _ in sentences(first):
        cited = [int(n) for n in re.findall(r"\[(\d+)\]", s)]
        for m in DUTY.finditer(s):
            owed = re.escape(re.sub(r"\W+", " ", RECIPIENT.sub(" ", m[3])).strip())
            given = rf"\b{re.escape(m[1])}\b[^.]*" + r"\b(?:give|provide|serve|send|pay|supply|deliver) (?:(?:[\w'’-]+ ){1,3}with )?" + owed + r"\b|\b" + owed + r" (?:shall|must|will|has to|is to) be\b"
            after, numbers = its(m[4]), {w for w in its(m[3] + m[4]) if NUMBER.search(w)}
            for n in cited if owed and 1 <= min(cited) and max(cited) <= len(sources.pages) else ():
                page = page_text(sources, *sources.pages[n - 1])
                if re.search(given, re.sub(r"[^\w.]+", " ", page), re.I):
                    continue
                for told in re.split(r"(?<=[.!?])\s+|\s*\n\s*\n\s*", page):
                    told = " ".join(told.split())
                    if (len(told) < 300 and re.match(rf"\W*{re.escape(m[1])} (?:shall|must|will|has to|is required to)\b(?! not\b)", told, re.I)
                            and re.search(CONDITION + owed + r"\b", re.sub(r"[^\w.]+", " ", told), re.I) and numbers <= its(told) and (not after or after & its(told))):
                        clause = told.strip().rstrip(".")
                        at = m[0].rstrip()
                        return first.replace(at, (clause[0].lower() if at[0].islower() else clause[0]) + clause[1:], 1) + rest
    return text


BOX = re.compile(r"\b(?:P\.?\s?O\.?\s?Box|Post Office Box|GPO Box|Room|Suite|Office|Form|Unit|Counter|Desk)\s+[A-Z]{0,3}-?\d[\w-]*|(?<![\w.])\+?\d[\d ()-]{7,}\d(?![\w.])", re.I)
ENDED = (r"\s*(?:\([^()]{0,60}\)\s*)?(?:has |have |was |were |is |are |will be )?(?:been )?(?:now |permanently )?"
         r"(?:closed|withdrawn|discontinued|cancelled|disconnected|abolished|out of use|no longer (?:in use|used|open|valid|accepted|monitored))\b[^.;\n\[]{0,60}")


def with_more(first, more):
    first = first.rstrip()
    return first + ("\n\n" if re.match(r"\s*(?:[-*•]|\d+[.)])\s", first.rsplit("\n", 1)[-1]) else " ") + " ".join(more)


def ended(text, sources):
    first, rest = parts(text)
    if DENIAL.search(first):
        return text
    cited = [n for n in dict.fromkeys(int(n) for n in re.findall(r"\[(\d+)\]", first)) if 1 <= n <= len(sources.pages)]
    told = []
    for name in dict.fromkeys(" ".join(m[0].split()) for m in BOX.finditer(re.sub(r"\[\d+\]", " ", first))):
        its = r"\s+".join(map(re.escape, name.split()))
        if re.search(its + r"(?![\w-])[^.;\n]{0,40}\b(?:closed|withdrawn|discontinued|cancelled|disconnected|abolished|out of use|no longer)\b", first, re.I) or re.search(r"\b(?:former(?:ly)?|old|previous(?:ly)?|earlier|until|was)\b[^.;\n]{0,40}" + its + r"(?![\w-])", first, re.I):
            continue
        for n in cited:
            m = re.search(r"(?<![\w-])" + its + r"(?![\w-])" + ENDED, " ".join(page_text(sources, *sources.pages[n - 1]).split()), re.I)
            if m:
                told.append(f"{m[0].strip().rstrip(',')} [{n}].")
                break
    return with_more(first, told) + rest if told else text


RUN = re.compile(r"(?:\[\d+\]){2,}")


def shown_first(text, sources):
    def order(m):
        begin = max(text.rfind(c, 0, m.start()) for c in "\n]") + 1
        claim = text[begin:m.start()].rpartition("): ")[2]
        facts = set(re.findall(r"(?<![\w.,])\d+(?:[.,]\d+)*\s?%|(?<![\w.,])\d+(?:[.,]\d+)+|(?<![\w.,])\d{2,}", claim)) | set(re.findall(r"(?<=[a-z,] )[A-Z][a-z]{3,}", claim))
        marks = [int(n) for n in re.findall(r"\d+", m[0])]
        if len(facts) < 2 and not any(re.search(r"%|\d[.,]\d", f) for f in facts) or not all(1 <= n <= len(sources.pages) for n in marks):
            return m[0]
        held = {n: sum(re.search(rf"(?<![\w.,]){re.escape(f)}(?!\w)", page) is not None for f in facts)
                for n in marks for page in [page_text(sources, *sources.pages[n - 1])]}
        best = max(marks, key=lambda n: held[n])
        if held[best] < len(facts) or held[marks[0]] * 2 > len(facts):
            return m[0]
        return "".join(f"[{n}]" for n in [best, *(n for n in marks if n != best)])
    return RUN.sub(order, text)


def parts(text):
    """(the direct answer, the rest: the list of the other documents with its heading, or "")."""
    m = ALSO.search(text)
    return (text[:m.start()], text[m.start():]) if m else (text, "")


SAME = 2     # each also-line from a document the first part doesn't cite is checked on its own: about the same thing, or only similar. 2, the milder question, is the
             # default since g17 (own libraries +0.02 +- 0.12 against g14, correct second sources 13 % to 13 %) and g17full (+0.08 +- 0.13 against g14full,
             # foreign also-lines 124 to 50); 1 dropped correct second sources (13 % to 3 %); 0 turns it off
SAME_MOST = 4  # lines checked at most; one short call each
SAME_ASK = """{before}The question: {question}

The answer from the user's documents:
{first}

Another passage, from {name}:
{passage}

Is this passage about the same thing that the question asks about: the same product, machine, person, place, recipe, work, contract or rule, and the
same country or body that makes the rule, so that someone asking the question would want to see it beside the answer? A passage that only shares words
with the question, or is about another product, another person or place, another kind of thing, or another country's or body's rule, is not."""
SAME_ASK2 = """{before}The question: {question}

The answer from the user's documents:
{first}

Another of the user's documents, {name}, says:
{passage}

Is this other document on the same subject as the question, so that the user would want it listed as another source? Yes when it is about the same item,
machine, recipe, person, place, task or rule, even when it gives other details or another value, is another edition, or disagrees. No only when it is
about something else that merely shares words with the question (another product or person, another kind of thing), or when it is the rule of another
country or body than the one the question or the answer is about."""
SAME_SCHEMA = {"type": "object", "properties": {"same": {"type": "boolean"}}, "required": ["same"], "additionalProperties": False}
SAME_DOC = 1  # 1: also check same-document also-lines from another page; keep distinct/conflicting facts, drop pure repetition or off-subject padding
SAME_DOC_ASK = """{before}The question: {question}

The direct answer (which already cites {name}):
{first}

An extra bullet under "Also in your documents" from another page of the same document, {name}:
{line}

The passage it cites:
{passage}

Should this extra bullet be kept under "Also in your documents"?
Keep it (keep: true) when it adds a different or conflicting value, a second item or part the question asks for, a condition, limit or exception, or another relevant fact about the exact thing asked that the direct answer left out.
Drop it (keep: false) ONLY when it merely repeats or rephrases what the direct answer already says, or when it is about a different item, topic, person, rule or metric than what the question asks."""
SAME_DOC_SCHEMA = {"type": "object", "properties": {"keep": {"type": "boolean"}}, "required": ["keep"], "additionalProperties": False}


NUMBER_WORDS = {w: str(k) for k, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split())}


def figured(text):
    text = re.sub(r"\[\d+\]|\bpages?\s+\d+", " ", places.CITE_DATE.sub(" ", text))
    text = re.sub(r"\b(" + "|".join(NUMBER_WORDS) + r")\b", lambda m: NUMBER_WORDS[m[1].casefold()], text, flags=re.I)
    return re.sub(r"\b(1[0-2]|0?[1-9])\s?([ap])\.?m\b\.?", lambda m: f"{int(m[1]) % 12 + (12 if m[2].casefold() == 'p' else 0):02d}:00", text, flags=re.I)


def named_items(text):
    text = figured(text)
    return {(stem(m[1].casefold()), m[2].casefold()) for m in re.finditer(r"\b([^\W\d_]{3,})\s(\d+[a-z]?)\b(?![.,:]\d)", text, re.I)
            if m[1].casefold() not in STOP and not YEAR.fullmatch(m[2]) and m[1][:3].title() not in MONTHS} | set(re.findall(r"\b\d\d:\d\d\b", text))


def counted(text):
    out = {}
    for m in re.finditer(r"(?<![\w.,:])(\d+(?:[.,]\d+)*)\s?([^\W\d_]{3,})", figured(text)):
        if m[2].casefold() not in STOP and m[2][:3].title() not in MONTHS:
            out.setdefault(stem(m[2].casefold()), set()).add(m[1].replace(",", ""))
    return out


def must_stay(question, first, line):
    line = re.sub(r'^\W*"[^"\n]{2,200}"', " ", line)
    if named_items(question) & named_items(line):
        return True
    asked, told = {stem(w) for w in words(question)}, counted(first)
    return any(unit in asked and unit in told and numbers - told[unit] for unit, numbers in counted(line).items())


def same_thing(chat, question, text, sources, quotes, before=""):
    """The list of other documents without those that are only similar, and without same-document bullets from other pages that only repeat or pad.
    (g16full: the 58 answers that cite a public book beside the user's own lost 2.47 each against the small libraries, the other 294 0.11; a rule in the
    writer's prompt trimmed them only from 66 to 58.) A same-page bullet stays for repeated() to drop; a bullet from another page of a document the
    first part already cites is checked with SAME_DOC_ASK (keep-by-default); a bullet from another document is checked with SAME_ASK2."""
    first, rest = parts(text)
    if not rest:
        return text
    if DENIAL.search(first) and asked_for(question):  # the also-lines are the only finding, and the denial already says the exact thing isn't stated: a
        return text  # bank line that never names the invoice was judged "not the same" and dropped (ux-10 bookkeeper); other denials are still trimmed
    doc = lambda n: sources.pages[n - 1][0] if 0 < n <= len(sources.pages) else None
    marks = lambda s: [int(n) for n in re.findall(r"\[(\d+)\]", s)]
    first_marks = set(marks(first))
    known = {doc(n) for n in first_marks if doc(n) is not None}
    head, *lines = rest.split("\n- ")
    kept, asked = [], 0
    for line in lines:
        ns = [n for n in marks(line) if doc(n) is not None]
        same_doc = bool(ns) and {doc(n) for n in ns} <= known
        if not ns or must_stay(question, first, line) or (same_doc and (not SAME_DOC or DENIAL.search(first) or set(ns) <= first_marks)) or asked >= SAME_MOST:
            kept.append(line)
            continue
        asked += 1
        given = [q for q in quotes if q[0] in ns]
        passage = evidence.pack(sources, given, question, 3000, WIDE) if given else line
        prompt = (SAME_DOC_ASK.format(
            before=f"Previous question: {before}\n" if before else "",
            question=question, first=re.sub(r"\s*\[\d+\]", "", first).strip(),
            name=sources.name(ns[0]), line=re.sub(r"\s*\[\d+\]", "", line).strip(), passage=passage)
            if same_doc else (SAME_ASK2 if SAME == 2 else SAME_ASK).format(
                before=f"Previous question: {before}\n" if before else "",
                question=question, first=re.sub(r"\s*\[\d+\]", "", first).strip(),
                name=sources.name(ns[0]), passage=passage))
        schema, key = (SAME_DOC_SCHEMA, "keep") if same_doc else (SAME_SCHEMA, "same")
        try:
            out = chat.ask([{"role": "user", "content": prompt}], schema=schema, max_tokens=20)
        except (ValueError, KeyError, OSError):
            kept.append(line)
            continue
        if not isinstance(out, dict) or out.get(key, True):  # no verdict: the line stays
            kept.append(line)
    return first + ("\n- ".join([head, *kept]) if kept else "")


STEPS = ("by_year", "own_line", "raw_cites", "restated", "worded", "grounded", "mend", "computed", "same_thing", "other_address", "side_by_side", "both_sides", "plain",
         "repeated", "intro_line", "same_page", "empty_also", "unmarked", "pictured", "corrected", "clock_time", "also_label", "unread_label", "street_label",
         "prose_label", "prose_label_lead", "unyeared", "told_apart", "no_amount", "located", "paged", "own_page", "matched", "elsewhere", "runs_on", "next_page",
         "uncited", "duty", "ended", "misdated", "two_values", "shown_first", "own_account", "stand_in", "pack_sizes", "scoped", "look_alike", "heeded", "checked",
         "someone_else", "something_else", "not_for", "flagged", "prune_clusters", "also_dated", "note_marks", "not_searched")


def skipped(names):
    """The steps named in PDFRAG_SKIP. A name that no step has stops the program, so that an experiment never runs with nothing left out."""
    out = {n.strip() for n in names.split(",")} - {""}
    if out - set(STEPS):
        raise ValueError(f"PDFRAG_SKIP: no step is called {', '.join(sorted(out - set(STEPS)))}. The steps: {', '.join(STEPS)}")
    return out


SKIP = skipped(os.environ.get("PDFRAG_SKIP", ""))


def step(steps, name, text, **changes):
    """The text after the changes that SKIP doesn't name, and (name, text) noted in steps when they changed it: which step after the writer made an answer what it is."""
    after = text
    for key, change in changes.items():
        if key not in SKIP:
            after = change(after)
    if after != text:
        steps.append((name, after))
    return after


CODE = re.compile(r"\b([A-Z]{1,4})-?\d{2,}\b", re.I)


def years_in(question):
    """The years that a question names: not the end of a model code (WF-2010, though Jan-2024 and mid-2024 are years), nor an amount (£2000, 2000 mL)."""
    others = [m.span() for m in CODE.finditer(question) if m[1].isupper() and m[1] != "FY"]
    others += [m.span() for amount in (DOSE, PIC_VALUE, re.compile(r"[£$€]\s?\d+")) for m in amount.finditer(question)]
    return [m[0] for m in YEAR.finditer(question) if not any(a <= m.start() and m.end() <= b for a, b in others)]


def names_year(year, text):
    """Whether the text says 2026, or 2025/26."""
    return bool(re.search(rf"(?<!\d){year}(?!\d)|(?<!\d){int(year) - 1}\s?[/–-]\s?{year[2:]}(?!\d)", text))


def asked_for(question):
    """The years and the codes (an invoice number, a part number) that a question names, with the code pattern that matched() uses."""
    years = years_in(question)
    return [*years, *(m[0] for m in CODE.finditer(question) if m[0][-4:] not in years)]


def unsaid(question, text):
    """The years and codes of the question that the text doesn't name (a code is compared without its hyphens, spaces and case)."""
    flat = lambda s: re.sub(r"[^0-9a-z]", "", s.casefold())  # noqa: E731
    return [w for w in asked_for(question) if flat(w) not in flat(text)]


def not_for(question, text, sources, quotes, whole=lambda n: ""):
    """An answer that names neither the year nor the code that was asked about says so first, unless the cited passages or whole(n), their documents from the first page to the last,
    name it (the period of insurance on page 1). For a code the whole document counts only when the cited passages name no other code of its kind: a bundle holds many invoices."""
    first, rest = parts(text)
    asked = [w for w in asked_for(question) if not re.fullmatch(r"fy-?\d+", w, re.I)]
    if DENIAL.search(first) or not asked or len(unsaid(question, first)) < len(asked_for(question)):
        return text
    marks = {int(n) for n in re.findall(r"\[(\d+)\]", first)}
    held = [t for n, t, _ in quotes if not marks or n in marks]
    marks = {n for n in marks if 1 <= n <= len(sources.pages)}
    held = " ".join([*held, *map(sources.name, marks), rest, first])
    missing = [w for w in asked if w in unsaid(question, held)]
    documents = " ".join(map(whole, marks)) if missing else ""
    def named(w):
        if YEAR.fullmatch(w):
            return names_year(w, held + " " + documents)
        return w not in unsaid(question, documents) and not re.search(rf"\b{re.match('[A-Z]+', w, re.I)[0]}-?\d{{2,}}\b", held, re.I)
    missing = [w for w in missing if not named(w)]
    if not missing:
        return text
    return f"Your documents don't say this for {' or '.join(missing)}. " + text


def page_text(sources, doc, number):
    row = sources.store.db.execute("SELECT p.text || ' ' || coalesce((SELECT group_concat(text, ' ') FROM passages WHERE doc = p.doc AND page = p.page"
                                   " AND kind = 'figure'), '') FROM pages p WHERE doc = ? AND page = ?", (doc, number)).fetchone()
    return row[0] if row else ""


ASKS_DATE = re.compile(r"\bwhen\b|\b(?:what|which)\s+(?:date|day|year|month)\b", re.I)
ASKS_NUMBER = re.compile(r"\bhow\s+(?:much|many|long|often|big|far|high|deep|old)\b", re.I)


def gives(question, new):
    bare = re.sub(r"\[\d+\]", " ", new)
    if ASKS_DATE.search(question):
        return bool(places.DAY_MONTH.search(bare) or set(YEAR.findall(bare)) - set(YEAR.findall(question)))
    return bool(set(NUMBER.findall(bare)) - set(NUMBER.findall(question)))


def restated(chat, question, text, sources, quotes, look=None, shown=None):
    """An answer whose first part says that the documents don't hold it, while passages close to the question were given: those passages alone are put to the model
    once more, with only the question whether one of them answers it. A denial that it keeps, or an answer that cites none of them, leaves the text as it was.
    (g12: 17 of the 78 answers at 5 or less denied what their own passages held.) look(close): [(source number, PNG)] of the pictures among them, shown as
    well when LOOK; the numbers of those shown are added to shown, since what the model reads in a picture stands in no text.
    A new sentence that leaves out a year or a code the question names keeps the denial (ux-10 tenant: "can the rent go up in 2027" was denied rightly, and
    "$0.00 for the remainder of the Term [1]" took its place and read as a no): a denial scoped to what no passage names is not the case this step is for.
    So is one of a question about a picture, a map or a drawing that the new answer reads in no picture: what the text says is not what the picture shows."""
    first, rest = parts(text)
    if NONE_FOUND.match(first) or not DENIAL.search(first) or not quotes:
        return text
    instead = any(re.search(r"\[\d+\]", s) and (not DENIAL.search(s) or BUT.search(s) or re.search(r"\binstead\b", s, re.I)) for s, _ in sentences(first))
    if instead and not (ASKS_DATE.search(question) or ASKS_NUMBER.search(question)):
        return text
    close = [q for q in quotes if not sources.old.get(sources.pages[q[0] - 1][0], (0, False))[1]]
    more = [q for q in close[CLOSEST:] if q[2] == "picture"][:MORE_PICTURES] if OF_PICTURE.search(question) else []
    close = sorted(close[:CLOSEST] + more, key=lambda q: q[2] != "picture") if more else close[:CLOSEST]  # pictures first, so that the room doesn't cut them off
    given = evidence.pack(sources, close, question, 12000, WIDE)
    pictures = look(close) if look and LOOK and getattr(chat, "sees", False) else []
    ask = RESTATE.format(question=question, text=given) + (LOOKED if pictures else "")
    content = [x for n, png in pictures for x in ({"type": "text", "text": f"The picture on page [{n}], {sources.name(n)}:"},
                                                     {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}})]
    try:
        out = chat.ask([{"role": "user", "content": content + [{"type": "text", "text": ask}] if content else ask}], schema=RESTATED, max_tokens=300)
    except (ValueError, KeyError, OSError):
        return text
    new = cites.plain((out.get("answer") or "").strip())  # "[1, 2]" becomes "[1][2]" (ux-10 bookkeeper: a right answer with a grouped marker was thrown away)
    marked = {int(n) for g in re.findall(r"\[(\d+(?:\s*,\s*\d+)*)\]", new) for n in re.findall(r"\d+", g)}
    if not out.get("answered") or DENIAL.search(new) or not marked & {n for n, _, _ in close} or unsaid(question, new):
        return text
    if instead and not gives(question, new):
        return text
    if years := years_in(question):
        named = " ".join(page_text(sources, *sources.pages[n - 1]) + " " + sources.name(n) for n in marked if 1 <= n <= len(sources.pages))
        if any(y not in named for y in years):
            return text
    if OF_PICTURE.search(question) and not marked & {n for n, t, kind in close if kind in ("picture", "figure") and of_kind(question, t)}:
        return text  # ux-11 historian: "what's the mill labelled as on the plat map", denied rightly; a newspaper headline [1] named a mill and took its place
    if shown is not None:
        shown.extend(n for n, _ in pictures)
    return new + rest


MEASURED = re.compile(r"([£$€])?\s?\d+(?:[.,]\d+)*\s?(%|°?[^\W\d_]+)?")


SEEN = re.compile(r"read from the picture|\b(?:figure|diagram|picture|photo(?:graph)?|chart|drawing|illustration)\b(?:\s+\d+)?\s+shows?\b", re.I)


def adds(line, first, question):
    """Whether an also-line from a page that the direct answer cites says something for the question that the answer lacks. A new number does when the line speaks of what is
    asked at least as much as the answer does (the excess for escape of water), or gives another value of the same thing (a day rate of £380 beside one of £320); so does a new condition or limit
    on what is asked in mostly new words. A second value of something else on the page doesn't (the rotor's thickness under the pad's), nor one of another year than the asked
    one, nor what a picture seems to show beside a number that the text gives."""
    bare = lambda t: re.sub(r"(?<=\d),(?=\d{3})", "", places.CITE_DATE.sub(" ", re.sub(r"\[\d+\]|\bpages?\s+\d+", " ", t)))
    said, first = bare(line), bare(first)
    years = set(YEAR.findall(said))
    if NUMBER.search(first) and (SEEN.search(line) or years and years_in(question) and not years & set(years_in(question))):
        return False
    asked = {w[:5] for w in words(question) if w not in STOP and len(w) > 3}
    told = {w[:5] for w in words(first)}
    its = {w[:5] for w in words(said) if w not in STOP}
    new, about = its - told - asked, its & asked
    has = lambda t, short: any(w.startswith(short) for w in words(t))
    lacks = any(has(first, w) and not has(said, w) for w in words(question) if w not in STOP and len(w) == 3)
    if any(NUMBER.search(w) and not YEAR.fullmatch(w) for w in new):
        kinds = lambda t: {(m[1] or m[2]).casefold() for m in MEASURED.finditer(t) if m[1] or m[2]}
        if about and (not NUMBER.search(first) or not about < told & asked and not lacks) or kinds(said) & kinds(first) and len({w for w in its & told - asked if not NUMBER.search(w)}) > 1:
            return True
    limits = lambda t: {m[0].casefold() for m in CONCRETE.finditer(t) if not NUMBER.search(m[0])}
    return len(about) > 1 and len(new) * 2 > len(its) and bool(limits(said) - limits(first))


def repeated(text, question=""):
    """Also-lines that cite only pages the direct answer cites already mostly say nothing new: those that add nothing go (ux-2: tenant's list repeated its [1]). Under a denial they are the finding and stay."""
    first, rest = parts(text)
    have = set(re.findall(r"\[(\d+)\]", first))
    if not rest or not have or DENIAL.search(first):
        return text
    head, *lines = rest.split("\n")
    kept = []
    for l in lines:
        marks = set(re.findall(r"\[(\d+)\]", l))
        if marks and marks <= have:
            said = LINE_NAME.sub(" ", l)
            if said == l:
                said = re.sub(r"^\s*[-*•]?\s*(?:[\"“][^\"”\n]{2,200}[\"”]|[^:\n]{2,120}?\))\s*(?:\([^)]*\))?[^:\n]{0,30}:", " ", l)
            if not adds(said, first, question):
                continue
        kept.append(l)
    return first + "\n".join([head, *kept]) if len(kept) != len(lines) else text


ONE_DATE = r"\d{1,2} (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]* \d{4}"
NUMBER_DATES = re.compile(rf"(?<!\d)(\d{{6,}})(\s*)\(({ONE_DATE}(?:(?:, and |, | and ){ONE_DATE})+)\)")


def misdated(text, sources):
    first, rest = parts(text)
    cited = [n for n in dict.fromkeys(int(n) for n in re.findall(r"\[(\d+)\]", first)) if 1 <= n <= len(sources.pages)]
    found = list(NUMBER_DATES.finditer(first))
    if len({m[1] for m in found}) < 2:
        return text
    beside = []
    for doc in {sources.pages[n - 1][0] for n in cited}:
        said = dict(sources.store.db.execute("SELECT page, text FROM pages WHERE doc = ?", (doc,)))
        beside += [(when, said[p][max(0, end - 400):end + 200]) for p, end, when in sources.issued(doc)]
    numbers = {m[1] for m in found}
    def right(m):
        dates = re.findall(ONE_DATE, m[3])
        def wrong(d):
            on = [said for dated, said in beside if len(dated) == 10 and _agrees(WRITTEN_DATE.search(d), dated)]
            return bool(on) and not any(m[1] in said for said in on) and any(other in said for said in on for other in numbers - {m[1]})
        kept = [d for d in dates if not wrong(d)]
        return m[0] if len(kept) == len(dates) or not kept else f"{m[1]}{m[2]}({', '.join(kept)})"
    return NUMBER_DATES.sub(right, first) + rest


DOSE = re.compile(r"(?<![\w.,])(\d+(?:[.,]\d+)?)\s?(mL|ml|mg|µg|mcg|g|kg|L|min(?:utes)?|h(?:ours)?|°C|%|mm|cm|m|days|weeks|months)(?![\w%])")


def two_things(question, halves, marks, sources):
    """Whether the halves of a sentence speak of two things: the question names both (pet and car insurance), or each half opens with a word that its own page has and the other's lacks
    (the loaf, the scones). The titles of the documents alone don't tell two things apart: a formulary and a guideline can differ on one dose."""
    its = lambda t: {stem(w) for w in words(t) if w not in STOP and not NUMBER.search(w)}
    title = lambda n: its(sources.store.db.execute("SELECT title FROM docs WHERE id = ?", (sources.pages[n - 1][0],)).fetchone()[0])
    titles = [title(m[0]) for m in marks]
    opens = [its(re.split(r"\d", re.sub(r"\[\d+\]", " ", h))[0]) for h in halves]
    pages = [set().union(*(its(page_text(sources, *sources.pages[n - 1])) for n in m)) for m in marks]
    asked = its(question)
    return (all(asked & ((opens[k] | titles[k]) - (opens[1 - k] | titles[1 - k])) for k in (0, 1))
            or all((opens[k] & pages[k]) - pages[1 - k] - titles[k] for k in (0, 1)))


def two_values(question, text, sources):
    first, rest = parts(text)
    if DENIAL.search(first) or COMPARE.search(question) or re.search(r"\b(?:differ|conflict|disagree|contradict)", first, re.I):
        return text
    for s, _ in sentences(first):
        halves = re.split(r",?\s+(?:while|whereas|but|or)\s+(?=[^\[\]]*\[\d+\])", s)
        if len(halves) != 2:
            continue
        marks = [[int(n) for n in re.findall(r"\[(\d+)\]", h)] for h in halves]
        if not all(marks) or not all(1 <= n <= len(sources.pages) for m in marks for n in m) or {sources.pages[n - 1][0] for n in marks[0]} & {sources.pages[n - 1][0] for n in marks[1]}:
            continue
        if two_things(question, halves, marks, sources):
            continue
        sides = []
        for h in halves:
            bare = re.sub(r"\[\d+\]|\([^()]*\)", " ", h)
            sides.append([(m[1], m[2], {w for w in re.findall(r"[a-z]{3,}|\d+\.\d+%?", bare[m.end():m.end() + 40].lower()) if w not in STOP}) for m in DOSE.finditer(bare)])
        for a, unit, near in sides[0]:
            for b, other, by in sides[1]:
                if unit == other and a != b and len(near & by) >= 2 and not any(x[:2] == (b, unit) for x in sides[0]) and not any(x[:2] == (a, unit) for x in sides[1]):
                    names = [re.sub(r", page \d+.*$", "", sources.name(m[0])) for m in marks]
                    return with_more(first, [f"Your documents differ on this: {names[0]} gives {a} {unit} [{marks[0][0]}], {names[1]} gives {b} {unit} [{marks[1][0]}].", "Check which one applies to you."]) + rest
    return text


LINE_NAME = re.compile(r"^\s*[-*•]\s*(?:[\"“][^\"”\n]{2,200}[\"”]\s*(?:\([^)]*\))?|[^\n]{2,200}?\([^()\n]*\d{4}\))\s*:\s*")


def same_page(text):
    first, rest = parts(text)
    have = set(re.findall(r"\[(\d+)\]", first))
    if not rest or not have or DENIAL.search(first):
        return text
    head, *lines = rest.split("\n")
    own = [l for l in lines if (marks := set(re.findall(r"\[(\d+)\]", l))) and marks <= have and LINE_NAME.match(l)]
    if not own:
        return text
    said = [LINE_NAME.sub("", l).strip() for l in own]
    said = [s[0].upper() + s[1:] + ("" if re.search(r"[.!?]\W*$", s) else ".") for s in said if s]
    kept = [l for l in lines if l not in own]
    first = with_more(first, said)
    return first + "\n".join([head, *kept]) if any(re.search(r"\[\d+\]", l) for l in kept) else first


MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
WRITTEN_DATE = re.compile(r"\b(?:(\d{1,2})\s+)?(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(?:(\d{1,2}),\s+)?(\d{4})\b|\b(\d{4})-(\d\d)(?:-(\d\d))?\b")


def _agrees(m, dated):
    """Whether a date as written (a WRITTEN_DATE match) can be the ISO date dated: each part that is written is the same."""
    if m[5]:
        y, mo, d = m[5], int(m[6]), m[7] and int(m[7])
    else:
        y, mo, d = m[4], MONTHS.index(m[2]) + 1, (m[1] or m[3]) and int(m[1] or m[3])
    have = (dated or "").split("-")
    try:
        return have[0] == y and (len(have) < 2 or int(have[1]) == mo) and (not d or len(have) < 3 or int(have[2]) == d)
    except ValueError:
        return True


def note_marks(text):
    """An answer without the raised marks of a table's or a page's notes, which stand apart from their number ("410 ¹ thousand tonnes"): the note is not in the answer. A power (10⁶) stays."""
    return re.sub(r"(?<=\d) [⁰¹²³⁴⁵⁶⁷⁸⁹]+(?:,\s?[⁰¹²³⁴⁵⁶⁷⁸⁹]+)*(?=[\s.,;:)]|$)", "", text)


def also_dated(text, citations, own):
    """An also-line names its document with a date that the part it cites doesn't have (ux-8 bookkeeper: "10 Jan 2025" for a page of the invoice
    bundle dated 15 Feb 2024, which the list of sources shows): the date becomes the cited part's, or goes when the line cites parts of several dates.
    Only for a cited part's own date (the citation's date is not the document's own, own(doc)), and only in the name before the colon; titles stay."""
    first, rest = parts(text)
    if not rest:
        return text
    head, *lines = rest.split("\n")
    out = []
    for line in lines:
        cs = [citations[n] for n in map(int, re.findall(r"\[(\d+)\]", line)) if n in citations]
        name = re.match(r"\s*(?:[-*•]\s*)?(.*?\)):\s", line) or re.match(r"\s*(?:[-*•]\s*)?(.*?):\s", line)  # "Plot 14: Garden Calendar" (20 Jan 2024): ...
        dates = {c.get("dated") or "" for c in cs}
        if not name or not cs or "" in dates or any(c["dated"] == own(c["doc"]) or not re.fullmatch(r"\d{4}(?:-\d\d){0,2}", c["dated"]) for c in cs):
            out.append(line)
            continue
        said = name[1]
        tail = re.search(r"\(([^()]*)\)\s*$", said)  # only the date the name ends with: a title can hold dates ("statements, January–December 2024")
        for m in reversed(list(WRITTEN_DATE.finditer(said, tail.start(1) if tail else len(said)))):
            if not any(_agrees(m, d) for d in dates):
                said = said[:m.start()] + (day(next(iter(dates))) if len(dates) == 1 else "") + said[m.end():]
        if said != name[1]:
            said = re.sub(r"\s*\(\s*\)", "", re.sub(r"\(\s*[,;]\s*", "(", re.sub(r"\s*[,;]\s*\)", ")", said)))
            line = line[:name.start(1)] + said + line[name.end(1):]
        out.append(line)
    return first + "\n".join([head, *out])


CONCRETE = re.compile(r"\d|\b(?:if|unless|except|excluding|only|but|when|whenever|after|before|until|not|no|never|none|must|cannot|can't|at least|at most|"
                      r"up to|within|per|instead|however|although|provided|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|twenty|hundred|"
                      r"thousand|half|twice|Jan\w*|Feb\w*|Mar|March|Apr\w*|May|June?|July?|Aug\w*|Sep\w*|Oct\w*|Nov\w*|Dec\w*)\b", re.I)

GENERIC = re.compile(r"\s*(?:(?:notes|says|states|explains|adds) that\s+)?(?:each|every|all|any|most)\b", re.I)  # a rule for the whole class, said of no one item


def intro_line(text, doc_of):
    """An also-line from a document the direct answer already cites, that speaks of each or every item of a kind and gives no number, date, condition
    or exception, is its introduction (ux-8:
    "Each trading zone follows its own daily timetable", "Every gauge shows this swell and shrink" under the zone's hours or the gauge's reading):
    it goes when the direct answer states a figure from that document. doc_of(n): the document of source n."""
    first, rest = parts(text)
    if not rest:
        return text
    stated = {doc_of(int(n)) for s, _ in sentences(first) if re.search(r"\d", re.sub(r"\[\d+\]", "", s)) for n in re.findall(r"\[(\d+)\]", s)} - {None}
    head, *lines = rest.split("\n")
    def bare(line):
        ns = re.findall(r"\[(\d+)\]", line)
        said = re.sub(r"\[\d+\]", "", line.split("):", 1)[1] if "):" in line else line.split(":", 1)[-1])
        return (ns and {doc_of(int(n)) for n in ns} <= stated and GENERIC.match(said) and not CONCRETE.search(said)
                and not re.search(r"[=$]|\b(?:without|even|differs?|instead|unlike)\b", said, re.I))
    kept = [l for l in lines if not bare(l)]
    if len(kept) == len(lines):
        return text
    rest = "\n".join([head, *kept])
    return first.rstrip() if re.fullmatch(r"\W*also in (?:your|the) documents\W*", rest, re.I) else first + rest  # no line left: no heading either


KIN = {"mr", "mrs", "ms", "miss", "dr", "sir", "lady", "lord", "captain", "capt", "master", "mistress", "mother", "father", "brother", "sister", "aunt", "uncle",
       "old", "young", "saint", "st", "the", "of", "and", "where", "who", "what", "when", "why", "how", "which", "does", "did", "is", "was", "are",
       "my", "our", "your", "his", "her", "their", "its", "this", "that", "these", "those", "a", "an", "any", "some", "each", "every", "all", "no", "can",
       "should", "will", "would", "could", "may", "might", "must", "i", "we", "you", "he", "she", "it", "they"}


def someone_else(question, text, passages):
    """The question names a person by two names and the direct answer is about another person of the same surname or first name, and never names the
    one asked about (ttrpg-29: "where does mags grell live" was answered with where Tobiah Grell lives): it becomes a denial, as a withheld fact is better
    than a wrong one. Only where the passages show all three words as names of people: capitalized after a word in lower case, never in lower case, never a
    pronoun, a title or a question word. A word that stands before other names too is an office (Councillor Hayes, Councillor Okoro), and a surname also
    stands alone (Day and Street don't): in doubt the answer stays, since it says itself whom it is about."""
    first, _ = parts(text)
    if DENIAL.search(first):
        return text
    said = " ".join(passages)
    def name(w):
        return (w.lower() not in KIN and len(w) > 1 and re.search(rf"\b[a-z][\w'-]*[,;]?\s+{w[:1].upper()}{re.escape(w[1:].lower())}\b", said)
                and not re.search(rf"\b{re.escape(w.lower())}\b", said))  # capitalized after a word in lower case: not only at a sentence's start or in a heading
    words = re.findall(r"[A-Za-z][\w'-]*", question)
    for a, b in zip(words, words[1:]):
        if not (name(a) and name(b)) or re.search(rf"\b{re.escape(a)}\b", first, re.I):
            continue
        for m in re.finditer(rf"\b([A-Z][a-z]+)\s+{re.escape(b.capitalize())}\b", first):
            if m[1].lower() != b.lower() and name(m[1]) and not re.search(rf"\b{m[1]} (?!{re.escape(b.capitalize())}\b)[A-Z][a-z]", said):
                return f"Your documents don't say this for {a.capitalize()} {b.capitalize()}: what was found is about {m[0]}, another person."
    return text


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
    pieces = re.split(r"(?<=[.!?\]])(\s+)(?=[A-Z])", first.strip())
    said, gaps = pieces[::2], [*pieces[1::2], ""]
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
            shared = {w.rstrip("s") for w in set.intersection(*(kind(x) for x in titles.values()))}
            if own and not (own & kind(s) and shared & {w.rstrip("s") for w in kind(s)}):  # the sentence doesn't name it yet ("commercial repairs" is no lease: ux-7 tenant)
                short = re.split(r"\s+[—–:(]\s*", t)[0] if len(t) > 60 else t
                s = re.sub(r"(\s*(?:\[\d+\])+)([.!?]?)$", lambda m: f" (\"{short}\"){m[1]}{m[2]}", s, count=1) if re.search(r"\[\d+\][.!?]?$", s) else s
        out.append(s)
    return "".join(s + gap for s, gap in zip(out, gaps)) + ("\n\n" + rest.lstrip() if rest else "")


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


HEED = 1
HEED_WORDS = re.compile(r"\b(?:single[- ]use|must|do not|never|not (?:be )?re-?used|replaced?|discard(?:ed)?)\b", re.I)


def heeded(text, shown):
    first, rest = parts(text)
    said = [x for x in re.split(r"(?<=[.!?])\s+", first.strip()) if x]
    marks = [int(n) for n in re.findall(r"\[(\d+)\]", first)]
    if not marks or len(said) > 2 or DENIAL.search(first) or marks[0] not in shown:
        return text
    n = marks[0]
    values = {v for v in re.findall(r"\d+(?:[.,]\d+)?", re.sub(r"\[\d+\]", " ", first)) if len(v) > 1}
    if not values:
        return text
    passage = re.sub(r"^\s*\"[^\n]*\n", "", shown[n]).strip()
    flat = lambda t: re.sub(r"[^\w%.,/-]+", " ", t.casefold()).split()
    have = set(flat(first))
    topic = {w for w in have if re.fullmatch(r"[^\W\d_]{4,}", w)}
    sentences = re.split(r"(?<=[.!?])\s+", " ".join(passage.split()))
    held = [any(re.search(rf"(?<![\d.,]){re.escape(v)}(?![\d])", s) for v in values) for s in sentences]
    for i, sentence in enumerate(sentences):
        if not held[i] and not (i and held[i - 1] and len(topic & set(flat(sentence))) >= 2):
            continue
        for clause in re.split(r";\s+|,\s+(?:and|but)\s+", re.sub(r"^(?:in addition|also|additionally|furthermore|moreover),\s+", "", sentence, flags=re.I)):
            ws = flat(clause)
            if any(v in clause for v in values) or not HEED_WORDS.search(clause) or not 3 <= len(ws) <= 30:
                continue
            if sum(w in have for w in ws) >= 0.6 * len(ws):
                return text
            add = clause.strip().strip(" .;,")
            return first.rstrip() + f" {add[0].upper() + add[1:]} [{n}]." + ("\n\n" + rest.lstrip() if rest.strip() else "")
    return text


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


COMPUTED_ASK = """An answer about the user's documents gives {numbers}, which no document states: it was worked out, and may be wrong.

The question: {question}
The answer: {first}

Write the answer again without {numbers} and without any other calculation: give the values that the documents state, each with what it stands for and its [n] as
above, and say that the documents don't give the result itself."""
COMPUTED_SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"], "additionalProperties": False}


def computed(chat, question, text, known):
    """A number in the first part that stands nowhere in what the model was given was calculated (g39: a deduction of 2,274 that is really 2,226; the rules forbid
    it, the writer does it in one or two answers of 352). The first part is written again without it; if that fails, the answer says where the number comes from."""
    first, rest = parts(text)
    have = figures(known)
    new = lambda t: [n for n in unread(re.sub(r"\[\d+\]", " ", t), have) if len(figure(n)) > 1]  # noqa: E731
    made = new(first)
    if not made or DENIAL.search(first):
        return text
    names = " and ".join(made)
    try:
        out = chat.ask([{"role": "user", "content": COMPUTED_ASK.format(numbers=names, question=question, first=first.strip())}], schema=COMPUTED_SCHEMA, max_tokens=300)
        again = cites.plain(out["answer"].strip())
    except (ValueError, KeyError, OSError, AttributeError, TypeError):
        again = ""
    marks = lambda t: set(re.findall(r"\[\d+\]", t))  # noqa: E731
    if again and not new(again) and marks(again) and marks(again) <= marks(first):
        return again + ("\n\n" + rest.lstrip() if rest else "")
    return f"{first.rstrip()} The app worked out {names} itself; your documents don't give it." + ("\n\n" + rest.lstrip() if rest else "")


PACK = re.compile(r"(?:\b1\s+)?\b(?:(\d+(?:\.\d+)?)\s?(mg|g|kg|ml|l|oz|lb)\b\s+(?:[a-z]+\s+)?(sachet|tube|vial|bottle|ampoule|packet|pack|tin|jar|carton|bag)s?\b"
                  r"|(sachet|tube|vial|bottle|ampoule|packet|pack|tin|jar|carton|bag)s?\s+\((\d+(?:\.\d+)?)\s?(mg|g|kg|ml|l|oz|lb)\))", re.I)
PACK_DIFFER = re.compile(r"\b(?:differ\w*|conflict\w*|disagree\w*|whereas|two sizes|both sizes|sizes)\b", re.I)


def pack_sizes(text, quotes=()):
    """One product's pack given with two sizes ("a 15 g foil sachet [2]", "HalVERine 25 g sachets [3]") without a word that they differ: said at the end
    (ux-8 nurse). Only the pack of a thing that both sentences name with the same capitalised word; fires on no answer of three runs of 352."""
    if PACK_DIFFER.search(text):
        return text
    seen = {}
    for s, _ in sentences(text):
        s = re.sub(r"^.*?\([^()]*\d{4}\):", "", s, count=1, flags=re.S)  # the document's name and date before what it says
        marks, names = "".join(re.findall(r"\[\d+\]", s)), {w.lower() for w in re.findall(r"\b[A-Z][A-Za-z]{4,}\b", s)}
        for m in PACK.finditer(s) if marks else ():
            size, unit, pack = (m[1], m[2], m[3]) if m[1] else (m[5], m[6], m[4])
            for other, name, its in seen.get((unit.lower(), pack.lower()), []):
                if float(other) != float(size) and (same := names & name) and its != marks:
                    thing = next(w for w in re.findall(r"\b[A-Z][A-Za-z]{4,}\b", text) if w.lower() in same)
                    return (f"{text.rstrip()}\n\nThe sizes differ: your documents give the {thing} {pack.lower()} as {other} {unit} {its} and as {size} {unit} {marks}."
                            + marked_size(text, quotes, pack.lower(), {float(other), float(size)}))
            seen.setdefault((unit.lower(), pack.lower()), []).append((size, names, marks))
    return text


def sought(question):
    asked = " ".join(question.split()).rstrip("?!. ")
    m = re.fullmatch(r"what(?:'s|’s| is| are| was| were)\s+((?:an?|the)\s+[^,;?]{3,60})", asked, re.I)
    if m:
        verb = re.search(r"\b(are|was|were)\b", asked[:9], re.I)
        return f"what {m[1]} {verb[1].lower() if verb else 'is'}"
    return f"an answer to “{asked if len(asked) <= 120 else asked[:117].rstrip() + '…'}”"


def marked_size(text, quotes, pack, sizes):
    first, _ = parts(text)
    for n in dict.fromkeys(int(x) for x in re.findall(r"\[(\d+)\]", first)):
        labels = [label for at, shown, kind in quotes if at == n and kind == "picture" for label in PRINTED.findall(shown)]
        found = {label: {float(x) for x in re.findall(r"(?<![\d.])\d+(?:\.\d+)?(?![\d.])", label)} & sizes for label in labels}
        if len(set().union(*found.values())) == 1:
            label = next(label for label, held in found.items() if held)
            return f" The {pack} in the picture is marked \"{label}\" [{n}]."
    return ""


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
        word = next((w for w in re.findall(r"[A-Za-z]{5,}", question) if w.lower().rstrip("s") in named), sorted(named)[0])
        role = re.compile(r"\b(?:the|this|that)\s+(?:\d{4}\s+)?(?:" + "|".join(map(re.escape, sorted(named))) + r")s?(?:\s+(?:study|paper|report|trial|article))?\b", re.I)
        def named(s, t):
            """The role becomes the cited title; where the sentence names that document already ("The replication in "In situ ..." (5 Nov 2018) found",
            ux-9 researcher: the title stood twice), the role and its "in" go, and another mention of the role is "that document"."""
            if f'"{t}"' not in s:
                return role.sub(lambda _: f'"{t}"', s)
            s = re.sub(role.pattern + r"\s+(?:in|from|of|by)\s+(?=" + re.escape(f'"{t}"') + ")", "", s, flags=re.I)
            s = role.sub("that document", s)
            return s[:1].upper() + s[1:]
        said = []
        for s in re.split(r"(?<=[.!?\]])\s+(?=[A-Z\"“])", first.strip()):
            m = re.search(r"\[(\d+)\]", s)
            said.append(named(s, title(int(m[1]))) if m and 1 <= int(m[1]) <= len(sources.pages) else s)
        lead = f"You left the {word.lower()} out of answers, so this answer can't give its findings."
        return f"{lead}" + (f"\n\nYour other documents say:\n{' '.join(said)}" if cited and not DENIAL.search(first) else "") + ("\n\n" + rest.lstrip() if rest else "")
    return text


BUT_SHOWS = re.compile(r"\W*(The|Your|These) documents do(?: not|n't) [^.\n]{5,250}?,? but (?:(?:they|the documents) (?!do\b|don't\b)|(?=(?:a|an|one|the|this)\s)(?!the documents\b)(?P<that>))([a-z]+ [^\n]*?\[\d+\](?:\[\d+\])*\.?)(?=\s|$)", re.I)


def matched(text, sources, pages, question):
    """A payment found by the invoice's firm and amount, on a bank line that doesn't name the invoice, is the probable one, and the answer says so (ux-5
    bookkeeper: "F-2291 was paid on 14 March" stood as a fact; the prompt asks for it and the writer left it out)."""
    first, rest = parts(text)
    code = re.search(r"\b[A-Z]{1,4}-?\d{2,}\b", question, re.I)
    cited = {sources.pages[int(n) - 1] for n in re.findall(r"\[(\d+)\]", first) if 1 <= int(n) <= len(sources.pages)} & pages
    shows = BUT_SHOWS.match(first) if cited and code else None
    if shows:  # "do not state the date F-2291 was paid, but they show a payment of 2,580.00 ... on 14 Mar [1]": the payment leads (ux-6 bookkeeper stopped at the denial)
        first = f"{shows[1]} documents {'show that ' if shows['that'] is not None else ''}{shows[3].rstrip('.')}.{first[shows.end():]}"  # ux-9: "but a payment of ... was made"
    if not cited or not code or DENIAL.search(first) or re.search(r"probabl|likely|(?:n't|not) (?:name|mention|give|show|state)", first, re.I):
        return text
    flat = lambda s: re.sub(r"[^0-9a-z]", "", s.casefold())  # noqa: E731
    if any(flat(code[0]) in flat(sources.store.db.execute("SELECT text FROM pages WHERE doc = ? AND page = ?", p).fetchone()[0]) for p in cited):
        return text
    bank = [n for n in dict.fromkeys(re.findall(r"\[(\d+)\]", first)) if 1 <= int(n) <= len(sources.pages) and sources.pages[int(n) - 1] in pages]
    names = lambda n: flat(code[0]) in flat((sources.store.db.execute("SELECT text FROM pages WHERE doc = ? AND page = ?", sources.pages[int(n) - 1]).fetchone() or ("",))[0])  # noqa: E731
    invs = [n for n in dict.fromkeys(re.findall(r"\[(\d+)\]", text)) if n not in bank and 1 <= int(n) <= len(sources.pages) and names(n)]
    invs = invs or [str(n) for n in range(1, len(sources.pages) + 1) if str(n) not in bank and names(n)]  # ux-9: the invoice was a source the answer didn't cite
    marks = "".join(f"[{n}]" for n in bank + invs[:1])
    lead = re.sub(r"^(The|A|An|It|This|That|These|There)\b", lambda m: m[1].lower(), first.strip())  # ux-11 bookkeeper: the doubt came after the claim; it leads
    return f"Probably: {lead} The bank line has the same firm and amount but doesn't name {code[0].upper()} {marks}." + ("\n\n" + rest.lstrip() if rest else "")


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


RAW_BRACKET = re.compile(r"[ \t]*\[([^\[\]\n]{3,400})\](?!\()")
RAW_QUOTED = re.compile(r"\s*[\"\u201c](.{2,200}?)[\"\u201d]\s*(?:\(([^()]{1,40})\))?\s*(?:,\s*(?:(?:pages?|pp?\.)\s*)?(\d+)(?:\s*(?:-|\u2013|to|and)\s*\d+)?)?\s*", re.S)
RAW_BARE = re.compile(r"\s*([^\"\u201c\u201d,;()]{2,200}?)\s*(?:\(([^()]{1,40})\))?\s*,\s*(?:(?:pages?|pp?\.)\s*)?(\d+)(?:\s*(?:-|\u2013|to|and)\s*\d+)?\s*")


def raw_cites(text, sources):
    text = re.sub(r"\[(\d+),\s*(?:\d{1,2}\s+)?[A-Z][a-z]{2,8}\s+\d{4}\]", lambda m: f"[{m[1]}]" if 1 <= int(m[1]) <= len(sources.pages) else m[0], text)
    docs = sources.store.db.execute("SELECT id, title, coalesce(dated, '') FROM docs").fetchall()
    flat = lambda t: re.sub(r"\s+", " ", t.replace("\u2019", "'").casefold()).strip(" .")
    titles = {d: flat(t) for d, t, _ in docs}
    dated = {d: flat(day(w)) if w else "" for d, _, w in docs}
    used = {int(n) for n in re.findall(r"\[(\d+)\]", text)}

    def named(raw):
        cut = raw.rstrip().endswith(("...", "\u2026"))
        raw = flat(re.sub(r"(?:\.\.\.|\u2026)\s*$", "", raw))
        return {d for d, t in titles.items() if raw and (t == raw or (cut or len(raw) >= 12) and t.startswith(raw))}

    def marker(of, when, page):
        ns = [n for n in range(1, len(sources.pages) + 1) if sources.pages[n - 1][0] in of]
        if when and (same := [n for n in ns if dated[sources.pages[n - 1][0]] == flat(when)]):
            ns = same
        if not ns:
            return None
        far = lambda n: abs(sources.pages[n - 1][1] - int(page)) if page else 0
        return min(ns, key=lambda n: (far(n), n not in used, n))

    def put(m):
        out = []
        for item in m[1].split(";"):
            if q := RAW_QUOTED.fullmatch(item):
                n = marker(named(q[1]), q[2], q[3])
                if n is None and not (q[2] or q[3]):
                    return m[0]
            elif (q := RAW_BARE.fullmatch(item)) and (of := named(q[1])):
                n = marker(of, q[2], q[3])
            else:
                return m[0]
            if n is not None:
                out.append(n)
        return (" " + "".join(f"[{n}]" for n in dict.fromkeys(out))) if out else ""
    return RAW_BRACKET.sub(put, text)


NUMBERED = re.compile(r"\d|\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty|forty|fifty|sixty|ninety|hundred|thousand|half|"
                      r"quarter|once|twice|daily|weekly|monthly|yearly|annually|no|none|never|not|n't)\b", re.I)
AMOUNT_ASK = """The question: {question}

A page of the user's documents:
{page}

Does this page give a number, a length of time or an amount for exactly what is asked? If so, copy the words that give it exactly, at most 15 words, into "amount". If it gives none for exactly that, leave "amount" empty."""
AMOUNT_SCHEMA = {"type": "object", "properties": {"amount": {"type": "string"}}, "required": ["amount"], "additionalProperties": False}


def no_amount(chat, question, text, sources):
    """Asked how much or how long, and the first sentence gives words instead ("on the notice required by law"): where its page gives no number either, the
    answer says that first (ux-6 and ux-7 tenant). As a rule for the writer this cost other answers (g35: a list of values was left out for "how many")."""
    first, _ = parts(text)
    said = [s for s, _ in sentences(first)]
    n = next((int(n) for n in re.findall(r"\[(\d+)\]", said[0]) if 1 <= int(n) <= len(sources.pages)), 0) if said else 0
    if not n or not HOW_MUCH.search(question) or DENIAL.search(first) or NUMBERED.search(re.sub(r"\[\d+\]", "", said[0])):
        return text
    row = sources.store.db.execute("SELECT text FROM pages WHERE doc = ? AND page = ?", sources.pages[n - 1]).fetchone()
    try:
        out = chat.ask([{"role": "user", "content": AMOUNT_ASK.format(question=question, page=(row[0] if row else "")[:9000])}], schema=AMOUNT_SCHEMA, max_tokens=80)
        found = out["amount"].strip()
    except (ValueError, KeyError, OSError, AttributeError, TypeError):
        return text
    if NUMBERED.search(found):  # "on the notice required by law", copied as the amount, is none (ux-8 tenant, legal-27)
        return text
    if not row:
        return text
    return f"No number is given for this in {re.sub(r' - (?:still in force|OLD EDITION).*', '', sources.name(n))} [{n}]. {text.lstrip()}"


KINDS_OF_PICTURE = (r"\b(?:maps?|plats?|plans?|surveys?)\b", r"\bphoto\w*|\bphotograph\w*", r"\bposters?\b", r"\b(?:drawings?|sketch\w*|illustrations?)\b",
                    r"\b(?:diagrams?|flowcharts?|charts?)\b")


NAMED_KINDS = r"\b(?:maps?|plats?|plans?|surveys?|posters?|diagrams?|flowcharts?|charts?|graphs?|newspapers?|clippings?|tables?|forms?)\b"


def of_kind(question, description):
    asked = [k for k in KINDS_OF_PICTURE if re.search(k, question, re.I)]
    if not asked or any(re.search(k, description, re.I) for k in asked):
        return True
    return all(k in (KINDS_OF_PICTURE[1], KINDS_OF_PICTURE[3]) for k in asked) and not re.search(NAMED_KINDS, description, re.I)


def from_picture(again, text, pics):
    """What a map or picture is labelled is not answered from prose: a denial tried again gives way only to an answer that cites a picture ("formerly
    called Mill No. 2" became the label on the map: ux-7 historian, g38)."""
    return again if {int(n) for n in re.findall(r"\[(\d+)\]", parts(again)[0])} & pics else text


def unread_label(text, pics, question=""):
    """Asked what a map or picture is labelled, the answer finds no label and goes on to prose as if it were another map (ux-7 historian, a blocker): it
    stops at what it did not find, and says why that can be."""
    first, rest = parts(text)
    but = BUT.search(first) if DENIAL.search(first) else None
    cited = {int(n) for n in re.findall(r"\[(\d+)\]", first[but.start():])} if but else set()
    if not cited - pics:
        return text
    found_not = re.sub(r"\s*\[\d+\]", "", first[:but.start()]).rstrip(" ,;.")
    if (asked := LABELLED.search(question)) and pics:
        found_not = f"The app found no label for the {asked[1]} on the picture itself {''.join(f'[{n}]' for n in sorted(pics)[:2])}"
    return f"{found_not}. It may stand there too small or too faint for the app to read: open the page to check." + ("\n\n" + rest.lstrip() if rest else "")


CLOCK_Q = re.compile(r"\b(?:what time|time)\b.{0,30}\b(?:clock|watch)\b|\b(?:clock|watch)\b.{0,30}\b(?:time|say|show|read)", re.I)
CLOSE_UP = re.compile(r"Close-up clock reading:(.*)", re.S)


GROUP = re.compile(r"\b(?:adults?|paediatric|pediatric|child(?:ren)?|neonat\w*|infants?|elderly|renal|hepatic|pregnan\w*)\b", re.I)
TABLE_TITLE = re.compile(r"^\W*(Table\s+[\w.-]+\s*[:.–-]\s*[^\n|]{3,120}?)\s*$", re.I | re.M)
LOOK_ALIKE = re.compile(r"\blook-?alike|\bsound-?alike|\bLASA\b|\bnot the same as\b|\b(?:do not|don't|never) confuse\b|\beasily confused\b", re.I)


def scoped(question, text, quotes):
    first, rest = parts(text)
    out, done = [], set()
    for s, gap in sentences(first):
        values = set(re.findall(r"\d[\d.,]*\d|\d", re.sub(r"\[\d+\]", " ", s)))
        for n in dict.fromkeys(int(n) for n in re.findall(r"\[(\d+)\]", s)):
            if n in done or not values:
                continue
            for t in (t for m, t, kind in quotes if m == n and kind != "picture"):
                titles = [(m.start(), m[1]) for m in TABLE_TITLE.finditer(t)]
                at = [m.start() for v in values for m in re.finditer(rf"(?<![\d.]){re.escape(v)}(?!\d)", t)]
                title = next((ti for start, ti in reversed(titles) if at and start < min(at) and GROUP.search(ti)), None)
                if title and not any(re.search(rf"\b{re.escape(g.lower())}", (question + " " + first).lower()) for g in GROUP.findall(title)):
                    m = re.search(r"(\s*(?:\[\d+\])+)?(\W*)$", s)
                    s = s[:m.start()] + f" (from {title.rstrip(' .')})" + s[m.start():]
                    done.add(n)
                    break
        out.append(s + gap)
    if not done:
        return text
    return "".join(out).rstrip() + (("\n\n" + rest.lstrip()) if rest.strip() else "")


def look_alike(question, text, quotes):
    first, rest = parts(text)
    if LOOK_ALIKE.search(text):
        return text
    asked = set(re.findall(r"[a-z]{5,}", question.lower()))
    for n in dict.fromkeys(int(n) for n in re.findall(r"\[(\d+)\]", first)):
        for t in (t for m, t, kind in quotes if m == n and kind != "picture"):
            for said, _ in sentences(re.sub(r"\s+", " ", t)):
                if LOOK_ALIKE.search(said) and asked & set(re.findall(r"[a-z]{5,}", said.lower())) and len(said) < 400:
                    return first.rstrip() + f" The page also warns: {said.strip()} [{n}]" + (("\n\n" + rest.lstrip()) if rest.strip() else "")
    return text


ADDRESS = re.compile(r"\b\d{1,5}[A-Za-z]?,?\s+(?:[A-Z][\w'-]+\s+){1,3}(?:Street|St|Road|Rd|Avenue|Ave|Lane|Ln|Way|Drive|Dr|Place|Pl|Court|Ct|Close|Square|Terrace|Row|Parade|Crescent|Boulevard|Blvd)\b\.?")


OTHER_NAME = r"\b(?:The\s+)?(?:[A-Z][\w'’-]+\s+)?{b}(?:\s+of(?:\s+the)?(?:\s+[A-Z][\w'’-]+)+)|\b(?:The\s+)?(?:[A-Z][\w'’-]+\s+)+{b}\b"


def something_else(question, text, sources):
    first, rest = parts(text)
    if DENIAL.search(first):
        return text
    cited = {int(n) for n in re.findall(r"\[(\d+)\]", first)}
    if not cited or not 1 <= min(cited) <= max(cited) <= len(sources.pages):
        return text
    asked = re.findall(r"[A-Za-z][\w'’-]*", question)
    for a, b in zip(asked, asked[1:]):
        if {a.lower(), b.lower()} & (KIN | STOP) or min(len(a), len(b)) < 4 or re.search(rf"\b{re.escape(a)}", first, re.I):
            continue
        name = f"{a.capitalize()} {b.capitalize()}"
        other = re.search(OTHER_NAME.replace("{b}", re.escape(b.capitalize())), re.sub(r"[\"“][^\"”\n]*[\"”]", " ", first))
        if not other or name.lower() in rest.lower() or any(re.search(rf"\b{re.escape(a)}\b", page_text(sources, *sources.pages[n - 1]), re.I) for n in cited):
            continue
        rows = [t for t, in sources.store.db.execute("SELECT text FROM pages WHERE instr(text, ?)", (name,))]
        if rows and not sources.store.db.execute("SELECT 1 FROM pages WHERE instr(text, ?) LIMIT 1", (f"{a.lower()} {b.lower()}",)).fetchone():
            who = re.sub(r"^The\s+", "", other[0])
            return f"Your documents don't say this for the {name}: what was found is about the {who}."
    return text


SEVERAL = re.compile(r"\b(?:both|each|every|all|either|or|than|(?:which|who(?:se|['’]s)?)\b.*\b(?:\w{3,}er|more|less))\b", re.I)


def other_address(text, sources, question=""):
    """Sentences and also-lines from a document of another street address than the one that leads go, unless the question is about several (both, faster, compare) or
    names that address or document by a word that the leading title lacks ("the Elm Road apartment", "the shop lease")."""
    first, rest = parts(text)
    if COMPARE.search(question) or SEVERAL.search(question):
        return text
    title = lambda n: sources.store.db.execute("SELECT title FROM docs WHERE id = ?", (sources.pages[n - 1][0],)).fetchone()[0] if 1 <= n <= len(sources.pages) else ""
    lead = next((int(n) for n in re.findall(r"\[(\d+)\]", first)), 0)
    home = {re.sub(r"\W+", " ", a).lower().strip() for a in ADDRESS.findall(title(lead))} if lead else set()
    if not home:
        return text
    names = lambda t: {stem(w) for w in words(ADDRESS.sub(lambda m: m[0].rstrip(".").rpartition(" ")[0], t)) if len(w) > 2 and w not in STOP}
    asked = {stem(w) for w in words(question)} - names(title(lead))
    def other(cited):
        there = {re.sub(r"\W+", " ", a).lower().strip() for n in cited for a in ADDRESS.findall(title(n))}
        return bool(there) and not there & home and not any(asked & names(title(n)) for n in cited)
    def elsewhere(s):
        cited = [int(n) for n in re.findall(r"\[(\d+)\]", s)]
        return lead not in cited and other(cited)
    said = first
    for s in re.split(r"(?<=[.!?\]])\s+(?=[A-Z\"“])", first.strip()):
        if elsewhere(s):
            first = re.sub(r"[ \t]*" + re.escape(s) + r"[ \t]*", " ", first, count=1).replace("  ", " ")
    first = re.sub(r" +\n", "\n", first)
    if not rest.strip():
        return text if first == said else first.rstrip()
    lines = rest.split("\n")
    def away(line):
        return line.lstrip().startswith(("-", "*", "•")) and other([int(n) for n in re.findall(r"\[(\d+)\]", line)])
    kept, moved = [l for l in lines if not away(l)], [l for l in lines if away(l)]
    while kept and not kept[-1].strip():
        kept.pop()
    if not moved:
        return text if first == said else first + rest
    if not any(l.lstrip().startswith(("-", "*", "•")) for l in kept):
        return first.rstrip()
    return first + "\n".join(kept)


ASKED_ANYWAY = {"time", "clock", "watch", "what", "show", "say", "read", "does", "picture", "photo", "image", "there", "this", "that", "with", "from", "which", "when"}


def clock_time(question, text, quotes, sources, most=3):
    """Asked for the time on a clock, the app denied it with the picture of the clock in front of it (visual-16: the picture's page never says "lighthouse";
    collector, ux-6 to ux-8). It names the pictures that show a clock instead, each with its time as read from the picture, or that it can't be read."""
    first, rest = parts(text)
    if not CLOCK_Q.search(question) or not DENIAL.search(first):
        return text
    seen = {}
    for n, t, kind in quotes:
        m = CLOSE_UP.search(t) if kind == "picture" else None
        if m and n not in seen:
            times = re.findall(r"\b(?:1[0-2]|0?[1-9]):[0-5]\d\b", m[1])
            seen[n] = None if "not certain" in m[1].lower() or not times else times[-1]
    if not seen:
        return text
    asked = {w.rstrip("s") for w in re.findall(r"[a-z]{4,}", question.lower())} - ASKED_ANYWAY
    def words(s):
        return {w.rstrip("s") for w in re.findall(r"[a-z]{4,}", s.lower())}
    def beside(n):
        if not hasattr(sources, "store") or not 1 <= n <= len(getattr(sources, "pages", [])):
            return 0
        doc, page = sources.pages[n - 1]
        rows = sources.store.db.execute("SELECT text FROM pages WHERE doc = ? AND page BETWEEN ? AND ? AND page != ?", (doc, page - 2, page + 2, page)).fetchall()
        return len(asked & words(" ".join(r[0] or "" for r in rows)))
    def near(n):
        about = " ".join(t for m, t, kind in quotes if m == n and kind == "picture") + " " + sources.name(n)
        return (-len(asked & words(about)), -beside(n), seen[n] is None)
    seen = {n: seen[n] for n in sorted(seen, key=near)}
    fits = [n for n in seen if near(n)[0] < 0 and seen[n]] or [n for n in seen if near(n)[1] < 0 and seen[n]]
    if len(fits) == 1:
        n, others = fits[0], [m for m in seen if m != fits[0]][:most - 1]
        out = f"The clock in this picture seems to show {seen[n]} (read from the picture, not from any text) [{n}]. Open the page to check."
        if others:
            out += "\n\nOther pictures with a clock:\n- " + "\n- ".join(
                f"{sources.name(m)}: " + (f"it seems to show {seen[m]}" if seen[m] else "the app can't read it for certain") + f" [{m}]" for m in others)
        return out
    said = [f"{sources.name(n)}: " + (f"the clock seems to show {h} (read from the picture)" if h else "the app can't read the time on the clock for certain")
            + f" [{n}]" for n, h in list(seen.items())[:most]]
    lead = "No text in your documents gives this time, but " + ("this picture shows a clock" if len(said) == 1 else "these pictures show a clock")
    return lead + ". Open the page to check.\n- " + "\n- ".join(said)


WAY = r"(?:street|road|avenue|lane|alley|crossing|highway|drive|square)"
LABELLED = re.compile(r"\bwhat(?:'s|\s+is|\s+was|\s+are|\s+were)?\s+(?:the|this|that)\s+([\w' -]{2,40}?)\s+(?:labell?ed|marked|captioned)\b", re.I)


def street_label(question, text):
    """Asked what a building is labelled on a map, the name of a street beside it is no answer ("Mill Street" for the mill: ux-8 historian): said so."""
    first, rest = parts(text)
    asked = LABELLED.search(question)
    names = re.findall(r"[\"\u201c]([^\"\u201d]{2,60})[\"\u201d]", first)
    if not asked or re.search(rf"\b{WAY}\b", asked[1], re.I) or DENIAL.search(first) or not names or not all(re.search(rf"\b{WAY}$", n.strip(" ."), re.I) for n in names):
        return text
    marks = "".join(dict.fromkeys(re.findall(r"\[\d+\]", first)))  # the street isn't named: on a bad scan its name can be misread too (Main Street, read as Mill Street)
    return (f"The app found no label for the {asked[1]} itself {marks}. It may stand there too small or too faint for the app to read: open the page to check."
            + ("\n\n" + rest.lstrip() if rest else ""))


NAMED = re.compile(r"[\"\u201c]([^\"\u201d]{2,60})[\"\u201d]|\b([A-Z][\w&'-]*(?:\s+(?:No\.\s*\d+|[A-Z][\w&'-]*|\d+))+)")


def also_label(question, text, sources, pics):
    first, rest = parts(text)
    asked = LABELLED.search(question)
    kind = OF_PICTURE.search(question)
    if not asked or not kind or not rest or not DENIAL.search(first) or re.search(r"\[\d+\]", first) or BUT.search(first):
        return text
    def doc_of(n):
        return sources.pages[n - 1][0] if 1 <= n <= len(sources.pages) else None
    drawn = {}
    for n in sorted(pics):
        drawn.setdefault(doc_of(n), n)
    lines = rest.split("\n")
    for i, line in enumerate(lines):
        m = re.match(r"\W*-\s*(.+?):\s+(.+\[\d+\].*)$", line)
        if not m:
            continue
        cited = [int(x) for x in re.findall(r"\[(\d+)\]", m[2])]
        names = [(x[1] or x[2]).strip(" .,") for x in NAMED.finditer(re.sub(r"\[\d+\]", "", m[2]))]
        own = next((drawn[doc_of(n)] for n in cited if doc_of(n) in drawn), None)
        if not names or own is None:
            continue
        left = [x for j, x in enumerate(lines) if j != i and x.strip()]
        tail = "\n".join(left) if any(x.lstrip().startswith("-") for x in left) else ""
        thing = {w.lower() for w in re.findall(r"[^\W\d_]{4,}", asked[1])}
        if of := next((x for x in names if thing & {w.lower() for w in re.findall(r"[^\W\d_]{4,}", x)} and len(x.split()) > 1), None):
            said = "".join(f"[{n}]" for n in dict.fromkeys(cited))
            return (f'The text names it "{of}" {said}, but the app found no label for the {asked[1]} on the {kind[0].lower()} itself [{own}]. It may stand there too small or too'
                    f" faint for the app to read: open the page to check.\n\nThe text ({m[1].strip()}): {m[2].strip()}" + ("\n\n" + tail if tail else ""))
        return (f"The app found no label for the {asked[1]} on the {kind[0].lower()} itself [{own}]. It may stand there too small or too faint for the app to read: open the"
                f" page to check.\n\nWhat the text says, not the {kind[0].lower()} ({m[1].strip()}): {m[2].strip()}" + ("\n\n" + tail if tail else ""))
    return text


WORDED_ANYWAY = ASKED_ANYWAY | {"colour", "color", "kind", "sort", "type", "look", "like", "many", "much", "were", "have", "your", "about", "where", "drawing",
                                 "illustration", "poster", "sketch", "diagram", "cover", "panel", "pics", "photos", "pictures", "images", "page", "book", "document",
                                 "was", "the", "and", "are", "how", "who", "why", "did", "has", "can", "for", "any", "one", "its", "his", "her", "our", "you", "seen", "shown"}


def worded(question, text, quotes):
    first, rest = parts(text)
    cited = {int(n) for n in re.findall(r"\[(\d+)\]", first)}
    if DENIAL.search(first) or not cited & {n for n, t, kind in quotes if kind == "picture"}:
        return text
    stem = lambda w: re.sub(r"(?:es|s)$", "", w) if len(w) > 3 else w
    described = " ".join(t for n, t, kind in quotes if kind == "picture" and n in cited)
    said = {stem(w) for w in re.findall(r"[a-z]+", (described + " " + first).lower())}
    missing = [w for w in dict.fromkeys(re.findall(r"[a-z]{3,}", question.lower())) if w not in WORDED_ANYWAY and stem(w) not in said and not OF_PICTURE.fullmatch(w)]
    if not missing:
        return text
    missing = [f'"{w}"' for w in missing]
    words = ", ".join(missing[:-1]) + (" or " if len(missing) > 1 else "") + missing[-1]
    return f"{first.strip()} Check on the page that this is the picture you mean: its description doesn't use {words}." + ("\n\n" + rest.lstrip() if rest else "")


def prose_label(question, text, quotes):
    """Asked what a thing is labelled on a map, a name that no description of a cited picture holds came from prose, also when the page that is cited has a picture
    ("Mill No. 2" from the benchmark list of the survey, page 1: ux-8's library): the answer says first that no label was found, then what the text calls it."""
    first, rest = parts(text)
    asked = LABELLED.search(question)
    names = [(m[1] or m[2]).strip(" .,") for m in NAMED.finditer(re.sub(r"\[\d+\]", "", first))]
    if not asked or DENIAL.search(first) or not names or "he app found no label" in first:
        return text
    cited = {int(n) for n in re.findall(r"\[(\d+)\]", first)}
    drawn = re.sub(r"\W+", " ", " ".join(t for n, t, kind in quotes if kind == "picture" and n in cited and of_kind(question, t))).lower()
    if any(re.sub(r"\W+", " ", name).strip().lower() in drawn for name in names):
        return text
    return (f"The app found no label for the {asked[1]} itself in the pictures of your documents. It may stand there too small or too faint for the app to read: open the"
            f" page to check.\n\nWhat the text says, not the picture: {first.strip()}" + ("\n\n" + rest.lstrip() if rest else ""))


def own_page(text, sources):
    """A sentence that says "on page 12" and cites one page says the page that its marker opens (ux-7 collector: page 12 in the text, page 19 behind
    the marker), unless the cited page itself speaks of that page number."""
    out = []
    for s, gap in sentences(text):
        cited = {int(n) for n in re.findall(r"\[(\d+)\]", s) if 1 <= int(n) <= len(sources.pages)}
        said = re.findall(r"\b[Oo]n page (\d+)\b", s)
        if len(cited) == 1 and len(said) == 1:
            doc, page = sources.pages[next(iter(cited)) - 1]
            row = sources.store.db.execute("SELECT text FROM pages WHERE doc = ? AND page = ?", (doc, page)).fetchone()
            other = page_text(sources, doc, int(said[0])) if int(said[0]) != page else ""
            its = {stem(w) for w in words(re.sub(r'"[^"\n]{3,200}"|\[\d+\]|\b[Oo]n page \d+', " ", places.CITE_DATE.sub(" ", s))) if w not in STOP}
            holds = lambda t: len(its & {stem(w) for w in words(t)})  # noqa: E731
            if other and holds(other) > holds(page_text(sources, doc, page)):
                n = next(iter(cited))
                s = s.replace(f"[{n}]", f"[{sources.number(doc, int(said[0]))}]")
            elif int(said[0]) != page and not re.search(rf"(?<!\d){said[0]}(?!\d)", row[0] if row else ""):
                s = re.sub(r"\b([Oo]n page )\d+\b", rf"\g<1>{page}", s)
        out.append(s + gap)
    return "".join(out).rstrip()


ITEM_CODE = re.compile(r"\b(?=[A-Z0-9/-]*\d)(?=[A-Z0-9/-]*[A-Z])[A-Z0-9]+(?:[-/][A-Z0-9]+)+\b")


def uncited(text, sources):
    first, _ = parts(text)
    if not first or not text.startswith(first):
        return text
    held = {}

    def page(n):
        if n not in held:
            held[n] = {stem(w) for w in words(page_text(sources, *sources.pages[n - 1]))}
        return held[n]

    def home(piece):
        said = {stem(w) for w in words(places.CITE_DATE.sub(" ", piece)) if w not in STOP}
        numbers = {w for w in said if NUMBER.search(w)}
        if not numbers or len(said) < 5:
            return None
        fits = sorted(((len(said & page(n)), n) for n in range(1, len(sources.pages) + 1) if numbers <= page(n)), key=lambda f: -f[0])
        if not fits or fits[0][0] < 0.6 * len(said) or len(fits) > 1 and fits[1][0] == fits[0][0]:
            return None
        return fits[0][1]
    out = []
    for s, gap in sentences(first):
        if not re.search(r"\[\d+\]", s) and NUMBER.search(s) and not DENIAL.search(s) and not s.startswith("The app ") and re.search(r"[.!?]\s*$", s):
            pieces = re.split(r"(,\s+(?=(?:while|whereas)\b)|;\s+)", s)
            for k in range(0, len(pieces), 2):
                if pieces[k].count("(") == pieces[k].count(")") and (n := home(pieces[k])):
                    end = len(pieces[k].rstrip().rstrip(".!?"))
                    pieces[k] = f"{pieces[k][:end]} [{n}]{pieces[k][end:]}"
            s = "".join(pieces)
        out.append(s + gap)
    return "".join(out) + text[len(first):]


def longest_run(claim, page):
    best, last = 0, [0] * (len(page) + 1)
    for w in claim:
        row = [0] * (len(page) + 1)
        for k, v in enumerate(page, 1):
            if v == w:
                row[k] = last[k - 1] + 1
        best, last = max(best, *row), row
    return best


def next_page(text, sources, question):
    plainly = lambda t: [stem(w) for w in words(t) if w not in STOP]  # noqa: E731
    out = []
    for s, gap in sentences(text):
        cited = list(dict.fromkeys(int(n) for n in re.findall(r"\[(\d+)\]", s) if 1 <= int(n) <= len(sources.pages)))
        docs = {sources.pages[n - 1][0] for n in cited}
        if len(docs) == 1 and not DENIAL.search(s):
            doc = docs.pop()
            claim = plainly(re.sub(r"\[\d+\]", " ", s.rpartition("): ")[2]))
            run = lambda p: longest_run(claim, plainly(page_text(sources, doc, p)))  # noqa: E731
            at = {sources.pages[n - 1][1] for n in cited}
            here = max(run(p) for p in at)
            near = [p for p in sorted({q + d for q in at for d in (-1, 1)} - at) if p > 0 and run(p) >= max(NEXT_RUN, 2 * here)] if len(claim) >= NEXT_RUN else []
            if len(near) == 1:
                end = s.rfind(f"[{cited[-1]}]") + len(f"[{cited[-1]}]")
                s = s[:end] + f"[{sources.number(doc, near[0])}]" + s[end:]
        out.append(s + gap)
    return "".join(out).rstrip()


NEXT_RUN = 5
RESULTS = re.compile(r"\b(?:results?|abstract|summary|conclusions?|findings)\b", re.I)
OWN_RESULT = """The question: {question}

Passages from one document, "{title}":

{text}

What is this document's own main result on what the question asks about? Give it in one short sentence that holds the exact number and what it is a number of, as the passages state it. Don't mention figures, charts or tables, name no other study and don't judge it. If the passages give no such figure, set "found" to false and leave "says" empty."""
OWN_RESULT_SCHEMA = {"type": "object", "properties": {"found": {"type": "boolean"}, "says": {"type": "string", "maxLength": 240}}, "required": ["found", "says"], "additionalProperties": False}


def own_account(chat, question, text, sources, quotes, doc):
    first, rest = parts(text)
    cited = {sources.pages[int(n) - 1][0] for n in re.findall(r"\[(\d+)\]", text) if 1 <= int(n) <= len(sources.pages)}
    if doc is None or doc in cited or not cited or DENIAL.search(first) or not any(sources.pages[q[0] - 1][0] == doc for q in quotes):
        return text
    rows = sources.store.db.execute("SELECT page, section, text FROM passages WHERE doc = ? AND kind IN ('text', 'table') AND text != '' ORDER BY page, id", (doc,)).fetchall()
    own = sorted(((p, s, t) for p, s, t in rows if resulted(t)), key=lambda r: not RESULTS.search(r[1].rpartition(" > ")[2]))[:4]
    own = [(p, t) for p, _, t in own] + [(sources.pages[q[0] - 1][1], q[1]) for q in quotes if sources.pages[q[0] - 1][0] == doc and resulted(q[1])]
    if not own:
        return text
    title, dated = sources.store.db.execute("SELECT title, coalesce(dated, '') FROM docs WHERE id = ?", (doc,)).fetchone()
    given = "\n\n".join(t[:2500] for _, t in own[:5])
    try:
        out = chat.ask([{"role": "user", "content": OWN_RESULT.format(question=question, title=title, text=given)}], schema=OWN_RESULT_SCHEMA, max_tokens=200)
        says = " ".join(re.sub(r"\[\d+\]", "", out["says"]).split()).rstrip(".") if out["found"] else ""
    except (ValueError, KeyError, OSError, AttributeError, TypeError):
        return text
    figures = set(re.findall(r"\d+(?:[.,]\d+)*", says))
    page = next((p for p, t in own if figures and figures <= set(re.findall(r"\d+(?:[.,]\d+)*", t))), None)
    if page is None or not resulted(says):
        return text
    n = sources.number(doc, page)
    return f"{first.rstrip()} \"{title}\"{f' ({day(dated)})' if dated else ''} itself: {says} [{n}]." + ("\n\n" + rest.lstrip() if rest.strip() else "")


def runs_on(text, sources):
    db = sources.store.db

    def page(doc, number):
        return page_text(sources, doc, number)

    def joined(doc, one, other):
        shared = set(ITEM_CODE.findall(page(doc, one))) & set(ITEM_CODE.findall(page(doc, other)))
        return any(db.execute("SELECT count(*) FROM pages WHERE doc = ? AND instr(text, ?) > 0", (doc, c)).fetchone()[0] <= 2 for c in shared)
    out = []
    for s, gap in sentences(text):
        cited = list(dict.fromkeys(int(n) for n in re.findall(r"\[(\d+)\]", s) if 1 <= int(n) <= len(sources.pages)))
        bare = re.sub(r"\bpages?\s+\d+(?:\s*(?:,|and)\s*\d+)*", " ", s)
        codes = set(ITEM_CODE.findall(bare))
        amounts = {k for k in places.num_keys(ITEM_CODE.sub(" ", bare)) if re.fullmatch(r"\d[\d.,]*", k) and len(re.sub(r"\D", "", k)) >= 3}
        for n in cited if amounts and codes else ():
            doc, number = sources.pages[n - 1]
            same = [sources.pages[k - 1][1] for k in cited if sources.pages[k - 1][0] == doc]
            named = codes & set(ITEM_CODE.findall(page(doc, number)))
            missing = amounts - set().union(*(places.num_keys(page(doc, p)) for p in same))
            if not named or not missing:
                continue
            nexts = [p for p in (number + 1, number - 1) if p not in same and missing & places.num_keys(page(doc, p)) and joined(doc, number, p)]
            if len(nexts) == 1:
                at = s.find(f"[{n}]") + len(f"[{n}]")
                s = s[:at] + f"[{sources.number(doc, nexts[0])}]" + s[at:]
        out.append(s + gap)
    return "".join(out).rstrip()


def elsewhere(text, sources, question):
    """A sentence whose words stand on another shown page of its document cites that page, in place of its own or beside it. More than half of the words that lead there have to stand together,
    in one sentence, list item or row of that page: a page of definitions has them one by one."""
    asked = {stem(w) for w in words(question)}
    held = {}

    def together(n, found):
        rows = re.split(r"(?<=[.!?])\s+|\n\s*\n|\n(?=\s*[|•*-])", page_text(sources, *sources.pages[n - 1]))
        return any(len(found & {stem(w) for w in words(r)}) >= min(3, len(found) // 2 + 1) for r in rows)

    def page(n):
        if n not in held:
            held[n] = {stem(w) for w in words(page_text(sources, *sources.pages[n - 1]))}
        return held[n]
    out = []
    for s, gap in sentences(text):
        cited = list(dict.fromkeys(int(n) for n in re.findall(r"\[(\d+)\]", s) if 1 <= int(n) <= len(sources.pages)))
        docs = {sources.pages[n - 1][0] for n in cited}
        others = [m for m in range(1, len(sources.pages) + 1) if m not in cited and sources.pages[m - 1][0] in docs]
        if len(docs) == 1 and others:
            title = (sources.store.db.execute("SELECT title FROM docs WHERE id = ?", (next(iter(docs)),)).fetchone() or ("",))[0]
            bare = re.sub(r"\[\d+\]|\bpages?\s+\d+(?:\s*(?:,|and)\s*\d+)*|\(\s*(?:\d{1,2}\s+)?[A-Z][a-z]{2}\w*\s+\d{4}\s*\)", " ", s)
            said = {stem(w) for w in words(bare) if w not in STOP and (len(w) > 3 or NUMBER.search(w))} - asked - {stem(w) for w in words(title)}
            have = set().union(*(page(n) for n in cited))
            missing = said - have
            numbers = {w for w in said if len(re.sub(r"\D", "", w)) >= 4 and not YEAR.fullmatch(w)}
            if numbers and numbers <= have:
                out.append(s + gap)
                continue
            only = {m: {w for w in missing & page(m) if not any(w in page(k) for k in others if k != m)} for m in others}
            best = [m for m in others if len(only[m]) >= 2 and together(m, only[m])]
            cover = {m: missing & page(m) for m in others}
            widest = [m for m in others if len(cover[m]) >= 3 and together(m, cover[m]) and all(cover[k] < cover[m] for k in others if k != m)]
            if len(best) == 1 and not any(only[m] for m in others if m != best[0]) or widest:
                m = (widest or best)[0]
                if len(said & have) <= 0.25 * len(said) and len(cited) == 1:
                    s = s.replace(f"[{cited[0]}]", f"[{m}]")
                else:
                    at = s.rfind(f"[{cited[-1]}]") + len(f"[{cited[-1]}]")
                    s = s[:at] + f"[{m}]" + s[at:]
        out.append(s + gap)
    return "".join(out).rstrip()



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
    cited_docs = {sources.pages[x - 1][0] for x in cited if 1 <= x <= len(sources.pages)}
    need = 0.5 if len(cited_docs) > 1 else 0.75
    named = own and len(own & {w.casefold() for w in re.findall(r"[^\W\d_]{4,}", first)}) >= need * len(own)
    if named:  # the answer names the document already (g24 offline: the title twice cost a point in 7 of 34, "On page N:" alone -0.18 +- 0.35)
        return text
    return f"In {where}: {first.lstrip()}" + rest


def denied(text):
    """Nothing in the direct answer is stated from a source: then the window calls its pages the closest ones, which don't answer. A denial of one thing
    that goes on to a cited finding is an answer (ux-6: "do not state the date F-2291 was paid. A payment of the same amount is on 14 Mar [1]" stood over "Closest pages (they don't
    answer this)"; bookkeeper, tenant, historian). So is "There is no cancellation fee [1]", unless what is missing is a mention in the documents."""
    first, _ = parts(text)
    if not DENIAL.search(first):
        return False
    return not any(re.search(r"\[\d+\]", s) and (not DENIAL.search(s) or BUT.search(s) or NONE_FOUND.match(s)) for s, _ in sentences(first))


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


YEAR_IN = re.compile(r"\b(?:1[6-9]|20)\d\d\b")


def sides_asked(question):
    """The question asks which of two holds. "Differ" in a question that compares two named things (2016 vs 2017, A compared with B) asks how they differ,
    not which document is right (g50 academic-32: a review plot became the second side and the pooled figure was lost)."""
    return any(not (m[0].casefold().startswith("differ") and COMPARE.search(question)) for m in TWO_WAYS.finditer(question))


REVISED = re.compile(r"\b(?:is|are|was|were|has been|have been)\s+(?:now\s+)?(?:revised|replaced|superseded|corrected|raised|lowered|increased|reduced|changed|updated|amended)\b|\b(?:revises|replaces|supersedes|corrects|amends)\b", re.I)


def both_sides(chat, question, text, sources):
    """When the documents disagree on what was asked, the answer begins with both sides: a sentence made from a template that names each document with its date, and
    the model gives only what each one says. A replaced edition is called that. A first part that already cites every side stays as it is.
    (g12: 14 of the 78 answers at 5 or less gave one side as the answer and left the other to the list.)"""
    cited = [int(n) for n in re.findall(r"\[(\d+)\]", text) if 0 < int(n) <= len(sources.pages)]
    # Only for a question that asks which of two holds: asked of every answer with two documents, Gemma found a disagreement in 13 of 64 (g13,
    # visual and historical), mostly between two different things (two posters, a lease and a cottage advert), and those answers lost 1.6 on average.
    if not sides_asked(question) or len({sources.pages[n - 1][0] for n in cited}) < 2:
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
        shown = dated and not (YEAR_IN.search(title) and not old)  # a title with its own years needs no date: a collection's last date read as the date of the event (g52 historical-24)
        return f"{'the former edition ' if old else ''}\"{title}\"{f' ({day(dated)})' if shown else ''}"
    sides.sort(key=lambda s: sources.old.get(sources.pages[s[0] - 1][0], (None, False))[1])  # what holds now first
    said = "; ".join(f"{named(n)} says {says} [{n}]" for n, says in sides)
    named_docs = {sources.pages[n - 1][0] for n, _ in sides}
    rest = "".join(line for line in re.split(r"(?<=\n)", rest) if not (line.lstrip().startswith(("-", "•", "*")) and (ms := [int(m) for m in re.findall(r"\[(\d+)\]", line) if 0 < int(m) <= len(sources.pages)])
                   and {sources.pages[m - 1][0] for m in ms} <= named_docs))  # an also-line of a document that is already a side says it twice (g52 historical-24)
    differ = f"Your documents differ: {said[0].upper()}{said[1:]}."
    return (f"{first.rstrip()} {differ}" if REVISED.search(first) else differ) + rest


COMPARE = re.compile(r"\b(?:compar\w*|vs\.?|versus|differ\w*\s+between)\b", re.I)
EARLIEST = re.compile(r"\b(?:first|original|earlier|initial)\s+(?:study|paper|report|trial|edition|manual|version)\b", re.I)
COMPARE_STOP = re.compile(
    r"\b(?:did|does|do|is|are|was|were|how|what|which|that|this|with|from|the|and|or|in|on|of|to|for|it|they|them|find|found|"
    r"compar\w*|versus|vs\.?|replicat\w*|first|original|earlier|initial|previous|former|study|studies|paper|papers|report|reports|trial|edition|manual|version)\b",
    re.I,
)


def compare_query(question):
    """Topic-only companion query when a comparison refers to the first/original/earlier study or paper, so that document (which never calls itself
    'the first study' or mentions a later replication) is retrieved alongside later papers."""
    if not (COMPARE.search(question) and EARLIEST.search(question)):
        return None
    topic = " ".join(re.findall(r"[A-Za-z0-9][A-Za-z0-9'-]*", COMPARE_STOP.sub(" ", question)))
    return topic if len(topic.split()) >= 2 and topic.casefold() != question.strip().casefold() else None


FIGURE = re.compile(r"\d(?:[\d,]*\d)?(?:\.\d+)?\s?(?:%|per ?cent\b|(?:mg|µg|ug|kg|g|ml|l|mm|cm|km|m|ha|ppm|mol|°C|h|min)\b)|\b\d+\.\d+\b", re.I)  # a measured
#  figure: a number with a percent sign or a unit, or a decimal; a year or a page number is not one


NOT_RESULT = re.compile(r"\b(?:p|α|alpha|n)\s*(?:=|<|>|≤|≥)\s*\d*[.,]?\d+|\b(?:significance|threshold|level of|alpha of|cut-?off)\s+(?:\w+\s+){0,3}?\d*\.\d+", re.I)


SHARE = re.compile(r"\d(?:[\d,]*\d)?(?:\.\d+)?\s?(?:%|per ?cent\b)|\(%\)\W{0,4}[+\-−]?\d", re.I)
OUTCOME = re.compile(r"\b(?:increase[ds]?|decrease[ds]?|rose|fell|r[ie]sen|drop(?:ped|s)?|higher|lower|greater|smaller|more|less|fewer|reduc\w+|rais\w+|"
                     r"found|show(?:ed|s|n)?|observed|report\w*|result\w*|effects?|response|chang\w+|differ\w*|los[st]|gain\w*|yield\w*|estimate\w*|mean|average)\b", re.I)


def resulted(text):
    for part in re.split(r"(?<=[.!?])\s+|\s\|\s|;\s+", NOT_RESULT.sub(" ", text)):
        if SHARE.search(part) or (FIGURE.search(part) and OUTCOME.search(part)):
            return True
    return False


def earliest_doc(store, embedder, topic, read_only):
    hits = search(store, embedder, [topic], k=40, read_only=read_only) if topic else []
    if not hits:
        return None, hits
    top_score = max(h["score"] for h in hits)
    topic_ws = [re.sub(r"(?:ing|ed|es|e|s)$", "", w.casefold())[:5] for w in topic.split() if len(w) >= 4]
    cand_docs = list(dict.fromkeys(
        h["doc"] for h in hits
        if h["score"] >= 0.4 * top_score
        and (not topic_ws or sum(w in (h["title"] + " " + " ".join(p["text"] or "" for p in h["passages"])).casefold() for w in topic_ws)
             >= (len(topic_ws) if len(topic_ws) <= 3 else len(topic_ws) - 1))
    ))
    dated = [(d, dt) for d in cand_docs for (dt,) in [store.db.execute("SELECT coalesce(dated, '') FROM docs WHERE id = ?", (d,)).fetchone()] if dt]
    if len(dated) < 2:
        return None, hits
    return min(dated, key=lambda x: x[1])[0], hits


def earliest_source(store, embedder, topic, read_only, sources, quotes, seen, need=2):
    """When a comparison explicitly refers to the first/original study on a topic, ensure the earliest dated high-scoring matching document on that topic
    has at least `need` passages in `quotes` so its own main figures can be cited directly instead of only through later summaries."""
    if not topic or not quotes:
        return quotes
    first_doc, hits = earliest_doc(store, embedder, topic, read_only)
    if first_doc is None:
        return quotes
    own = [q for q in quotes if sources.pages[q[0] - 1][0] == first_doc]
    have, figured = len(own), any(resulted(q[1]) for q in own)
    if have >= need and figured:
        return quotes
    only_figures = have >= need  # its introduction and method are not its result (ux-10 researcher): one passage with a figure of its own
    want = 1 if only_figures else need - have
    added = []
    pool = [(h, p) for h in hits if h["doc"] == first_doc for p in h["passages"] if p["kind"] != "card" and p["text"]]
    got = {p["text"] for _, p in pool}
    pool += [({"doc": first_doc, "page": page}, {"kind": kind, "text": text, "box": json.loads(box) if box else None, "score": 0.0})
             for page, kind, text, box in store.db.execute("SELECT page, kind, text, box FROM passages WHERE doc = ? AND kind IN ('text', 'table') AND text != '' ORDER BY page, id", (first_doc,))
             if text not in got and resulted(text)]
    pool.sort(key=lambda x: (not resulted(x[1]["text"]), -x[1]["score"]))
    for h, p in pool:
        if only_figures and not resulted(p["text"]):
            break
        picture = p["kind"] in ("picture", "figure")
        if (picture, p["text"]) in seen:
            continue
        seen.add((picture, p["text"]))
        sources.boxes.setdefault((h["doc"], h["page"]), p["box"])
        added.append((sources.number(h["doc"], h["page"]), p["text"], "picture" if picture else "passage"))
        if len(added) >= want:
            break
    if not added:
        return quotes
    other = [q for q in quotes if sources.pages[q[0] - 1][0] != first_doc]
    drop = {id(q) for q in other[::-1][:max(0, len(quotes) + len(added) - PASSAGES)]}
    return [q for q in quotes if id(q) not in drop] + added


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


KEEP_TOP_PAGES = 3     # top-ranked pages keep all their passages at full score so multi-part answers on a leading page stay intact
TAGALONG_RATIO = 0.90  # on lower-ranked repeat pages, a 2nd+ passage below this share of the page's best passage is decayed so later pages are not starved
TAGALONG_DECAY = 0.35
GUARD_PASSAGES = 3     # cap extra kept passages per guarded page (first page of a newly seen document, or top pages of the second document)
GUARD_RATIO = 0.80     # guarded pages keep strong companion passages down to this share of the page's best passage, never whole pages
SECOND_DOC_PAGES = 2   # how many leading pages of the second distinct document receive the guard


def trimmed_passages(store, hits, lead):
    """Order candidate passages from `hits`: deduplicate repeated boilerplate before per-page counting, and gently decay weak tag-along passages
    on lower-ranked pages so later pages are not crowded out while leading pages, strong companion passages on each newly represented document's
    first page, and the second distinct document stay intact and reachable inside the evidence room without expanding whole pages."""
    hit_rank = {(h["doc"], h["page"]): i for i, h in enumerate(hits)}
    first_doc_pages, seen_docs = set(), []
    for h in hits:
        if h["doc"] not in seen_docs:
            seen_docs.append(h["doc"])
            first_doc_pages.add((h["doc"], h["page"]))
    lead_doc = seen_docs[0] if seen_docs else None
    second_doc = seen_docs[1] if len(seen_docs) > 1 else None
    lead_pages = [h for h in hits if h["doc"] == lead_doc] if lead_doc is not None else []
    if len(lead_pages) > KEEP_TOP_PAGES:
        lead_nth = max((p["score"] for p in lead_pages[KEEP_TOP_PAGES]["passages"] if p["kind"] != "card"), default=0.0)
        lead_nth_rank = hit_rank.get((lead_doc, lead_pages[KEEP_TOP_PAGES]["page"]), 999)
    else:
        lead_nth, lead_nth_rank = 0.0, 999
    second_top_pages = {(h["doc"], h["page"]) for h in [x for x in hits if x["doc"] == second_doc][:SECOND_DOC_PAGES]} if second_doc is not None else set()

    ordered = sorted(((p["score"], h, p) for h in hits for p in h["passages"] if p["kind"] != "card"), key=lambda x: (x[2].get("id") not in lead, -x[0]))
    seen_pre, per_page_best, per_page_n, adjusted = set(), {}, {}, []
    for sc, h, p in ordered:
        picture = p["kind"] in ("picture", "figure")
        text = p["text"] or next((t for (t,) in store.db.execute("SELECT text FROM passages WHERE doc = ? AND page = ? AND kind = 'figure' AND box = ?", (h["doc"], h["page"], json.dumps(p["box"])))), "")
        if not text or (picture, text) in seen_pre:
            continue
        seen_pre.add((picture, text))
        key = (h["doc"], h["page"], picture)
        c = per_page_n.get(key, 0)
        per_page_n[key] = c + 1
        dp = (h["doc"], h["page"])
        if c == 0:
            per_page_best[key] = sc
            promote = (
                second_doc is not None and h["doc"] == second_doc and dp in first_doc_pages and not picture
                and hit_rank.get(dp, 999) > lead_nth_rank and sc >= 0.5 * h.get("score", sc) and lead_nth > sc
            )
            adj = lead_nth * 1.001 if promote else sc
        else:
            in_top = hit_rank.get(dp, 99) < KEEP_TOP_PAGES
            guarded = (dp in first_doc_pages or dp in second_top_pages) and c < GUARD_PASSAGES and sc >= GUARD_RATIO * per_page_best[key]
            adj = sc if (in_top or guarded or sc >= TAGALONG_RATIO * per_page_best[key]) else sc * (TAGALONG_DECAY ** c)
        adjusted.append((adj, h, p, text, picture))
    adjusted.sort(key=lambda x: (x[2].get("id") not in lead, -x[0]))
    passages = kept([(x[0], x[1], x[2]) for x in adjusted])
    meta = {x[2]["id"]: (x[3], x[4]) for x in adjusted if "id" in x[2]}
    return passages, meta


def unnamed(question, text):
    """Part numbers, model names and codes in the question that no passage has: then the passages may be about something with a similar name."""
    flat = re.sub(r"[^0-9a-z]", "", text.casefold())
    codes = [w for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9./-]*[A-Za-z0-9]", question) if re.search(r"\d", w) and re.search(r"[A-Za-z]", w)
             and not re.fullmatch(r"(?:fy|q|h|yr|y)\d{1,4}|\d+(?:st|nd|rd|th|s|am|pm|k|m|kg|g|mm|cm|km|ml|l|v|w|kw|h|hrs?|mins?|yrs?|days?|%)", w, re.I)]
    return [w for w in dict.fromkeys(codes) if re.sub(r"[^0-9a-z]", "", w.casefold()) not in flat]


NEXT_YEAR = re.compile(r"(?<!\bthe )(?<!\bvery )\bnext year(?:['’]s)?\b", re.I)


def with_next_year(question, today):
    return NEXT_YEAR.sub(lambda m: f"{m[0]} ({today.year + 1})", question) if not YEAR.search(question) else question


def unyeared(question, text):
    """Years that the question names and no passage on its subject does (ux-3 tenant: asked about 2027, the answer gave a fee "for the rest of
    the term" as fact). A passage counts when it shares a word with the question besides the year: the tenant's evidence also held a tax
    leaflet's "31 January 2027", which kept this from firing."""
    stems = {t.casefold()[:5] for t in terms(question) if len(t) >= 4 and not YEAR.fullmatch(t)}

    def about(part):
        return not stems or any(w[:len(s)] == s for w in re.findall(r"[^\W_]{4,}", part.casefold()) for s in stems)
    near = [p for p in re.split(r"\n\s*\n", text) if about(p)]
    return [y for y in dict.fromkeys(years_in(question)) if not any(names_year(y, p) for p in near)]


LABEL = re.compile(r"\b(?:labell?ed|marked|captioned|on (?:the|a|its) (?:map|plan|plat|drawing|diagram|chart|picture|photo\w*|figure|sketch))\b", re.I)
HOW_MUCH = re.compile(r"\bhow (?:much|many|long|often|far|late|early|soon)\b", re.I)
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
PIC_VALUE = re.compile(r"\b(\d+(?:\.\d+)?)\s*(mg/L|mmol/L|mg|kg|g|mL|ml|L|cm|mm|m|km|°C|°F|N·m|Nm|bpm|kW|bar|psi)\b")
PIC_MENTION = re.compile(r"\b(?:picture|photo\w*|image|drawing|diagram|figure|flowchart|illustration|sketch|map|plan|reading|appears|seems|chart|graph)\b", re.I)


def _norm_val(num, unit):
    return f"{num} {unit.lower()}"


PRINTED = re.compile(r'["“]([^"”\n]{1,160})["”]')


def printed(time, description):
    return any(time in q for q in PRINTED.findall(description)) or any(
        time in line and "|" in line and not line.lstrip().startswith("Close-up") for line in description.splitlines())


def pictured(text, quotes):
    """A clock time or measured value that only a cited picture's description holds is the app's reading of the picture; the sentence says so."""
    plain_text = " ".join(re.sub(r"\[picture:[^\]]*\]", " ", t) for _, t, kind in quotes if kind != "picture")
    plain_vals = {_norm_val(m[1], m[2]) for m in PIC_VALUE.finditer(plain_text)}
    by_n_plain, by_n_pic = {}, {}
    for n, t, kind in quotes:
        if kind == "picture":
            by_n_pic[n] = by_n_pic.get(n, "") + " " + t
        else:
            by_n_plain[n] = by_n_plain.get(n, "") + " " + re.sub(r"\[picture:[^\]]*\]", " ", t)
    out, warned, seen_times = [], set(), set()
    for s, gap in sentences(text):
        times = [t for t in CLOCK.findall(s) if t not in plain_text]
        cited = [int(n) for n in re.findall(r"\[(\d+)\]", s)]
        pic_here = " ".join(by_n_pic.get(n, "") for n in cited)
        txt_here = " ".join(by_n_plain.get(n, "") for n in cited)
        pic_only = False
        if pic_here:
            pic_vals = {_norm_val(m[1], m[2]) for m in PIC_VALUE.finditer(pic_here)}
            pic_only = any(_norm_val(m[1], m[2]) in pic_vals and _norm_val(m[1], m[2]) not in plain_vals
                           and not re.search(rf"(?<!\d){re.escape(m[1])}(?!\d)", txt_here)
                           for m in PIC_VALUE.finditer(s))
        pics = [n for n in cited if n in by_n_pic]
        dial = [n for n in pics if CLOCK_FACE.search(by_n_pic[n]) and not all(printed(t, by_n_pic[n]) for t in times)]
        if times and not PIC_MENTION.search(s) and pics:
            # clock hands only where a cited picture is of a clock or watch (ux-8 trader: a coloured 24-hour ring with HH:MM labels got the
            # clock caution); a picture that has been called the app's reading once is not called so again in a later sentence
            if not set(dial or pics) <= warned and not set(times) <= seen_times:  # 22:00 again, from the next page of the same guide (k0-10gb)
                m = re.search(r"(\s*(?:\[\d+\])+)?(\W*)$", s)
                s = s[:m.start()] + (" (the app's reading of a picture; clock hands are often misread)" if dial else " (read from a picture)") + s[m.start():]
                warned |= set(dial or pics)
                seen_times |= set(times)
        elif pic_only and not PIC_MENTION.search(s) and not set(pics) <= warned:
            warned |= set(pics)
            m = re.search(r"(\s*(?:\[\d+\])+)?(\W*)$", s)
            s = s[:m.start()] + " (read from a picture)" + s[m.start():]
        out.append(s + gap)
    return "".join(out).rstrip()


CLOCK_FACE = re.compile(r"\b(?:(?<!24-hour )(?<!24 hour )clocks?(?!\s*(?:chart|diagram|graph|ring|wheel|format|notation|time))|clock-?face|watch(?:es)?|wristwatch|"
                        r"pocket ?watch|stopwatch|sundial|timepiece|(?:hour|minute|clock) hands?)\b", re.I)  # a "clock chart" or "24-hour clock" is a timetable (ux-8 trader)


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


def tokens(text):
    """About how many tokens the chat model makes of a text: a digit is one, punctuation a little more, of the rest 5.6 characters (18 prompts of g39: 0.93 to 1.08 of
    the true number; characters alone go from 2.5 a token in accounts to 4 in prose)."""
    digits, marks = len(re.findall(r"\d", text)), len(re.findall(r"[^\w\s]", text))
    return digits + 1.37 * marks + 0.177 * (len(text) - digits - marks)


def room_for(chat, others, passages):
    """Characters of evidence that fit into the context beside what else stands in the prompt and the answer. Until 2026-12-19 3 characters counted as a token and 5,600
    tokens were kept free: with the context of a 10 GB card (12,288) only half of the pages found reached the writer."""
    answer_room = 1400 + (2500 if getattr(chat, "think", False) or getattr(chat, "effort", "") else 0)
    free = chat.ctx - answer_room - 700 - 1.1 * tokens(" ".join(others))  # 700: the question, the hints and the chat template
    said = " ".join(passages)
    return max(3000, int(free * len(said) / max(1, 1.1 * tokens(said)))) if said else 3000


def left_out(store, embedder, queries, read_only, hits, most=2):
    """Titles of documents left out of answers (unread) that match the question better than everything searched (ux-3: the researcher asked about
    "the replication", which was left out, and the answer called another paper the replication)."""
    if not read_only or not store.db.execute("SELECT EXISTS(SELECT 1 FROM docs WHERE read = 0 AND status = 'done')").fetchone()[0]:
        return []
    best = max((h["score"] for h in hits), default=float("-inf"))
    unread = {i for (i,) in store.db.execute("SELECT id FROM docs WHERE read = 0 AND status = 'done'")}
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
    comp_topic = compare_query(question)
    queries = [question] + [f"{b} {question}" for b in before] + ([comp_topic] if comp_topic else []) + pack.queries(question)
    qweights = [1.5, 1.5] + [1.0] * (len(queries) - 2) if before else None
    hits = search(store, embedder, queries, k=max(20, PASSAGES), read_only=read_only, weights=qweights)
    if more := hop(question, hits, lambda doc, n: (store.db.execute("SELECT text FROM pages WHERE doc = ? AND page = ?", (doc, n)).fetchone() or [""])[0]):
        queries = queries + [more]
        qweights = qweights + [1.0] if qweights else None
        hits = search(store, embedder, queries, k=max(20, PASSAGES), read_only=read_only, weights=qweights)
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
    passages, passage_meta = trimmed_passages(store, hits, lead)
    for doc, page, text, box in pack.look_up(store, question, known)[:PASSAGES // 2]:  # asked for by name or by a value: that leads
        sources.boxes.setdefault((doc, page), box)
        seen.add((False, text))
        quotes.append((sources.number(doc, page), text, "passage"))
    for _, h, p in passages:
        text, picture = passage_meta.get(p.get("id"), ("", p["kind"] in ("picture", "figure")))
        if not text:
            picture = p["kind"] in ("picture", "figure")  # found by how it looks or by its description, which is what the answer needs
            text = p["text"] or next((t for (t,) in store.db.execute("SELECT text FROM passages WHERE doc = ? AND page = ? AND kind = 'figure' AND box = ?", (h["doc"], h["page"], json.dumps(p["box"])))), "")
        if text and (picture, text) not in seen and len(quotes) < PASSAGES:
            seen.add((picture, text))
            sources.boxes.setdefault((h["doc"], h["page"]), p["box"])
            quotes.append((sources.number(h["doc"], h["page"]), text, "picture" if picture else "passage"))
            if picture:
                boxes.setdefault(quotes[-1][0], p["box"])
    quotes = second(store, embedder, queries, read_only, sources, quotes, passages, seen)
    if comp_topic:
        quotes = earliest_source(store, embedder, comp_topic, read_only, sources, quotes, seen)
    first = earliest_doc(store, embedder, comp_topic, read_only)[0] if docs and comp_topic else None
    also = [first] if first is not None and first not in docs else []
    if docs:
        yield {"reading": [(d, None) for d in [*docs, *also]]}
        text, how = whole.read(chat, sources, docs, question, int((chat.ctx - OTHERS) * 3 * fit), also)
        quotes = []
    else:
        yield {"evidence": quotes}
        when = in_time(question, history)
        quotes, old = apart(quotes, sources, when)
        earlier = by_year(quotes, sources, when) if YEARS and "by_year" not in SKIP else []
        quotes = [q for q in quotes if q not in earlier]
        if COMPARE.search(question):  # the bigger room only for comparisons: on all questions it lost on common types (g42, g44 against g40)
            most = int(room_for(chat, [SYSTEM, pack.rules or "", listing, *(x[:1500] for turn in list(history)[-3:] for x in turn)], [t for _, t, _ in quotes]) * fit)
        else:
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
    if "Close-up clock reading:" in text:  # ux-7 collector: the first look at a picture and the closer one were given as two documents that conflict
        how += " Where a picture's description has a close-up clock reading, only that one counts: another time for the same clock was a first guess, and no conflict."
    dated = with_next_year(question, today)
    if years := unyeared(dated, text):
        how += (f" None of the passages names {' or '.join(years)}: unless they give dates that cover it, the first part says that your documents don't settle"
                " it for that year, and gives what they do say with the period it covers. \"For the rest of the term\" or \"from now on\" covers no named"
                " year: give the term's dates if a passage has them.")
    missing = unnamed(question, text)
    if missing:
        how += f" None of the passages names {' or '.join(chr(34) + w + chr(34) for w in missing)}: if none of them is about it, the first part says that your documents don't mention it."
    if COMPARE.search(question):
        how += (" For a comparison of studies or documents, give each one's own main figure and cite that document itself; if a later passage corrects or"
                " re-analyses an earlier figure, always give the corrected figure alongside it.")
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
    reasons = bool(getattr(chat, "effort", ""))
    if docs:
        pieces = chat.stream(talk, **warm)
    elif reasons:
        direct = DIRECT_ANSWER + (WHO_TEXT if WHO else "")
        pieces = chat.stream(asking(talk, direct), **warm)
    else:
        pieces = after_notes(counting(chat.stream(asking(talk, notes_text().replace("At most eight lines.", "At most three short lines.") if left else notes_text()), **warm)))  # what the question is about was left out: 800 tokens, mostly notes on the rest, took 10 s (ux-7 researcher)
    for piece in pieces:
        if isinstance(piece, Read):
            yield {"read": round(piece.share, 2)}
        elif piece is None:
            yield {"thinking": True, "notes": noted[0]}
        else:
            text += piece
            yield {"text": piece}
    if reasons and ANSWER_HEAD.search(text):
        text = "".join(p for p in after_notes([text]) if p)
    if trace:
        yield {"raw": text}
    shown, steps = [], []  # steps: (the step, the text after it) for each step after the writer that changed the text, saved by a traced run
    yield {"checking": True}
    text = step(steps, "own_line", text, own_line=own_line)
    text = step(steps, "raw_cites", text, raw_cites=lambda t: raw_cites(t, sources))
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

        def retried(t):
            again = restated(chat, dated, t, sources, quotes, look if crop else None, shown)
            return again if not drawn else from_picture(again, t, {n for n, d, kind in quotes if kind == "picture" and of_kind(question, d)})
        text = step(steps, "restated", text, restated=retried)
        if steps and steps[-1][0] == "restated":
            text = step(steps, "worded", text, worded=lambda t: worded(question, t, quotes))
    seen_in = [s for s, _ in sentences(cites.plain(text)) if any(f"[{n}]" in s for n in shown)]  # what it read in a picture stands in no text
    talked = [x for turn in history for x in turn]
    text = step(steps, "grounded", text, grounded=lambda t: grounded(cites.plain(t), " ".join([listing, given, question, *seen_in, *talked])),
                mend=lambda t: cites.mend(t, cites.shown_in(given)))
    if not docs:
        text = step(steps, "computed", text, computed=lambda t: computed(chat, question, t, " ".join([listing, given, dated, *seen_in, *talked])))
    if SAME and not docs:
        text = step(steps, "same_thing", text, same_thing=lambda t: same_thing(chat, question, t, sources, quotes, before=history[-1][0] if history else ""))
        text = step(steps, "other_address", text, other_address=lambda t: other_address(t, sources, question))
    if VERDICTS:
        text = step(steps, "side_by_side", text, side_by_side=lambda t: side_by_side(chat, question, t, sources))
    text = step(steps, "both_sides", text, both_sides=lambda t: both_sides(chat, question, t, sources))
    text = step(steps, "plain", text, plain=cites.plain)
    text = step(steps, "repeated", text, repeated=lambda t: repeated(t, question))
    if not docs:
        text = step(steps, "intro_line", text, intro_line=lambda t: intro_line(t, lambda n: sources.pages[n - 1][0] if 1 <= n <= len(sources.pages) else None))
    text = step(steps, "same_page", text, same_page=same_page)
    text = step(steps, "empty_also", text, empty_also=lambda t: re.sub(r"\n+\W*also in (?:your|the) documents\W*(?:none\b\.?|[—–-])?\s*$", "", t, flags=re.I))  # each of its lines was left out, or the model wrote "none"
    text = step(steps, "unmarked", text, unmarked=unmarked)
    if not docs:
        text = step(steps, "corrected", text, pictured=lambda t: pictured(t, quotes), corrected=corrected)
    first, _ = parts(text)
    pics = {n for n, t, kind in quotes if kind == "picture" and of_kind(question, t)}
    if not docs:
        text = step(steps, "clock_time", text, clock_time=lambda t: clock_time(question, t, quotes, sources))
        first, _ = parts(text)
    if drawn and not docs:
        text = step(steps, "labels", text, also_label=lambda t: also_label(question, t, sources, pics), unread_label=lambda t: unread_label(t, pics, question),
                    street_label=lambda t: street_label(question, t), prose_label=lambda t: prose_label(question, t, quotes))
        first, _ = parts(text)
    if drawn and pics and "he app found no label" not in first and not DENIAL.search(first) and not {int(n) for n in re.findall(r"\[(\d+)\]", first)} & pics:  # ux-3 historian: the label came from prose
        text = step(steps, "prose_label_lead", text, prose_label_lead=lambda t: "The descriptions of the pictures in your documents don't show this; the text says: " + t)
        first, _ = parts(text)

    def document(n):
        return sources.name(n) + " " + " ".join(t for (t,) in store.db.execute("SELECT text FROM pages WHERE doc = ?", (sources.pages[n - 1][0],)))
    if years and not DENIAL.search(first) and not any(y in first for y in years):
        given_for = " ".join(document(n) for n in {int(n) for n in re.findall(r"\[(\d+)\]", first)} if 1 <= n <= len(sources.pages))
        years = [y for y in years if not names_year(y, given_for)]
    if years and not DENIAL.search(first) and not any(y in first for y in years):  # the writer took "for the rest of the term" as covering it (ux-3 tenant)
        text = step(steps, "unyeared", text, unyeared=lambda t: f"Your documents don't settle this for {' or '.join(years)}: none of them names that year. " + t)
    if not docs:
        text = step(steps, "no_amount", text, told_apart=lambda t: told_apart(t, sources), no_amount=lambda t: no_amount(chat, question, t, sources))
        if LOCATE:
            text = step(steps, "located", text, located=lambda t: located(t, sources, question))
        text = step(steps, "matched", text, paged=lambda t: paged(t, sources), own_page=lambda t: own_page(t, sources), matched=lambda t: matched(t, sources, payments, question))
        text = step(steps, "elsewhere", text, elsewhere=lambda t: elsewhere(t, sources, question))
        text = step(steps, "runs_on", text, runs_on=lambda t: runs_on(t, sources))
        text = step(steps, "next_page", text, next_page=lambda t: next_page(t, sources, question))
        text = step(steps, "uncited", text, uncited=lambda t: uncited(t, sources))
        text = step(steps, "duty", text, duty=lambda t: duty(t, sources))
        text = step(steps, "ended", text, ended=lambda t: ended(t, sources))
        text = step(steps, "misdated", text, misdated=lambda t: misdated(t, sources))
        text = step(steps, "two_values", text, two_values=lambda t: two_values(question, t, sources))
        text = step(steps, "shown_first", text, shown_first=lambda t: shown_first(t, sources))
        if comp_topic:
            text = step(steps, "own_account", text, own_account=lambda t: own_account(chat, question, t, sources, quotes, earliest_doc(store, embedder, comp_topic, read_only)[0]))
        text = step(steps, "stand_in", text, stand_in=lambda t: stand_in(t, question, left, sources), pack_sizes=lambda t: pack_sizes(t, quotes))
        text = step(steps, "scoped", text, scoped=lambda t: scoped(question, t, quotes))
        text = step(steps, "look_alike", text, look_alike=lambda t: look_alike(question, t, quotes))
        if HEED:
            text = step(steps, "heeded", text, heeded=lambda t: cites.plain(heeded(t, cites.shown_in(given))))
        if CHECK:
            before = text
            text = step(steps, "checked", text, checked=lambda t: cites.plain(checked(chat, question, t, cites.shown_in(given))))
            if trace and text != before:
                yield {"unchecked": done(before, sources, SKIP)["text"]}  # with the markers as the user would have seen them
    if not docs:
        text = step(steps, "someone_else", text, someone_else=lambda t: someone_else(question, t, [q for _, q, _ in quotes]))
        text = step(steps, "something_else", text, something_else=lambda t: something_else(question, t, sources))
        text = step(steps, "not_for", text, not_for=lambda t: not_for(question, t, sources, quotes, document))
    near, how = closest(text, sources, quotes, question=question) if not docs else ([], "")
    finished = done(text, sources, SKIP) | {"denied": denied(text)} | ({"steps": steps} if trace else {})
    if not docs and "also_dated" not in SKIP:
        finished["text"] = also_dated(finished["text"], finished["citations"], lambda doc: store.db.execute("SELECT coalesce(dated, '') FROM docs WHERE id = ?", (doc,)).fetchone()[0])
    if not docs and "note_marks" not in SKIP:
        finished["text"] = note_marks(finished["text"])
    if read_only and finished["denied"]:  # ux-7 student: "your documents don't say this", and nothing told that one document had not been searched
        used, out = store.db.execute("SELECT coalesce(sum(read = 1), 0), coalesce(sum(read = 0), 0) FROM docs WHERE status = 'done'").fetchone()
        bare = re.fullmatch(r"\W*(?:your|the) documents (?:do not|don't) say this\W*", finished["text"], re.I)
        if out and bare and "not_searched" not in SKIP:  # ux-8 student: the line below the answer was not enough, "your documents don't say this" is too flat when one was not searched
            finished["text"] = f"I could not find {sought(question)} in the {f'{used} documents' if used != 1 else 'one document'} that {'were' if used != 1 else 'was'} searched. The pages that came closest were read. " + (
                f"{out} more {'is' if out == 1 else 'are'} left out of answers and {'was' if out == 1 else 'were'} not searched.")
        else:
            finished |= {"searched_docs": used, "left_out_docs": out} if out else {}
    if near:
        said = {}
        for n, quote, kind in quotes:
            said.setdefault(n, (quote, kind))
        finished |= {"closest": [sources.link(n) | ({"says": said[n][0][:600], "kind": said[n][1]} if said.get(n, ("",))[0] else {}) for n in near], "searched": how}
    yield {"done": finished}
