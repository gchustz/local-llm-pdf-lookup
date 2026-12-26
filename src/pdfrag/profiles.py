"""Which models the app can use, and how each one is run. A model is a choice, not part of the design: each one that has been tested has a profile
in profiles.json (its name, what was measured, the memory it needs, its context sizes, how it is shown pictures, its prompt rules), and models.json
pins its files. To add a model, add both and measure it; no code names a model."""
import json
import pathlib

HERE = pathlib.Path(__file__).parent
PROFILES = json.loads((HERE / "profiles.json").read_text(encoding="utf-8"))


def default(kind):
    """kind: "chat" or "search"."""
    return next(m for m, p in PROFILES[kind].items() if p.get("default"))


def chosen(kind, wanted=""):
    """The model of that kind that the setting names, or the default when the setting names none that has a profile."""
    return wanted if wanted in PROFILES[kind] else default(kind)


def of(kind, model):
    """The profile of a model, found by its id (the name of its folder); the default's when the model has none, so that older tools go on working."""
    return PROFILES[kind].get(model) or PROFILES[kind][default(kind)]


def level(profile, ctx, free_mib, usable=None, strict=False):
    """How the chat model runs: the first of its levels that leaves its spare memory on the card, with the context that the setting allows (ctx)
    but no more than the level's own limit. free_mib: what the app has on the card, None where that can't be asked. Without room for any level
    the lightest one is tried, and starting it may fail; with strict (a Mac, where the card's memory is the computer's), None instead, so that
    nothing is started that would make the computer swap. need_mib of a level (args: its other llama-server options, such as a smaller cache) is
    what all our servers took at most, measured with 16,384 tokens of context while documents were added and questions answered; a level without
    it is taken as fitting. A level may run another file of the same model ("model": its folder in models.json); usable(level) leaves out the
    levels that can't run here, such as those whose files are not downloaded. A level that swaps (see swapping()) is chosen only when no
    other level fits and the card can be asked, never on a Mac (strict), so the choice stays as it was wherever another level fits; before, an
    8 GB card got the lightest level, which did not fit, and answers never came (0.2.1 on the Linux T1000, where q3swap peaked at 7,037 MiB).
    named() gives any level by name."""
    levels = profile.get("levels") or [{"name": "only", "picture_args": profile.get("picture_args", [])}]
    sized = [{**x, "ctx": min(ctx, x.get("ctx", ctx))} for x in levels if usable is None or usable(x)]
    turns, sized = [x for x in sized if swapping(x)], [x for x in sized if not swapping(x)]
    if free_mib is None:
        return sized[0] if sized else None
    fits = lambda x: x.get("need_mib") is None or x["need_mib"] + profile.get("spare_mib", 0) <= free_mib
    found = next(filter(fits, sized), None)
    if found or strict:
        return found
    return next(filter(fits, turns), sized[-1] if sized else None)


def swapping(level):
    """The settings of a level that takes turns on the card, or None: "swap": {"ctx": n} runs the server with the part that reads pictures and a
    context of n tokens while documents wait to be described, and without that part, with the level's own context, to answer. Nothing runs on
    the processor, for small cards (an 8 GB T1000 shared with other programs, 2026-12-17); answers don't send pictures (plain.LOOK = 0)."""
    return level.get("swap")


def describer(profile):
    """Another chat profile that reads pictures while documents are added, when this profile writes answers only (no mmproj), or None."""
    return profile.get("describer")


def fits(profile, room_mib, usable=None, turns=False):
    """Whether at least one non-swapping level of this profile fits in room_mib (or room_mib is unknown). turns: count the levels that take turns on
    the card too, as level() may choose one when nothing else fits; for what the settings say runs here, never for choosing a model (best_fit)."""
    if room_mib is None:
        return bool(profile.get("default"))
    levels = profile.get("levels") or [{"name": "only"}]
    sized = [x for x in levels if (turns or not swapping(x)) and (usable is None or usable(x))]
    return any(x.get("need_mib") is None or x["need_mib"] + profile.get("spare_mib", 0) <= room_mib for x in sized)


def best_fit(kind, room_mib, usable_of=None):
    """The highest-tier recommended profile of this kind that fits room_mib, falling back to the default."""
    ok = [(p.get("tier", 0), m) for m, p in PROFILES[kind].items()
          if p.get("recommended", p.get("default")) and fits(p, room_mib, usable_of(m) if usable_of else None)]
    return max(ok)[1] if ok else default(kind)


def named(profile, name, ctx):
    """The level of that name, as level() would give it: for measuring one level by itself."""
    for x in profile.get("levels") or []:
        if x["name"] == name:
            return {**x, "ctx": min(ctx, x.get("ctx", ctx))}
    raise KeyError(f"no level {name!r}: {[x['name'] for x in profile.get('levels') or []]}")


def files(manifest, model):
    """(the model file, the file for pictures or None) of a model in models.json."""
    names = [f["name"] for f in manifest[model]["files"]]
    return next(n for n in names if "mmproj" not in n), next((n for n in names if "mmproj" in n), None)
