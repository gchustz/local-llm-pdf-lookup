"""Check the [n] in an answer against the passages that the model was shown, and put right what is clearly wrong."""
import re

from .evidence import words
from .search import STOP

NUMBER = re.compile(r"\d")
PAGES = re.compile(r"[,;]?\s*\b(?:pages?|pp?\.)\s*\d+(?:\s*(?:-|–|to|and)\s*\d+)?", re.I)
CITED = re.compile(r"([^\[\]]+?)((?:\s*\[\d+(?:\s*,\s*\d+)*\])+)")
NORM = str.maketrans({
    "\u2010": "-",  # hyphen
    "\u2011": "-",  # non-breaking hyphen
    "\u2012": "-",  # figure dash
    "\u00a0": " ",  # no-break space
    "\u202f": " ",  # narrow no-break space
    "\u2007": " ",  # figure space
})


# the start of a sentence that a page break cut stands before the next page's text, but the page before holds it (historical-09 in g39: the fund's total led to
# the coupon on the next page)
FOOT = re.compile(r"\(from the foot of page \d+: (?:[^()]|\([^()]*\))*\) ?")


def shown_in(given):
    """What stood under each number in the prompt, with the line that names the document, its date and the page."""
    heads = list(re.finditer(r"^\[(\d+)\] \"", given, re.M))
    out = {}
    for h, end in zip(heads, [*(x.start() for x in heads[1:]), len(given)]):
        out[int(h[1])] = out.get(int(h[1]), "") + " " + FOOT.sub("", given[h.end() - 1:end])
    return out


def weighed(text):
    """The words that a sentence can be recognised by, without endings, and what each is worth: an amount or a code says most."""
    worth = lambda w: 1 if not NUMBER.search(w) else 3 if len(w) < 5 else 4
    return {w if NUMBER.search(w) else w[:5]: worth(w) for w in words(re.sub(r"\[\d+\]", " ", text)) if len(w) > 1 and w not in STOP or NUMBER.search(w)}


def plain(text):
    """Normalise look-alike hyphens/spaces and citation brackets: [10, page 3], [Passage 10; passage 12, p. 4], and 【1】 become [10] and [10][12] without doubling."""
    text = text.translate(NORM)

    def lenticular(m):
        head = re.sub(r":\d+", "", m[1].split("\u2020", 1)[0])
        head = re.sub(r"\bpassages?\b", " ", PAGES.sub("", head), flags=re.I)
        ns = list(dict.fromkeys(re.findall(r"\d+", head)))
        return (" " + "".join(f"[{n}]" for n in ns)) if ns else ""

    text = re.sub(r"[ \t]*\u3010([^\u3010\u3011\n]{1,80})\u3011", lenticular, text)

    def fix(m):
        rest = re.sub(r"\bpassages?\b", " ", PAGES.sub("", m[1]), flags=re.I)
        return "".join(f"[{n}]" for n in re.findall(r"\d+", rest)) if re.fullmatch(r"(?:\s|\d|[,;]|and)*\d(?:\s|\d|[,;]|and)*", rest) else m[0]

    text = re.sub(r"\[([^\[\]\n]{1,80})\](?!\()", fix, text)
    # Collapse adjacent duplicate/spaced markers like [1] [1] or [1][1] -> [1]
    text = re.sub(r"(\[\d+\](?:[ \t]*\[\d+\])+)", lambda m: "".join(f"[{n}]" for n in dict.fromkeys(re.findall(r"\d+", m[1]))), text)
    # Collapse doubled markers across sentence punctuation like "foo [1]. [1]" -> "foo [1]."
    def dedup_punct(m):
        a = list(dict.fromkeys(re.findall(r"\d+", m[1])))
        b = list(dict.fromkeys(re.findall(r"\d+", m[3])))
        if set(b) <= set(a):
            return "".join(f"[{n}]" for n in a) + m[2]
        return m[0]
    text = re.sub(r"((?:\[\d+\])+)([.!?])[ \t]+((?:\[\d+\])+)[.!?]?(?=$|[\s\n])", dedup_punct, text)
    return text


RARE = 1  # 1: a word counts less the more of the shown passages hold it ("10" that is also "10 cm" elsewhere; g23 home-04 kept the wrong page)


def mend(text, shown, enough=0.6, clearly=0.25):
    """Move a citation to the passage that its sentence was written from, if the cited one clearly isn't and that one clearly is.

    The model is mostly right about where it read something, so in doubt its citation stays."""
    text = plain(text)
    if not shown:
        return text
    have = {n: set(weighed(t)) for n, t in shown.items()}
    held = {}
    for ws in have.values():
        for w in ws:
            held[w] = held.get(w, 0) + 1

    def fix(m):
        claim, cites = m[1], list(dict.fromkeys(int(n) for n in re.findall(r"\d+", m[2])))
        known, want = [n for n in cites if n in have], weighed(claim)
        words_in = sum(want.values())  # how much the sentence says, before the rarity weights
        raw_want = want
        raw = lambda n: sum(v for w, v in raw_want.items() if w in have[n]) / words_in if words_in else 0
        raw_of = lambda ns: sum(v for w, v in raw_want.items() if any(w in have[n] for n in ns)) / words_in if words_in else 0
        if RARE:
            want = {w: v / held.get(w, 1) for w, v in want.items()}
        total = sum(want.values())
        share = lambda ns: sum(v for w, v in want.items() if any(w in have[n] for n in ns)) / total
        if words_in >= 4:
            best = max(have, key=lambda n: share([n]))
            if raw(best) >= enough and share([best]) - (share(known) if known else 0) >= clearly and not (known and raw_of(known) >= enough):
                known = [best]
        elif words_in >= 2 and not (known and share(known)):  # a few words: only if the cited passage has none of them and a single one has them all
            all_of_it = [n for n in have if share([n]) == 1]
            known = all_of_it if len(all_of_it) == 1 else known
        return claim.rstrip() + " " + "".join(f"[{n}]" for n in known) if known else claim.rstrip()
    out = CITED.sub(fix, text)
    if not re.search(r"\[\d+\]", out) and sum((want := weighed(out)).values()) >= 4:  # it has left all of them out
        share = lambda n: sum(v for w, v in want.items() if w in have[n]) / sum(want.values())
        if share(best := max(have, key=share)) >= enough:
            first, stop, rest = out.partition("\n")
            out = f"{first.rstrip()} [{best}]{stop}{rest}"
    return out
