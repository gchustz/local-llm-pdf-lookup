"""Which document in the library is out of date because another one replaces or changes it. Comes from the cards that enrich.py fills in."""
import json
import re

MARKS = {"first", "second", "third", "fourth", "fifth", "1st", "2nd", "3rd", "4th", "5th", "edition", "ed", "edn", "rev", "revision", "revised", "version", "issue",
         "dated", "of", "the", "and", "for", "to", "a", "an", "in", "no", "section", "january", "february", "march", "april", "may", "june", "july", "august",
         "september", "october", "november", "december"}


def split(title):
    """The words that name a document, and the marks that tell its editions apart."""
    words = re.findall(r"[^\W_]+(?:\.\d+)*", title.casefold().replace("'s", ""))
    core = {w for w in words if w not in MARKS and not re.fullmatch(r"v?\d+(?:\.\d+)*", w)}
    return core, {w.lstrip("v") for w in words if re.fullmatch(r"v?\d+(?:\.\d+)*", w)} | {w for w in words if w in ("first", "second", "third", "fourth", "fifth")}


def outdated(store):
    """{doc: (newer doc, whole)}: whole is true for an older edition, false when the newer document only changes parts of it."""
    rows = store.db.execute("SELECT id, title, dated, card FROM docs WHERE status = 'done'").fetchall()
    newer = [(i, t, d, json.loads(c)["replaces"]) for i, t, d, c in rows if c and '"replaces": ""' not in c]
    out = {}
    for new, title, dated, said in sorted(newer, key=lambda r: r[2] or ""):  # of several newer editions the last one counts
        (want, marks), (same, mine) = split(said), split(title)
        best = 0, None
        for old, name, when, _ in rows:
            core, its = split(name)
            if old == new or not core or not want or (dated and when and when[:len(dated)] >= dated[:len(when)]):
                continue
            if len(core & same) >= 0.8 * len(core | same):  # the same title: every older edition is out of date
                if (dated and when) or (marks & its) - mine:
                    out[old] = new, True
            elif len(want & core) / len(want) > max(best[0], 0.59):
                best = len(want & core) / len(want), old
        if best[1] and best[1] not in out:
            out[best[1]] = new, False
    return out
