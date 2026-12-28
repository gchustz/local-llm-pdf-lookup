"""TTRPG domain pack: entity schemas, parsers and lookup for stat blocks, spells, magic items, random tables, locations and NPC rosters.

Plugs into the core Pack interface without special cases in the core. Works across text, two-column and scanned (OCR / Markdown) layouts.
"""
import dataclasses
import difflib
import json
import re

from . import Pack as BasePack

# --- Normalization and tokenization helpers ---

_US_SPELLING = {
    "armour": "armor",
    "rumour": "rumor",
    "rumours": "rumors",
    "harbour": "harbor",
    "harbours": "harbors",
    "harbourmaster": "harbormaster",
    "colour": "color",
    "favour": "favor",
    "vigour": "vigor",
    "honour": "honor",
    "parlour": "parlor",
    "neighbours": "neighbors",
    "neighbour": "neighbor",
}

_STOP = frozenset(
    "a an and are as at be been by can could did do does for from get got had has have he her here him his how i "
    "if in into is it its just me more most my no not of on or our out over say says see she should so some tell "
    "than that the their them then there these they thing things this those to too up us use very was we were what "
    "when where which who whom whose why will with would you your w stats stat statblock statblocks block book books "
    "pdf pdfs page pages library document documents actually really give gives info details quick rundown vs versus".split()
)

_SCHOOLS = frozenset(
    "abjuration conjuration divination enchantment evocation illusion necromancy transmutation "
    "protective universal".split()
)

_CREATURE_TYPES = frozenset(
    "aberration beast celestial construct dragon elemental fey fiend giant humanoid monstrosity ooze plant undead "
    "hag ghoul ghost wight skeleton zombie vampire lich demon devil goblin orc troll ogre dragon wyrm crab hound "
    "sprite mimic swarm revenant".split()
)

_RARITIES = ("very rare", "uncommon", "legendary", "artifact", "artefact", "common", "rare")

_DIE_RE = re.compile(r"\b(\d*d(?:[1lI][0O][0O]|[1lI][0O]|[1lI]2|2[0O]|3[0O]|4|6|8|%)|2d6|3d6)\b", re.I)
_ROLL_CELL_RE = re.compile(r"^\s*(\d{1,3}(?:\s*[-–—]\s*\d{1,3})?)\s*$")
_ROLL_ITEM_RE = re.compile(r"^\s*(?:[•*]\s*)?(\d{1,3}(?:\s*[-–—]\s*\d{1,3})?)\s*[.):\-–—]\s+(.+)$")
_BARE_ROLL_RE = re.compile(r"^\s*(\d{1,3})\s+([A-Z\"'“‘].{10,})$")
_STD_DICE = (4, 6, 8, 10, 12, 20, 100)


def _norm_die(raw):
    """Normalize die notation, correcting OCR letter-digit confusions like dl2 -> d12 and d2O -> d20."""
    m = re.match(r"^(\d*)d(.+)$", raw.strip(), re.I)
    if not m:
        return raw.strip().lower()
    sides = m[2].translate(str.maketrans({"l": "1", "I": "1", "L": "1", "O": "0", "o": "0"}))
    return f"{m[1]}d{sides}".lower()


def _match_die(text):
    m = _DIE_RE.search(text or "")
    return _norm_die(m[1]) if m else ""


def _infer_die_from_max(max_n):
    for d in _STD_DICE:
        if max_n <= d:
            return f"d{d}"
    return f"d{max_n}"
_CR_FRAC_RE = re.compile(r"(\d+)\s*/\s*(\d+)")
_ORDINAL_LEVEL = {
    "cantrip": 0, "0": 0, "0th": 0, "zero": 0,
    "1": 1, "1st": 1, "first": 1,
    "2": 2, "2nd": 2, "second": 2,
    "3": 3, "3rd": 3, "third": 3,
    "4": 4, "4th": 4, "fourth": 4,
    "5": 5, "5th": 5, "fifth": 5,
    "6": 6, "6th": 6, "sixth": 6,
    "7": 7, "7th": 7, "seventh": 7,
    "8": 8, "8th": 8, "eighth": 8,
    "9": 9, "9th": 9, "ninth": 9,
}

_META_HEADING_RE = re.compile(
    r"^(?:introduction|preface|foreword|appendix|index|contents|table of contents|credits|about|using this|"
    r"how to|a note on|note on|notes on|notes upon|a word on|word on|a point in|reading a|rarity and|"
    r"attunement|errata|revisions|doodle|scribbled|grumpy note|dregs says|weather tip|making weather|"
    r"meeting the same|a small courtesy|traveller'?s note|first-hour notes|a brief history|from the gallery|"
    r"what brings them|the use of salt|a small point|keeping the count|taking over|on remedies|"
    r"dealing with|her terms|tactics|overview|back to|if .+ is lost|getting .+ loose|a favour from|"
    r"opening the|how the .+ fights|what'?s got into|an audience|a nasty piece)\b",
    re.I,
)

_GENERIC_NAME_WORDS = frozenset(
    "the of and in on at to for with from by a an new old long short big little great small dark light red black "
    "white green blue grey gray first second third last high low upper lower outer inner north south east west "
    "salt brine sea shore coast coastal harbour harbor port fen marsh swamp bog mire".split()
)

_PLACE_HEADING_RE = re.compile(
    r"\b(?:district|quarter|ward|quay|quays|dock|docks|wharf|tavern|inn|pub|alehouse|bunkhouse|taproom|lodge|"
    r"hall|chamber|room|vault|crypt|tomb|chapel|church|temple|shrine|cathedral|abbey|monastery|"
    r"tower|keep|castle|fort|fortress|gate|bridge|square|plaza|lane|alley|street|road|walk|close|steps|rise|"
    r"market|bazaar|smithy|forge|lighthouse|beacon|village|town|city|settlement|dungeon|loft|cellar|basin|"
    r"creek|shoals|sluice|outer\s+bar|pier|jetty|slip|watchhouse)\b",
    re.I,
)

_LOCATION_WORDS_RE = re.compile(
    r"\b(?:district|quarter|ward|quay|quays|dock|docks|wharf|harbou?r|port|town|village|city|settlement|"
    r"tavern|inn|pub|alehouse|bunkhouse|taproom|lodge|hostel|"
    r"hall|chamber|room|vault|crypt|tomb|chapel|church|temple|shrine|cathedral|abbey|monastery|"
    r"tower|keep|castle|fort|fortress|gate|bridge|square|plaza|lane|alley|street|road|walk|close|steps|rise|"
    r"market|bazaar|shop|smithy|forge|mill|lighthouse|beacon|island|isle|"
    r"forest|cavern|cave|grotto|lair|dungeon|loft|cellar|basin|creek|pier|jetty|slip|watchhouse|crane)\b",
    re.I,
)

_LOCATION_SECTION_RE = re.compile(
    r"\b(?:districts?|taverns?|lodging|inns?|locations?|places?|settlements?|landmarks?|geography|areas?|"
    r"rooms?|dungeon|crypts?|keyed|gazetteer|wharfage)\b",
    re.I,
)

_NPC_SECTION_RE = re.compile(
    r"\b(?:npcs?|roster|notable\s+(?:npcs?|folk|people|figures|residents|inhabitants)|cast|characters?|personalities|"
    r"dramatis|field\s+profiles|passing\s+faces|who'?s\s+who)\b",
    re.I,
)

_STAT_SUBHEAD_RE = re.compile(
    r"^(?:traits?|features?|actions?|bonus actions?|reactions?|legendary actions?(?: options?)?|"
    r"lair actions?|regional effects?|spellcasting|innate spellcasting|mythic actions?|"
    r"special abilities|rights of the household)\b",
    re.I,
)

_STAT_LINE_RE = re.compile(  # a line of a stat block or a spell that is short and bold enough to look like a heading
    r"^(?:(?:armou?r class|ac|hit points|hp|speed|challenge(?: rating)?|cr|proficiency bonus|initiative)\s*[:=]?\s*[+-]?\d|"
    r"(?:saving throws|skills)\b.*[+-]\d|senses\s*[:=]?\s*(?:darkvision|blindsight|truesight|tremorsense|passive)|"
    r"languages\s*[:=]?\s*(?:common|understands|telepathy|any|all|[-–—])|(?:damage|condition) (?:immunities|resistances|vulnerabilities)\s*[:=]?\s*\w|"
    r"(?:casting time|range|components?|duration)\s*[:=]|"
    r"str\W+(?:\d+\W+(?:[+-]?\d+\W+)?)?dex\b)",
    re.I,
)

_EXPAND = (
    (re.compile(r"\bcr\s*(\d+/\d+|\d+)\b", re.I), lambda m: f"CR {m[1]} Challenge Rating {m[1]}"),
    (re.compile(r"\bac\b", re.I), lambda _: "AC Armor Class Armour Class"),
    (re.compile(r"\bhp\b", re.I), lambda _: "HP Hit Points"),
    (re.compile(r"\bdc\b", re.I), lambda _: "DC Difficulty Class save"),
    (re.compile(r"\bgp\b", re.I), lambda _: "gp gold pieces"),
    (re.compile(r"\bsp\b", re.I), lambda _: "sp silver pieces"),
    (re.compile(r"\bcp\b", re.I), lambda _: "cp copper pieces"),
    (re.compile(r"\bstatblo?c?ks?\b", re.I), lambda _: "stat block"),
    (re.compile(r"\bdmg\b", re.I), lambda _: "damage"),
    (re.compile(r"\bpcs?\b", re.I), lambda _: "party characters adventurers"),
    (re.compile(r"\bbbeg\b", re.I), lambda _: "boss villain"),
    (re.compile(r"\blvl\.?\s*(\d+)\b", re.I), lambda m: f"level {m[1]}"),
    (re.compile(r"\bswamp\s+hag\b|\bswamp\s+crone\b", re.I), lambda _: "hag crone fen marsh"),
)

_SPELL_VARIANTS = {
    "rumor": "rumour",
    "rumors": "rumours",
    "rumour": "rumor",
    "rumours": "rumors",
    "armor": "armour",
    "armour": "armor",
    "harbor": "harbour",
    "harbors": "harbours",
    "harbour": "harbor",
    "harbours": "harbors",
    "harbormaster": "harbourmaster",
    "harbourmaster": "harbormaster",
}

_ABILITY_EXPAND = {
    "str": "Strength",
    "dex": "Dexterity",
    "con": "Constitution",
    "int": "Intelligence",
    "wis": "Wisdom",
    "cha": "Charisma",
}


def _norm(text):
    s = (text or "").casefold()
    s = s.replace("\u2019", "'").replace("\u2018", "'").replace("\u2013", "-").replace("\u2014", "-").replace("\u2212", "-")
    s = re.sub(r"'s\b", "", s)
    s = re.sub(r"['`]", "", s)
    parts = re.findall(r"[a-z0-9]+(?:/[a-z0-9]+)?", s)
    return " ".join(_US_SPELLING.get(p, p) for p in parts)


def _tokens(text, drop_stop=True):
    ts = _norm(text).split()
    return [t for t in ts if not drop_stop or (t not in _STOP and len(t) > 1 or t.isdigit())]


def _row_text(row):
    return "| " + " | ".join(str(c).replace("|", "/") for c in row) + " |"


def _table_text(rows):
    return "\n".join(_row_text(r) for r in rows)


def _block_text(b):
    return _table_text(b.rows) if b.kind == "table" else (b.text or "")


def _union_box(boxes):
    valid = [list(b) for b in boxes if b and any(v != 0 for v in b)]
    if not valid:
        return [0.0, 0.0, 0.0, 0.0]
    return [
        min(b[0] for b in valid),
        min(b[1] for b in valid),
        max(b[2] for b in valid),
        max(b[3] for b in valid),
    ]


def _clean_name(name):
    s = " ".join((name or "").split()).strip()
    s = re.sub(r"^(?:Table\s+[A-Z0-9.-]+\s*[:.]\s*)", "", s, flags=re.I)
    s = re.sub(r"^(?:New\s+spell|Spell|Monster|Creature|Specimen\s+Entry|Harbour\s+Nuisance|Harbor\s+Nuisance)\s*[•:\-–—]\s*", "", s, flags=re.I)
    s = re.sub(r"\s*[·•|]\s*(?:Tiny|Small|Medium|Large|Huge|Gargantuan)\b.*$", "", s, flags=re.I)
    s = re.sub(r",\s*(?:essentials|stat\s*block|stats|overview)$", "", s, flags=re.I)
    return s.strip(" :;.,-–—•")


def _parse_cr(text):
    s = str(text or "").strip()
    if m := _CR_FRAC_RE.search(s):
        num, den = int(m[1]), int(m[2])
        if den:
            return round(num / den, 4), f"{num}/{den}"
    if m := re.search(r"\b(\d+(?:\.\d+)?)\b", s):
        val = float(m[1])
        return val, m[1]
    return None, ""


def _parse_int(text):
    m = re.search(r"(\d[\d,]*)", str(text or ""))
    return int(m[1].replace(",", "")) if m else None


def _parse_abilities(text):
    out = {}
    for ab in ("str", "dex", "con", "int", "wis", "cha"):
        if m := re.search(rf"\b{ab}\s*[:=]?\s*(\d{{1,2}})\b", text, re.I):
            val = int(m[1])
            if 1 <= val <= 30:
                out[ab] = val
    return out


def _extract_dcs(text):
    return sorted({int(m) for m in re.findall(r"\bDC\s*(\d{1,2})\b", text, re.I)})


def _extract_gp(text):
    if m := re.search(r"(\d[\d,]*(?:\.\d+)?)\s*(?:gp|gold\s+(?:pieces?|crowns?|coins?))\b", text, re.I):
        num = float(m[1].replace(",", ""))
        return (int(num) if num.is_integer() else num), m[0]
    return None, ""


def _infer_table_category(title, header_text, body_text):
    blob = f"{title} {header_text}".casefold()
    if any(w in blob for w in ("encounter", "monster", "creature", "wandering")):
        return "encounter"
    if any(w in blob for w in ("rumour", "rumor", "gossip", "heard", "whisper")):
        return "rumour"
    if any(w in blob for w in ("weather", "sky", "wind", "storm", "squall", "sea")):
        return "weather"
    if any(w in blob for w in ("tavern", "inn", "pub", "known for", "what's wrong", "first word")):
        return "tavern"
    if any(w in blob for w in ("npc", "name", "quirk", "sailor", "scoundrel", "surname", "barfl")):
        return "npc"
    if any(w in blob for w in ("loot", "treasure", "trinket", "hoard", "item", "relic")):
        return "loot"
    if any(w in blob for w in ("hook", "quest", "job", "patron", "plot")):
        return "hook"
    low = body_text[:400].casefold()
    if "rumour" in low or "rumor" in low:
        return "rumour"
    if "weather" in low or "fog" in low or "squall" in low:
        return "weather"
    return "misc"


def _is_die_header(cell):
    s = " ".join((cell or "").split()).strip()
    return bool(_DIE_RE.search(s) or re.fullmatch(r"roll(?:\s*\([^)]+\))?|#", s, re.I))


def _find_preceding_title(blocks, idx, allow_heading=True):
    """Nearest short caption, lead text line, or heading directly above block idx."""
    for j in range(idx - 1, max(-1, idx - 4), -1):
        b = blocks[j]
        if b.kind == "table":
            break
        t = " ".join((b.text or "").split()).strip()
        if not t:
            continue
        if b.kind in ("caption", "heading"):
            if b.kind == "heading" and not allow_heading:
                break
            return t, j
        if b.kind == "text" and len(t) <= 110 and not t.endswith((".", "!", "?")):
            return t, j
        break
    return "", -1


def _section_before(blocks, idx):
    """Most recent heading texts above idx: (nearest_h2_or_h1, nearest_any)."""
    major, near = "", ""
    for j in range(idx - 1, -1, -1):
        b = blocks[j]
        if b.kind == "heading" and (b.text or "").strip():
            t = " ".join(b.text.split())
            if not near:
                near = t
            if b.level <= 2 and not major:
                major = t
                break
    return major, near


# --- Stat block parsing ---

def _statblock_fields(text, kv=None):
    """Extract structured stat block fields from text and optional key-value dict."""
    kv = kv or {}
    data = {}

    def get_kv(*keys):
        for k, v in kv.items():
            kl = k.casefold().strip()
            for want in keys:
                if kl == want or kl.startswith(want + " "):
                    return v
        return ""

    cr_raw = get_kv("challenge rating", "challenge", "cr")
    if not cr_raw:
        if m := re.search(r"(?:Challenge\s*Rating|Challenge|CR)\s*[:=]?\s*(\d+/\d+|\d+(?:\.\d+)?)", text, re.I):
            cr_raw = m[1]
    cr_val, cr_txt = _parse_cr(cr_raw)
    if cr_val is not None:
        data["cr"] = cr_val
        data["cr_text"] = cr_txt

    ac_raw = get_kv("armor class", "armour class", "ac")
    if not ac_raw:
        if m := re.search(r"(?:Armou?r\s*Class|\bAC)\s*[:=]?\s*(\d+(?:\s*\([^)\n]{1,60}\))?)", text, re.I):
            ac_raw = m[1]
    if ac_raw:
        ac_int = _parse_int(ac_raw)
        if ac_int is not None:
            data["ac"] = ac_int
            data["ac_text"] = ac_raw.strip()

    hp_raw = get_kv("hit points", "hp")
    if not hp_raw:
        if m := re.search(r"(?:Hit\s*Points|\bHP)\s*[:=]?\s*(\d+(?:\s*\([^)\n]{1,40}\))?)", text, re.I):
            hp_raw = m[1]
        elif m := re.search(r"\bHD\s*[:=]?\s*\d+[^(\n]{0,15}\((\d+)\s*hp\)", text, re.I):
            hp_raw = m[1]
    if hp_raw:
        hp_int = _parse_int(hp_raw)
        if hp_int is not None:
            data["hp"] = hp_int
            data["hp_text"] = hp_raw.strip()

    type_raw = get_kv("size/type", "type", "kind", "creature type")
    size_raw = get_kv("size")
    if not type_raw:
        if m := re.search(r"(?:Size/Type|Type|Kind)\s*[:=]\s*([^\n|]{3,60}?)(?=\s+(?:Challenge|CR|Armou?r|AC|Hit|HP|Speed|Alignment|Abilities|Senses)\b|$)", text, re.I):
            type_raw = m[1].strip(" ,;")
        elif m := re.search(
            r"\b(Tiny|Small|Medium|Large|Huge|Gargantuan)\s+"
            r"(aberration|beast|celestial|construct|dragon|elemental|fey|fiend|giant|humanoid|monstrosity|ooze|plant|undead)([^.\n]{0,40})",
            text, re.I,
        ):
            size_raw = size_raw or m[1]
            type_raw = f"{m[1]} {m[2]}{m[3]}".strip(" ,;")
    if size_raw and type_raw and size_raw.casefold() not in type_raw.casefold():
        type_raw = f"{size_raw} {type_raw}"
    if type_raw:
        data["type"] = type_raw.strip()
        if ms := re.search(r"\b(Tiny|Small|Medium|Large|Huge|Gargantuan)\b", type_raw, re.I):
            data["size"] = ms[1].capitalize()

    speed_raw = get_kv("speed", "movement", "mv")
    if not speed_raw:
        if m := re.search(r"\bSpeed\s*[:=]?\s*([^\n|]{3,70}?)(?=\s+(?:Ability\s+Scores|Abilities|Attributes|STR|Str|Saves|Skills|Senses|Attacks|Damage|Immunities|Vulnerabilit|Habitat|Environment|Special|Alignment|Challenge|CR)\b|$)", text, re.I):
            speed_raw = m[1].strip(" ,;")
    if speed_raw:
        data["speed"] = speed_raw.strip()

    ab = _parse_abilities(get_kv("abilities", "attributes", "stats") or text)
    if len(ab) >= 3:
        data["abilities"] = ab

    dcs = _extract_dcs(text)
    if dcs:
        data["dcs"] = dcs

    hab = get_kv("habitat", "environment")
    if not hab:
        if m := re.search(r"\b(?:Habitat|Environment)\s*[:=]\s*([^\n|]{3,80}?)(?=\s+(?:Treasure|Organization|Challenge|CR|Alignment)\b|$)", text, re.I):
            hab = m[1].strip(" ,;")
    if hab:
        data["habitat"] = hab.strip()

    low = text.casefold()
    data["has_legendary"] = bool(re.search(r"\blegendary\s+(?:action|resistance)", low))
    data["has_lair"] = bool(re.search(r"\blair\s+action", low))
    return data


def _is_statblock_text(text):
    """True when text has clear TTRPG stat block markers (not ordinary prose)."""
    core = 0
    if re.search(r"\b(?:Challenge\s*Rating|Challenge\s+\d|CR\s*[:=]?\s*(?:\d+/\d+|\d+))\b", text, re.I):
        core += 1
    if re.search(r"\b(?:Armou?r\s*Class|AC\s*[:=]?\s*\d{1,2})\b", text, re.I):
        core += 1
    if re.search(r"\b(?:Hit\s*Points|HP\s*[:=]?\s*\d+|\bHD\s*[:=]?\s*\d+)\b", text, re.I):
        core += 1
    if len(_parse_abilities(text)) >= 5:
        core += 1
    if core == 0:
        return False
    if core >= 2:
        return True
    # 1 core signal + supporting stat fields
    extra = sum(
        bool(re.search(pat, text, re.I))
        for pat in (
            r"\bSpeed\s*[:=]?\s*\d+",
            r"\b(?:Size/Type|Type|Kind)\s*[:=]\s*(?:Tiny|Small|Medium|Large|Huge|Gargantuan|Fey|Undead|Human|Beast|Monstrosity|Construct|Fiend|Dragon|Aberration|Elemental|Giant|Ooze|Plant|Celestial)",
            r"\b(?:Attacks?|Actions?|Senses|Immunities|Saves|Skills|Vulnerability|Special|Traits?)\s*[:=]",
            r"\b(?:Tiny|Small|Medium|Large|Huge|Gargantuan)\s+(?:aberration|beast|celestial|construct|dragon|elemental|fey|fiend|giant|humanoid|monstrosity|ooze|plant|undead)\b",
        )
    )
    return extra >= 2


def _plain_stat_lines(blocks):
    """The same blocks, with the stat lines among the headings as text, so that they don't end the block of their creature or spell."""
    return [dataclasses.replace(b, kind="text") if b.kind == "heading" and _STAT_LINE_RE.match(" ".join((b.text or "").split())) else b for b in blocks]


def _before_actions(blocks, i):
    """Is this paragraph, as "Patient. It can stay still for days", followed by the Actions of the same creature?"""
    after = next((b for b in blocks[i:] if b.kind not in ("text", "item")), None)
    return after is not None and after.kind == "heading" and bool(_STAT_SUBHEAD_RE.match(" ".join((after.text or "").split())))


def _collect_statblock_tail(blocks, start_idx, base_level, budget=2400):
    """Collect trailing stat/action/trait/legendary/lair blocks belonging to the same creature."""
    out = []
    used = 0
    i = start_idx
    while i < len(blocks) and used < budget:
        b = blocks[i]
        if b.kind == "table":
            # Stop at a new unrelated table, unless it's a tiny ability score table
            hdr = " ".join(b.rows[0]).casefold() if b.rows else ""
            scores = out and all(re.fullmatch(r"[\d\s()+–−-]*", c or "") for r in b.rows for c in r)
            if not scores and not ({"str", "dex", "con"}.issubset(set(re.findall(r"[a-z]+", hdr)))):
                break
            t = _table_text(b.rows)
            out.append((i, b, t))
            used += len(t)
            i += 1
            continue
        if b.kind == "heading":
            ht = " ".join((b.text or "").split())
            if _STAT_SUBHEAD_RE.match(ht):
                out.append((i, b, ht))
                used += len(ht)
                i += 1
                continue
            break
        if b.kind == "figure":
            break
        t = (b.text or "").strip()
        if not t:
            i += 1
            continue
        is_stat_para = (
            _is_statblock_text(t)
            or bool(re.match(r"^(?:Tiny|Small|Medium|Large|Huge|Gargantuan)\s+(?:aberration|beast|celestial|construct|dragon|elemental|fey|fiend|giant|humanoid|monstrosity|ooze|plant|undead)\b", t, re.I))
            or bool(re.match(r"^(?:Size|Type|Kind|Challenge|CR|Armou?r|AC|Hit\s*Points|HP|Speed|Abilities|Attributes|STR|Saves?|Saving\s+Throws?|Skills?|Damage|Condition|Immunities|Resistances|Vulnerabilit|Senses|Languages?|Attacks?|Multiattack|Melee|Ranged|Special|Traits?|Actions?|Legendary|Lair|Spell|Gear|Equipment|Habitat|Environment|Treasure|Alignment|Organization)\b", t, re.I))
            or bool(re.search(r"\b(?:DC\s*\d+|to hit|bludgeoning|piercing|slashing|necrotic|cold damage|fire damage|poison damage|lair action|legendary action|legendary resistance|saving throw|As an action)\b", t, re.I))
        )
        if not is_stat_para:
            # Allow one short flavour/tactics line only if inside a stat subheading (like Actions)
            if out and (out[-1][1].kind == "heading" or _before_actions(blocks, i)) and len(t) < 600:
                pass
            else:
                break
        if used + len(t) > budget and out:
            break
        out.append((i, b, t))
        used += len(t)
        i += 1
    return out


# --- Table entity parser ---

def _parse_tables(blocks):
    """Parse structured table blocks into random_table, statblock, spell, magic_item, npc, or location entities."""
    entities = []
    consumed = set()

    i = 0
    while i < len(blocks):
        b = blocks[i]
        if b.kind != "table" or not b.rows:
            i += 1
            continue

        rows = [list(r) for r in b.rows]
        boxes = [b.box]
        head = [str(c).strip() for c in rows[0]]
        head_low = [c.casefold() for c in head]
        head_joined = " ".join(head_low)
        caption = (b.text or "").strip()
        prev_title, prev_idx = _find_preceding_title(blocks, i, allow_heading=True)
        title_raw = caption or prev_title
        major_sec, near_sec = _section_before(blocks, i)

        # 1. Check for Random Table (die header or roll-range first column)
        die_match = ""
        die_col = None
        for col_idx in range(min(2, len(head))):
            if dm := _match_die(head[col_idx]):
                die_match = dm
                die_col = col_idx
                break
        if not die_match and head_low and re.fullmatch(r"roll(?:\s*\([^)]+\))?|#", head_low[0]):
            die_col = 0
            if dm := _match_die(f"{title_raw} {near_sec}"):
                die_match = dm
            else:
                die_match = f"d{max(4, len(rows) - 1)}"
        # Also detect headerless or mis-headered roll tables when col 0 has sequential roll ranges and title mentions a die/table
        if die_col is None and len(rows) >= 4:
            roll_hits = sum(1 for r in rows[1:] if r and _ROLL_CELL_RE.match(str(r[0])))
            if roll_hits >= max(3, int(0.75 * (len(rows) - 1))):
                if dm := _match_die(f"{title_raw} {near_sec} {head_joined}"):
                    die_match = dm
                    die_col = 0
                elif re.search(r"\b(?:random|encounter|rumou?r|weather|tavern|quirk|loot|treasure)\b", f"{title_raw} {near_sec} {head_joined}", re.I):
                    die_match = f"d{max(4, len(rows) - 1)}"
                    die_col = 0

        if die_col is not None and len(rows) >= 2:
            # Check if next block is a 1-2 row continuation table (e.g. row 6 split off by layout)
            if i + 1 < len(blocks) and blocks[i + 1].kind == "table" and 1 <= len(blocks[i + 1].rows) <= 2:
                nxt = blocks[i + 1]
                first_cell = str(nxt.rows[0][0]).strip() if nxt.rows[0] else ""
                if re.match(r"^\d{1,3}(?:\s*[-–—]\s*\d{1,3})?(?:\s+|$)", first_cell):
                    rows.extend([list(r) for r in nxt.rows])
                    boxes.append(nxt.box)
                    consumed.add(i + 1)

            table_txt = _table_text(rows)
            # Clean title
            col_names = [c for k, c in enumerate(head) if k != die_col and c.strip()]
            col_label = " / ".join(col_names[:2])
            if title_raw and not _META_HEADING_RE.match(title_raw):
                name = _clean_name(title_raw)
            elif near_sec and not _META_HEADING_RE.match(near_sec) and len(near_sec) <= 65:
                name = f"{_clean_name(near_sec)} ({col_label})" if col_label and col_label.casefold() not in near_sec.casefold() else _clean_name(near_sec)
            elif col_label:
                name = f"{col_label} ({die_match})"
            else:
                name = f"Random table ({die_match})"
            if die_match and die_match not in name.casefold():
                name = f"{name} ({die_match})"

            entries = []
            crs = []
            for r in rows[1:]:
                if not any(str(c).strip() for c in r):
                    continue
                roll_val = str(r[die_col]).strip() if die_col < len(r) else ""
                if not roll_val and r:
                    # Sometimes layout leaves col 0 empty and puts roll in col 0 of a merged continuation
                    m_lead = re.match(r"^(\d{1,3}(?:[-–—]\d{1,3})?)\s+(.*)", str(r[0]).strip())
                    if m_lead:
                        roll_val = m_lead[1]
                        rest = [m_lead[2]] + [str(c).strip() for c in r[1:] if str(c).strip()]
                    else:
                        rest = [str(c).strip() for c in r if str(c).strip()]
                else:
                    rest = [str(c).strip() for k, c in enumerate(r) if k != die_col and str(c).strip()]
                result_str = " | ".join(rest)
                if roll_val or result_str:
                    entries.append({"roll": roll_val, "result": result_str[:180]})
                # Record CR column if present
                for k, h in enumerate(head_low):
                    if ("cr" == h or h.startswith("cr ") or "challenge" in h) and k < len(r):
                        cv, _ = _parse_cr(r[k])
                        if cv is not None:
                            crs.append(cv)

            cat = _infer_table_category(name, head_joined, table_txt)
            data = {"die": die_match, "category": cat, "row_count": len(entries), "entries": entries[:30]}
            if crs:
                data["crs"] = sorted(set(crs))
            if title_raw and prev_idx >= 0 and blocks[prev_idx].kind in ("caption", "text"):
                full_text = f"{title_raw}\n{table_txt}"
                boxes.append(blocks[prev_idx].box)
            else:
                full_text = table_txt
            entities.append(("random_table", name, data, full_text, _union_box(boxes)))
            consumed.add(i)
            i += 1
            continue

        # 2. Key-value stat block table (2 columns: Field/Characteristic/Feature | Value/Effect)
        if len(head) == 2 and len(rows) >= 2:
            kv_pairs = [(str(r[0]).strip(), str(r[1]).strip()) for r in rows if len(r) >= 2 and str(r[0]).strip()]
            kv_dict = dict(kv_pairs)
            stat_keys = sum(
                any(k.casefold().startswith(p) for p in (
                    "cr", "challenge", "ac", "armor", "armour", "hp", "hit points", "speed",
                    "abilities", "attributes", "saves", "senses", "immunities", "attacks",
                    "multiattack", "legendary", "lair action", "kind", "type", "size", "habitat", "claw", "bite",
                ))
                for k, _ in kv_pairs
            )
            has_core_key = any(
                any(k.casefold().startswith(p) for p in ("cr", "challenge", "ac", "armor", "armour", "hp", "hit points", "lair action", "legendary"))
                for k, _ in kv_pairs
            )
            has_attack_table = (
                head_low[0] in ("feature", "attack", "trait", "ability")
                and any(re.search(r"\b(?:DC\s*\d+|to hit|\d+d\d+|poisoned|restrained|grappled)\b", v, re.I) for _, v in kv_pairs)
                and any(any(k.casefold().startswith(p) for p in ("bite", "claw", "slam", "venom", "breath", "tail", "pincer", "pack tactic", "attack")) for k, _ in kv_pairs)
            )
            if (stat_keys >= 2 and has_core_key) or (len(kv_pairs) <= 3 and any(k.casefold().startswith(("lair action", "legendary")) for k, _ in kv_pairs)) or has_attack_table:
                table_txt = _table_text(rows)
                tail = _collect_statblock_tail(blocks, i + 1, 3, budget=max(600, 2400 - len(table_txt)))
                parts = [table_txt] + [t for _, _, t in tail]
                boxes.extend(tb.box for _, tb, _ in tail)
                for idx_t, _, _ in tail:
                    consumed.add(idx_t)
                full_text = "\n".join(parts)
                name = _clean_name(title_raw) if title_raw and not _META_HEADING_RE.match(title_raw) else _clean_name(near_sec)
                if not name or _META_HEADING_RE.match(name):
                    # Try inferring from body text (e.g. "the Husk" on continuation page)
                    if m_the := re.search(r"\bthe\s+([A-Z][a-zA-Z'-]{2,}(?:\s+[A-Z][a-zA-Z'-]{2,})?)\b", full_text):
                        name = m_the[1]
                    else:
                        name = "Stat block"
                if prev_idx >= 0 and blocks[prev_idx].kind in ("caption", "text"):
                    boxes.append(blocks[prev_idx].box)
                data = _statblock_fields(full_text, kv_dict)
                entities.append(("statblock", name, data, full_text, _union_box(boxes)))
                consumed.add(i)
                i += 1
                continue

        # 3. Horizontal or multi-row stat block / CR appendix table
        has_cr_hdr = bool(re.search(r"\b(?:cr|challenge)\b", head_joined))
        has_stat_hdr = bool(re.search(r"\b(?:ac|hp|armou?r|hit points|habitat|environment|type|lure|claw|attack|pack)\b", head_joined))
        if has_cr_hdr and has_stat_hdr and len(rows) >= 2:
            # Check whether col 0 is creature name or a stat column itself
            name_col = next((k for k, h in enumerate(head_low) if any(w in h for w in ("creature", "monster", "name", "foe", "enemy", "undead", "beast"))), None)
            if name_col is None:
                # Single-creature horizontal stat table (e.g. Mudlark Ghouls: | CR | AC | HP | Claw | Pack size |)
                table_txt = _table_text(rows)
                kv_dict = {head[k]: rows[1][k] for k in range(min(len(head), len(rows[1])))}
                name = _clean_name(title_raw or near_sec) or "Creature"
                if prev_idx >= 0 and blocks[prev_idx].kind in ("caption", "text"):
                    full_text = f"{title_raw}\n{table_txt}"
                    boxes.append(blocks[prev_idx].box)
                else:
                    full_text = table_txt
                data = _statblock_fields(full_text, kv_dict)
                entities.append(("statblock", name, data, full_text, _union_box(boxes)))
            else:
                # Multi-row creature table (or 1-row summary table like Table 4.1 Drowned Lamplighter)
                header_line = _row_text(rows[0])
                has_combat_cols = bool(re.search(r"\b(?:ac|hp|armou?r|hit points)\b", head_joined))
                for r in rows[1:]:
                    if name_col >= len(r) or not str(r[name_col]).strip():
                        continue
                    cname = _clean_name(str(r[name_col]))
                    if not cname:
                        continue
                    row_txt = f"{header_line}\n{_row_text(r)}"
                    kv_dict = {}
                    for k in range(min(len(head), len(r))):
                        kv_dict[head[k]] = str(r[k]).strip()
                    data = _statblock_fields(row_txt, kv_dict)
                    # Handle merged column like "CR AC HP Lure light" -> "3 13 45 DC 13 Wis save or charmed"
                    for k, h in enumerate(head_low):
                        if k < len(r) and "cr" in h and "ac" in h and "hp" in h:
                            nums = re.match(r"^\s*(\d+/\d+|\d+)\s+(\d{1,2})\s+(\d{1,4})\b", str(r[k]))
                            if nums:
                                cv, ct = _parse_cr(nums[1])
                                if cv is not None:
                                    data["cr"], data["cr_text"] = cv, ct
                                data["ac"], data["ac_text"] = int(nums[2]), nums[2]
                                data["hp"], data["hp_text"] = int(nums[3]), nums[3]
                    if not has_combat_cols:
                        data["summary_only"] = True
                    entities.append(("statblock", cname, data, row_txt, list(b.box)))
            consumed.add(i)
            i += 1
            continue

        # 4. Spell register table (| Spell | Level | School | ...)
        if any("spell" in h or "incantation" in h or "rite" in h for h in head_low[:2]) and any(w in head_joined for w in ("level", "circle", "school", "duration", "range")):
            header_line = _row_text(rows[0])
            for r in rows[1:]:
                if not r or not str(r[0]).strip():
                    continue
                sname = _clean_name(str(r[0]).rstrip("*"))
                if not sname:
                    continue
                kv = {head_low[k]: str(r[k]).strip() for k in range(min(len(head_low), len(r)))}
                data = {"summary_only": True}
                for k, v in kv.items():
                    if "level" in k or "circle" in k:
                        lv = _ORDINAL_LEVEL.get(v.casefold())
                        if lv is None:
                            lv = _parse_int(v)
                        if lv is not None:
                            data["level"] = lv
                    elif "school" in k and v and v not in ("-", "—"):
                        data["school"] = v.casefold()
                    elif "duration" in k and v:
                        data["duration"] = v
                    elif "range" in k and v:
                        data["range"] = v
                if "*" in str(r[0]):
                    data["ritual"] = True
                entities.append(("spell", sname, data, f"{header_line}\n{_row_text(r)}", list(b.box)))
            consumed.add(i)
            i += 1
            continue

        # 5. Magic item / arms & armour table (| Piece/Item/Weapon | Bonus or AC | Damage | Virtue/Effect |)
        if any(w in head_low[0] for w in ("piece", "item", "relic", "weapon", "armor", "armour", "treasure", "artifact")) and any(
            w in head_joined for w in ("bonus", "rarity", "attunement", "damage", "virtue", "effect", "charges", "value", "ac")
        ):
            header_line = _row_text(rows[0])
            for r in rows[1:]:
                if not r or not str(r[0]).strip():
                    continue
                iname = _clean_name(str(r[0]))
                if not iname:
                    continue
                row_txt = f"{header_line}\n{_row_text(r)}"
                kv = {head_low[k]: str(r[k]).strip() for k in range(min(len(head_low), len(r)))}
                data = {}
                for k, v in kv.items():
                    if "bonus" in k or "ac" in k:
                        if v and v not in ("-", "—"):
                            data["bonus"] = v
                    elif "damage" in k and v and v not in ("-", "—"):
                        data["damage"] = v
                    elif "rarity" in k and v:
                        data["rarity"] = v.casefold()
                    elif "attunement" in k:
                        data["attunement"] = v.casefold() not in ("no", "none", "false", "-", "—", "")
                    elif "value" in k or "cost" in k or "price" in k:
                        gp, gpt = _extract_gp(v)
                        if gp is not None:
                            data["value_gp"], data["value_text"] = gp, gpt
                entities.append(("magic_item", iname, data, row_txt, list(b.box)))
            consumed.add(i)
            i += 1
            continue

        # 6. NPC roster table (| Name | Role | Look | Want | Secret | ...)
        if any(h in ("name", "npc", "character", "person") or h.startswith("npc ") for h in head_low[:2]) and any(
            w in head_joined for w in ("role", "occupation", "title", "look", "appearance", "want", "goal", "secret", "faction", "district", "location", "disposition", "quirk")
        ):
            header_line = _row_text(rows[0])
            name_col = next(k for k, h in enumerate(head_low[:2]) if h in ("name", "npc", "character", "person") or h.startswith("npc "))
            for r in rows[1:]:
                if name_col >= len(r) or not str(r[name_col]).strip():
                    continue
                nname = _clean_name(str(r[name_col]))
                if not nname:
                    continue
                kv = {head_low[k]: str(r[k]).strip() for k in range(min(len(head_low), len(r)))}
                data = {}
                for field, keys in (
                    ("role", ("role", "occupation", "title")),
                    ("location", ("location", "district", "where", "place", "haunt")),
                    ("faction", ("faction", "guild", "allegiance")),
                    ("look", ("look", "appearance")),
                    ("want", ("want", "goal", "motivation")),
                    ("secret", ("secret", "hook")),
                ):
                    for k, v in kv.items():
                        if any(want in k for want in keys) and v:
                            data[field] = v
                            break
                if "location" not in data:
                    role_and_rest = " | ".join(v for k, v in kv.items() if k != head_low[name_col])
                    if ml := re.search(r"\b(?:at|in)\s+(?:the\s+)?([A-Z][a-zA-Z'’-]+(?:\s+[A-Z][a-zA-Z'’-]+){0,3})", role_and_rest):
                        data["location"] = ml[1]
                    elif near_sec and _PLACE_HEADING_RE.search(near_sec):
                        data["location"] = near_sec
                entities.append(("npc", nname, data, f"{header_line}\n{_row_text(r)}", list(b.box)))
            consumed.add(i)
            i += 1
            continue

        # 7. Location / District / Inn table (| District | ... | or | Inn | District | ... |)
        if any(w in head_low[0] for w in ("district", "dock", "inn", "tavern", "location", "place", "settlement", "landmark", "room", "area")):
            header_line = _row_text(rows[0])
            tag = "tavern" if any(w in head_low[0] for w in ("inn", "tavern")) else "district" if "district" in head_low[0] else "location"
            for r in rows[1:]:
                if not r or not str(r[0]).strip():
                    continue
                lname = _clean_name(str(r[0]))
                if not lname:
                    continue
                kv = {head_low[k]: str(r[k]).strip() for k in range(min(len(head_low), len(r)))}
                data = {"kind_tag": tag}
                for k, v in kv.items():
                    if k != head_low[0] and ("district" in k or "region" in k or "location" in k) and v:
                        data["parent"] = v
                        break
                entities.append(("location", lname, data, f"{header_line}\n{_row_text(r)}", list(b.box)))
            consumed.add(i)
            i += 1
            continue

        i += 1

    return entities, consumed


# --- Inline / Prose parsers ---

def _skip_dup_headings(blocks, idx, name):
    """Advance past consecutive duplicate headings (common with boxed callouts)."""
    j = idx + 1
    while j < len(blocks) and blocks[j].kind == "heading":
        if _norm(blocks[j].text) == _norm(name):
            j += 1
        else:
            break
    return j


def _parse_inline_statblocks(blocks, consumed):
    """Parse prose/5e/OSR/Pathfinder stat blocks and top-of-page continuations."""
    entities = []
    used = set()

    # Check top-of-page continuation stat block before the first heading
    top_end = next((k for k, b in enumerate(blocks) if b.kind in ("heading", "table")), len(blocks))
    if top_end > 0:
        top_blocks = [(k, blocks[k]) for k in range(top_end) if k not in consumed and blocks[k].kind in ("text", "item") and (blocks[k].text or "").strip()]
        if top_blocks:
            first_txt = "\n".join(b.text for _, b in top_blocks[:3])
            if _is_statblock_text(first_txt):
                tail = _collect_statblock_tail(blocks, top_blocks[0][0], 3, budget=2200)
                if tail:
                    full_text = "\n".join(t for _, _, t in tail)
                    data = _statblock_fields(full_text)
                    if any(k in data for k in ("cr", "ac", "hp", "abilities")):
                        # Infer name from body ("the lamplighter", "Oona", "the hound")
                        name = ""
                        if m_p := re.search(r"(?:^|\n)([A-Z][a-z]+)\s+(?:prefers|fights|speaks|moves|uses|attacks|carries)\b", full_text):
                            name = m_p[1]
                        elif m_the := re.search(r"\bthe\s+([a-z][a-z-]{3,})\s+(?:may|can|holds|strikes|attacks|raises|sets|is)\b", full_text, re.I):
                            name = m_the[1].title()
                        name = name or "Stat block (continued)"
                        entities.append(("statblock", name, data, full_text, _union_box([tb.box for _, tb, _ in tail])))
                        used.update(idx_t for idx_t, _, _ in tail)

    i = 0
    while i < len(blocks):
        b = blocks[i]
        if i in consumed or i in used:
            i += 1
            continue
        if b.kind == "heading" and (b.text or "").strip():
            raw_head = " ".join(b.text.split())
            if _META_HEADING_RE.match(raw_head) or _STAT_SUBHEAD_RE.match(raw_head):
                i += 1
                continue
            j = _skip_dup_headings(blocks, i, raw_head)
            if j >= len(blocks) or j in consumed or blocks[j].kind == "table":
                i += 1
                continue
            # Peek at the first 1-5 text/item blocks under this heading (allowing 1-2 lore paragraphs before stats)
            probe_parts = []
            for k in range(j, min(len(blocks), j + 5)):
                if blocks[k].kind in ("heading", "table", "figure") or k in consumed:
                    break
                probe_parts.append((k, blocks[k].text or ""))
            probe = "\n".join(t for _, t in probe_parts)
            if probe and _is_statblock_text(probe):
                stat_start = next(
                    (
                        k for k, t in probe_parts
                        if _is_statblock_text(t)
                        or re.match(r"^(?:Tiny|Small|Medium|Large|Huge|Gargantuan)\s+(?:aberration|beast|celestial|construct|dragon|elemental|fey|fiend|giant|humanoid|monstrosity|ooze|plant|undead)\b", t.strip(), re.I)
                        or re.match(r"^(?:Size/Type|Size|Type|Kind|Challenge|CR|Armou?r\s*Class|AC|Hit\s*Points|HP|Speed|Abilities|Attributes|STR)\s*[:=]?", t.strip(), re.I)
                    ),
                    j,
                )
                tail = _collect_statblock_tail(blocks, stat_start, b.level, budget=2400)
                if tail:
                    name = _clean_name(raw_head)
                    full_text = "\n".join([b.text] + [t for _, _, t in tail])
                    boxes = [b.box] + [tb.box for _, tb, _ in tail]
                    data = _statblock_fields(full_text)
                    if any(k in data for k in ("cr", "ac", "hp", "abilities")):
                        entities.append(("statblock", name, data, full_text, _union_box(boxes)))
                        used.update(idx_t for idx_t, _, _ in tail)
                        # If this is a named humanoid/NPC profile (e.g. "Hector Durn, Lower Quays Watch-Sergeant"), also emit npc
                        major_sec, near_sec = _section_before(blocks, i)
                        is_npc = (
                            "," in name
                            or "human" in data.get("type", "").casefold()
                            or bool(_NPC_SECTION_RE.search(f"{major_sec} {near_sec}"))
                        )
                        if is_npc and "," in name:
                            npc_name, role = [p.strip() for p in name.split(",", 1)]
                            npc_data = {"role": role, "has_statblock": True}
                            if _LOCATION_WORDS_RE.search(role):
                                npc_data["location"] = role
                            entities.append(("npc", npc_name, npc_data, full_text, _union_box(boxes)))
                        i = tail[-1][0] + 1
                        continue
        i += 1
    return entities, used


def _parse_spells(blocks, consumed):
    """Parse standalone spell entries and explicit spell errata/revisions."""
    entities = []
    used = set()

    for i, b in enumerate(blocks):
        if i in consumed or i in used:
            continue
        if b.kind == "heading" and (b.text or "").strip():
            raw_head = " ".join(b.text.split())
            explicit_spell = bool(re.match(r"^(?:new\s+spell|spell)\s*[•:\-–—]", raw_head, re.I))
            if not explicit_spell and (_META_HEADING_RE.match(raw_head) or _STAT_SUBHEAD_RE.match(raw_head)):
                continue
            j = _skip_dup_headings(blocks, i, raw_head)
            if j >= len(blocks) or blocks[j].kind in ("heading", "table", "figure"):
                continue
            probe_blocks = []
            for k in range(j, min(len(blocks), j + 5)):
                if blocks[k].kind in ("heading", "table", "figure"):
                    break
                probe_blocks.append((k, blocks[k]))
            probe = "\n".join(tb.text or "" for _, tb in probe_blocks)
            spell_fields = sum(
                bool(re.search(pat, probe, re.I))
                for pat in (
                    r"\bCasting\s*time\s*[:=]",
                    r"\bRange\s*[:=]",
                    r"\bComponents?\s*[:=]",
                    r"\bDuration\s*[:=]",
                )
            )
            level_line = re.search(
                r"\b(?:(cantrip)|([1-9](?:st|nd|rd|th)?|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth)[-\s]+(?:level|circle)(?:,?\s+([a-z]+(?:\s+magic)?))?|level\s+([0-9])\s+([a-z]+)|([a-z]+)\s+cantrip)\b",
                probe[:260], re.I,
            )
            school_ok = False
            level_val = None
            school_val = ""
            if level_line:
                if level_line[1]:
                    level_val = 0
                    school_ok = True
                elif level_line[2]:
                    level_val = _ORDINAL_LEVEL.get(level_line[2].casefold())
                    cand_school = (level_line[3] or "").split()[0].casefold() if level_line[3] else ""
                    if cand_school in _SCHOOLS:
                        school_val = cand_school
                        school_ok = True
                    elif spell_fields >= 1 or explicit_spell:
                        school_ok = True
                elif level_line[4]:
                    level_val = int(level_line[4])
                    cand_school = (level_line[5] or "").casefold()
                    if cand_school in _SCHOOLS:
                        school_val = cand_school
                        school_ok = True
                elif level_line[6] and level_line[6].casefold() in _SCHOOLS:
                    level_val = 0
                    school_val = level_line[6].casefold()
                    school_ok = True

            if spell_fields >= 2 or (explicit_spell and (spell_fields >= 1 or school_ok or "casting" in probe.casefold())) or (school_ok and spell_fields >= 1):
                # Collect spell body until next heading/table or 1800 chars
                collected = []
                total_len = 0
                for k in range(j, len(blocks)):
                    if blocks[k].kind in ("heading", "table", "figure"):
                        break
                    t = (blocks[k].text or "").strip()
                    if not t:
                        continue
                    if collected and re.match(r"^(?:Errata|Revision)\s*[:.]", t, re.I):
                        break
                    if total_len + len(t) > 1800 and collected:
                        break
                    collected.append((k, blocks[k], t))
                    total_len += len(t)
                name = _clean_name(raw_head)
                full_text = "\n".join([b.text] + [t for _, _, t in collected])
                boxes = [b.box] + [tb.box for _, tb, _ in collected]
                data = {}
                if level_val is not None:
                    data["level"] = level_val
                if school_val:
                    data["school"] = school_val
                for field, pat in (
                    ("casting_time", r"\bCasting\s*time\s*[:=]\s*([^\n]+?)(?=\s+(?:Range|Components?|Duration)\s*[:=]|$)"),
                    ("range", r"\bRange\s*[:=]\s*([^\n]+?)(?=\s+(?:Components?|Duration)\s*[:=]|$)"),
                    ("components", r"\bComponents?\s*[:=]\s*([^\n]+?)(?=\s+Duration\s*[:=]|$)"),
                    ("duration", r"\bDuration\s*[:=]\s*([^\n]+)$"),
                ):
                    if m := re.search(pat, full_text, re.I | re.M):
                        data[field] = m[1].strip(" .;")
                if "duration" not in data:
                    if m := re.search(r"\b(?:lasts?|duration(?:\s+of)?)\s+((?:up to\s+)?\d+\s+(?:rounds?|minutes?|hours?|days?)|instantaneous|until dispelled)\b", full_text, re.I):
                        data["duration"] = m[1].strip()
                data["concentration"] = "concentration" in full_text.casefold()
                data["ritual"] = "ritual" in full_text[:300].casefold()
                entities.append(("spell", name, data, full_text, _union_box(boxes)))
                used.update(k for k, _, _ in collected)

        # Spell errata / revision paragraph (e.g. "amend the entry for Brine Ward, a level 2 abjuration, to give a duration of 1 hour")
        elif b.kind == "text" and (b.text or "").strip():
            t = b.text.strip()
            if re.search(r"\b(?:amend|revis\w*|errata|correct\w*)\b", t, re.I):
                if m := re.search(
                    r"(?:entry\s+for|spell)\s+([A-Z][a-zA-Z'’-]+(?:\s+[A-Z][a-zA-Z'’-]+){0,3}),?\s+(?:a\s+)?(?:level\s+(\d)|([1-9](?:st|nd|rd|th))[-\s]+level)\s+("
                    + "|".join(_SCHOOLS) + r")\b",
                    t, re.I,
                ):
                    sname = _clean_name(m[1])
                    lv = int(m[2]) if m[2] else _ORDINAL_LEVEL.get((m[3] or "").casefold())
                    data = {"revision": True, "school": m[4].casefold()}
                    if lv is not None:
                        data["level"] = lv
                    if md := re.search(r"\bduration\s+of\s+([^.,;\n]+)", t, re.I):
                        data["duration"] = md[1].strip()
                    entities.append(("spell", sname, data, t, list(b.box)))

    return entities, used


def _parse_magic_items(blocks, consumed):
    """Parse standalone magic item / wondrous relic / treasure entries."""
    entities = []
    used = set()

    for i, b in enumerate(blocks):
        if i in consumed or i in used:
            continue
        if b.kind != "heading" or not (b.text or "").strip():
            continue
        raw_head = " ".join(b.text.split())
        if _META_HEADING_RE.match(raw_head) or _STAT_SUBHEAD_RE.match(raw_head):
            continue
        j = _skip_dup_headings(blocks, i, raw_head)
        if j >= len(blocks) or blocks[j].kind in ("heading", "table", "figure"):
            continue
        probe_blocks = []
        for k in range(j, min(len(blocks), j + 4)):
            if blocks[k].kind in ("heading", "table", "figure"):
                break
            probe_blocks.append((k, blocks[k]))
        probe = "\n".join(tb.text or "" for _, tb in probe_blocks)
        if not probe or _is_statblock_text(probe):
            continue

        has_rarity = bool(re.search(r"\bRarity\s*[:=]\s*(?:" + "|".join(_RARITIES) + r")\b", probe, re.I))
        has_5e_item = bool(re.search(
            r"\b(?:Wondrous\s+item|Weapon|Armou?r|Ring|Potion|Scroll|Rod|Staff|Wand|Relic)(?:\s*\([^)\n]{1,35}\))?,\s*(?:" + "|".join(_RARITIES) + r")\b",
            probe[:220], re.I,
        ))
        has_attune = bool(re.search(r"\b(?:Attunement\s*[:=]|requires\s+attunement)\b", probe, re.I))
        has_charges = bool(re.search(r"\b(?:Capacity\s*[:=]\s*\d+\s*charges?|\bhas\s+\d+\s+charges?\b)", probe, re.I))
        gp_val, gp_txt = _extract_gp(probe[:400])
        has_magic_prose = bool(
            gp_val is not None
            and re.search(r"\b(?:allows?\s+its\s+wearer|lets?\s+(?:the|its)\s+wearer|while\s+wearing|grants?\s+(?:the|its)\s+(?:wearer|bearer)|charges?|attunement|\+[123]\s+(?:bonus|weapon|shield|armou?r))\b", probe[:500], re.I)
        )

        if has_rarity or has_5e_item or has_attune or has_charges or has_magic_prose:
            collected = []
            total_len = 0
            for k in range(j, len(blocks)):
                if blocks[k].kind in ("heading", "table", "figure"):
                    break
                t = (blocks[k].text or "").strip()
                if not t:
                    continue
                if total_len + len(t) > 1800 and collected:
                    break
                collected.append((k, blocks[k], t))
                total_len += len(t)
            name = _clean_name(raw_head)
            full_text = "\n".join([b.text] + [t for _, _, t in collected])
            boxes = [b.box] + [tb.box for _, tb, _ in collected]
            data = {}
            for r in _RARITIES:
                if re.search(rf"\b{re.escape(r)}\b", full_text[:280], re.I):
                    data["rarity"] = "artifact" if r == "artefact" else r
                    break
            if re.search(r"\bAttunement\s*[:=]\s*(?:Required|Yes)\b|\brequires\s+attunement\b", full_text[:350], re.I):
                data["attunement"] = True
            elif re.search(r"\bAttunement\s*[:=]\s*(?:No|None|Not\s+required)\b", full_text[:350], re.I):
                data["attunement"] = False
            gp_val, gp_txt = _extract_gp(full_text[:450])
            if gp_val is not None:
                data["value_gp"], data["value_text"] = gp_val, gp_txt
            if mc := re.search(r"\b(?:Capacity\s*[:=]\s*|has\s+)(\d+)\s+charges?\b", full_text[:450], re.I):
                data["charges"] = int(mc[1])
            if mb := re.search(r"(\+[123])\s+(?:weapon|bonus|shield|armou?r|sword|trident|bow|dagger|mace|axe)\b", full_text[:450], re.I):
                data["bonus"] = mb[1]
            if mt := re.search(r"\b(Wondrous\s+item|Weapon|Armou?r|Ring|Potion|Scroll|Rod|Staff|Wand|Relic)\b", full_text[:220], re.I):
                data["item_type"] = mt[1].casefold()
            entities.append(("magic_item", name, data, full_text, _union_box(boxes)))
            used.update(k for k, _, _ in collected)

    return entities, used


def _parse_list_random_tables(blocks, consumed):
    """Parse random tables formatted as numbered lists instead of drawn tables (common in scans and two-column zines)."""
    entities = []
    used = set()
    i = 0
    while i < len(blocks):
        if i in consumed or i in used:
            i += 1
            continue
        b = blocks[i]
        if b.kind in ("heading", "text", "caption") and (b.text or "").strip():
            lead = " ".join(b.text.split())
            die_m = _match_die(lead)
            is_table_lead = bool(die_m) or bool(re.search(r"\b(?:random\s+(?:encounter|table)|roll\s+table|encounter\s+table|rumou?r\s+table|wilderness\s+encounters?)\b", lead, re.I))
            if is_table_lead and len(lead) <= 180:
                items = []
                j = i + 1
                # Allow one short intro sentence between heading and numbered list
                if j < len(blocks) and blocks[j].kind == "text" and not _ROLL_ITEM_RE.match(blocks[j].text or "") and len(blocks[j].text or "") < 240:
                    if m2 := _match_die(blocks[j].text or ""):
                        die_m = die_m or m2
                    j += 1
                while j < len(blocks) and j not in consumed and blocks[j].kind in ("item", "text"):
                    txt = (blocks[j].text or "").strip()
                    m_item = _ROLL_ITEM_RE.match(txt)
                    if not m_item:
                        break
                    items.append((j, blocks[j], m_item[1].strip(), m_item[2].strip()))
                    j += 1
                if len(items) >= 3:
                    die = die_m or f"d{len(items)}"
                    name = _clean_name(lead)
                    if die not in name.casefold():
                        name = f"{name} ({die})"
                    full_text = "\n".join([b.text] + [tb.text for _, tb, _, _ in items])
                    boxes = [b.box] + [tb.box for _, tb, _, _ in items]
                    entries = [{"roll": r, "result": desc[:180]} for _, _, r, desc in items[:30]]
                    cat = _infer_table_category(name, lead, full_text)
                    data = {"die": die, "category": cat, "row_count": len(entries), "entries": entries}
                    entities.append(("random_table", name, data, full_text, _union_box(boxes)))
                    used.update(k for k, _, _, _ in items)
                    i = j
                    continue
        # Fallback for scanned continuation roll tables whose pipe borders dropped (e.g. "12 ...", "13 ...", ..., "20 ...")
        if b.kind in ("text", "item") and (b.text or "").strip():
            m0 = _BARE_ROLL_RE.match((b.text or "").strip())
            if m0:
                n0 = int(m0[1])
                if 1 <= n0 <= 97:
                    seq = [(i, b, m0[1], m0[2].strip())]
                    expect = n0 + 1
                    j = i + 1
                    while j < len(blocks) and j not in consumed and j not in used and blocks[j].kind in ("text", "item"):
                        mj = _BARE_ROLL_RE.match((blocks[j].text or "").strip())
                        if not mj or int(mj[1]) != expect:
                            break
                        seq.append((j, blocks[j], mj[1], mj[2].strip()))
                        expect += 1
                        j += 1
                    prose_like = sum(1 for _, _, _, desc in seq if len(desc.split()) >= 5 or re.search(r"[.!?,;]", desc))
                    if len(seq) >= 4 and prose_like >= (len(seq) + 1) // 2:
                        _, near_sec = _section_before(blocks, i)
                        last_n = int(seq[-1][2])
                        die = _match_die(near_sec) or _infer_die_from_max(last_n)
                        full_text = "\n".join(tb.text for _, tb, _, _ in seq)
                        boxes = [tb.box for _, tb, _, _ in seq]
                        entries = [{"roll": r, "result": desc[:180]} for _, _, r, desc in seq[:30]]
                        cat = _infer_table_category(near_sec, near_sec, full_text)
                        if near_sec and not _META_HEADING_RE.match(near_sec):
                            name = _clean_name(near_sec)
                        else:
                            label = cat.capitalize() if cat not in ("general", "misc") else "Random table"
                            name = f"{label} ({n0}-{last_n})"
                        if die not in name.casefold():
                            name = f"{name} ({die})"
                        data = {"die": die, "category": cat, "row_count": len(entries), "entries": entries}
                        entities.append(("random_table", name, data, full_text, _union_box(boxes)))
                        used.update(k for k, _, _, _ in seq)
                        i = j
                        continue
        i += 1
    return entities, used


def _parse_locations_and_npcs(blocks, consumed, taken_names=()):
    """Parse location headings/bullets and bulleted NPC rosters (e.g. NPCs grouped under a district heading)."""
    entities = []
    major_sec = ""
    current_loc = ""
    in_npc_sec = False
    in_loc_sec = False
    taken = {_norm(n) for n in taken_names}

    for i, b in enumerate(blocks):
        if b.kind == "heading" and (b.text or "").strip():
            h = " ".join(b.text.split())
            if b.level <= 2:
                is_npc_head = bool(_NPC_SECTION_RE.search(h))
                is_loc_head_sec = bool(_LOCATION_SECTION_RE.search(h))
                if is_npc_head:
                    in_npc_sec = True
                    # Keep enclosing location heading (e.g. H1 Harbour District -> H2 Notable NPCs)
                else:
                    major_sec = h
                    in_npc_sec = False
                    in_loc_sec = is_loc_head_sec
                    if is_loc_head_sec or (_PLACE_HEADING_RE.search(h) and not _META_HEADING_RE.match(h)):
                        current_loc = _clean_name(h)
                    else:
                        current_loc = ""
            else:
                if _NPC_SECTION_RE.search(h):
                    in_npc_sec = True
                    continue
                if i in consumed or _META_HEADING_RE.match(h) or _STAT_SUBHEAD_RE.match(h):
                    continue
                if re.search(r"\b(?:notices?|weather|notes?|bounties?|rules?|introduction|how to|reading)\b", h, re.I):
                    continue
                lname_cand = _clean_name(h)
                if _norm(lname_cand) in taken or _norm(re.sub(r"^the\s+", "", lname_cand, flags=re.I)) in taken:
                    continue
                # Check if heading describes a location
                body_parts = []
                boxes = [b.box]
                for k in range(i + 1, min(len(blocks), i + 4)):
                    if blocks[k].kind in ("heading", "table", "figure") or k in consumed:
                        break
                    t = (blocks[k].text or "").strip()
                    if t:
                        body_parts.append(t)
                        boxes.append(blocks[k].box)
                    if sum(map(len, body_parts)) > 1100:
                        break
                body = "\n".join(body_parts)
                is_keyed_room = bool(re.match(r"^(?:Area\s+\d+|Room\s+\d+|\d{1,2}\.)\s+[A-Z]", h))
                is_loc_head = (
                    is_keyed_room
                    or (in_loc_sec and len(h) <= 65)
                    or (_PLACE_HEADING_RE.search(h) and body and _LOCATION_WORDS_RE.search(body[:350]))
                )
                if is_loc_head and body and not _is_statblock_text(body):
                    lname = lname_cand
                    current_loc = lname
                    low_hb = f"{h} {body[:200]}".casefold()
                    tag = (
                        "tavern" if any(w in low_hb for w in ("tavern", "inn", "taproom", "bunkhouse", "alehouse"))
                        else "district" if any(w in low_hb for w in ("district", "quarter", "ward", "domain of", "perched along"))
                        else "room" if is_keyed_room or any(w in low_hb for w in ("hall is", "chamber", "vault", "feet long", "feet wide"))
                        else "location"
                    )
                    data = {"kind_tag": tag}
                    if major_sec and _norm(major_sec) != _norm(lname):
                        data["parent"] = _clean_name(major_sec)
                    entities.append(("location", lname, data, f"{b.text}\n{body}", _union_box(boxes)))
                    in_npc_sec = False
            continue

        if i in consumed or b.kind not in ("item", "text") or not (b.text or "").strip():
            continue

        txt = b.text.strip()
        # Bulleted NPC roster item (only inside an NPC section or starting with a personal title, never "The <Place>")
        if b.kind == "item":
            clean_item = re.sub(r"^[•*▪◦–—-]\s*", "", txt)
            starts_title = bool(re.match(r"^(?:Captain|Lady|Lord|Master|Mistress|Mother|Father|Old|Sir|Dame|Syndic|Reeve|Warden|Sergeant|Harbou?rmaster)\s+[A-Z]", clean_item))
            if (in_npc_sec or starts_title) and not re.match(r"^The\s+", clean_item):
                m_npc = re.match(
                    r"^([A-Z][a-zA-Z'’-]+(?:\s+(?:'[^']+'|\"[^\"]+\"|[A-Z][a-zA-Z'’-]+)){0,4})\s*(?:\(([^)]{2,60})\)|[—–:]\s*([^.:\n]{2,60}))",
                    clean_item,
                )
                if m_npc:
                    nname = _clean_name(m_npc[1])
                    role = (m_npc[2] or m_npc[3] or "").strip(" :;.,-–—")
                    if not _PLACE_HEADING_RE.search(nname) and not re.search(r"\b(?:church|tavern|square|terrace|cul-de-sac|benches|board|buttery|step|grille|pier|crane|quay|alley|slip|watchhouse)\b", f"{nname} {role}", re.I):
                        data = {}
                        if role:
                            data["role"] = role
                        if current_loc:
                            data["location"] = current_loc
                        entities.append(("npc", nname, data, txt, list(b.box)))
                        continue

            # Bulleted sub-location under a district/settlement heading (e.g. "• St. Mirek's of the Lantern: A squat limestone church...")
            if current_loc and not in_npc_sec:
                if ml := re.match(r"^([A-Z][^:\n]{3,55}):\s+(.{15,})", clean_item):
                    lname = _clean_name(ml[1])
                    if _LOCATION_WORDS_RE.search(f"{lname} {ml[2][:120]}") and not re.match(r"^(?:CR|AC|HP|DC)\b", lname):
                        entities.append(("location", lname, {"kind_tag": "landmark", "parent": current_loc}, txt, list(b.box)))

    return entities


# --- Lookup scoring and filters ---

def _fuzzy_match_token(q_tok, target_tokens):
    """1.0 for exact/plural match, 0.9 for close prefix/stem match, 0.78 for OCR/typo match (len >= 4), else 0.0."""
    if q_tok in target_tokens:
        return 1.0
    if (q_tok + "s") in target_tokens or (q_tok.endswith("s") and len(q_tok) >= 4 and q_tok[:-1] in target_tokens):
        return 0.98
    if len(q_tok) >= 4:
        for t in target_tokens:
            if len(t) < 4 or t[0] != q_tok[0]:
                continue
            short, long = (q_tok, t) if len(q_tok) <= len(t) else (t, q_tok)
            if long.startswith(short):
                if len(short) >= 5 and len(short) / len(long) >= 0.70:
                    return 0.90
                continue  # compound word like ferry vs ferryman, not a typo
            if abs(len(t) - len(q_tok)) <= 2 or (len(q_tok) >= 5 and abs(len(t) - len(q_tok)) <= 4 and t[:3] == q_tok[:3]):
                ratio = difflib.SequenceMatcher(None, q_tok, t).ratio()
                if (abs(len(t) - len(q_tok)) <= 2 and ratio >= 0.80) or (len(q_tok) >= 5 and t[:3] == q_tok[:3] and ratio >= 0.70):
                    return 0.78
    return 0.0


def _phrase_in_text(q_toks, text_norm):
    """Count adjacent 2-word query phrases (with simple plural tolerance) appearing in normalized text."""
    hits = 0
    for a, b in zip(q_toks, q_toks[1:]):
        if len(a) >= 3 and len(b) >= 4 and not (a in _GENERIC_NAME_WORDS and b in _GENERIC_NAME_WORDS):
            if re.search(rf"\b{re.escape(a)}s?\s+{re.escape(b)}s?\b", text_norm):
                hits += 1
    return hits


def _parse_cr_query(q):
    """Parse CR filter from a question, e.g. 'around cr5', 'cr 3 to 6', 'under cr 4', 'cr 1/2'."""
    if m := re.search(r"\b(?:around|about|near|~)\s*(?:cr|challenge\s*rating)\s*(\d+/\d+|\d+)\b", q, re.I):
        val, _ = _parse_cr(m[1])
        if val is not None:
            return ("range", max(0.0, val - 1.0), val + 1.0, val)
    if m := re.search(r"\b(?:cr|challenge\s*rating)\s*(\d+/\d+|\d+)\s*(?:to|-|–|—)\s*(?:cr\s*)?(\d+/\d+|\d+)\b", q, re.I):
        a, _ = _parse_cr(m[1])
        b, _ = _parse_cr(m[2])
        if a is not None and b is not None:
            return ("range", min(a, b), max(a, b), (a + b) / 2)
    if m := re.search(r"\b(?:under|below|less\s+than)\s*(?:cr|challenge\s*rating)\s*(\d+/\d+|\d+)\b", q, re.I):
        val, _ = _parse_cr(m[1])
        if val is not None:
            return ("lt", 0.0, val, val)
    if m := re.search(r"\b(?:over|above|at\s+least)\s*(?:cr|challenge\s*rating)\s*(\d+/\d+|\d+)\b", q, re.I):
        val, _ = _parse_cr(m[1])
        if val is not None:
            return ("ge", val, 99.0, val)
    if m := re.search(r"\b(?:cr|challenge\s*rating)\s*(\d+/\d+|\d+)\+", q, re.I):
        val, _ = _parse_cr(m[1])
        if val is not None:
            return ("ge", val, 99.0, val)
    if m := re.search(r"\b(?:cr|challenge\s*rating)\s*(\d+/\d+|\d+)\b", q, re.I):
        val, _ = _parse_cr(m[1])
        if val is not None:
            return ("eq", val, val, val)
    return None


def _parse_spell_level_query(q):
    if re.search(r"\bcantrips?\b", q, re.I):
        return 0
    if m := re.search(r"\b(?:level\s*([0-9])|([1-9])(?:st|nd|rd|th)[-\s]*level|lvl\.?\s*([0-9]))\s*(?:[a-z]+\s+)?spells?\b", q, re.I):
        return int(m[1] or m[2] or m[3])
    return None


class Pack(BasePack):
    name = "ttrpg"
    title = "TTRPG sourcebooks"
    rules = (
        "- Answer only for the exact creature, spell, magic item or table asked about (including explicit errata revisions or summoned variants); leave out other creatures or items that merely share one word or lack the asked-for traits. Lead with explicit errata; otherwise let the GM choose when sources differ.\n"
        "- For stat blocks, spells, magic items and random tables, state the exact numbers (CR, AC, HP, attack/damage, save DCs, dice, level, duration, charges, value, roll numbers) and key effects with book and page [n], noting when a claim comes from a rumour table."
    )

    def entities(self, blocks):
        """Extract TTRPG entities from one page's layout blocks: [(kind, name, data, text, box)]."""
        if not blocks:
            return []
        blocks = _plain_stat_lines(blocks)
        found = []
        table_ents, consumed = _parse_tables(blocks)
        found.extend(table_ents)

        sb_ents, sb_used = _parse_inline_statblocks(blocks, consumed)
        found.extend(sb_ents)
        consumed = consumed | sb_used

        sp_ents, sp_used = _parse_spells(blocks, consumed)
        found.extend(sp_ents)
        consumed = consumed | sp_used

        mi_ents, mi_used = _parse_magic_items(blocks, consumed)
        found.extend(mi_ents)
        consumed = consumed | mi_used

        lt_ents, lt_used = _parse_list_random_tables(blocks, consumed)
        found.extend(lt_ents)
        consumed = consumed | lt_used

        ln_ents = _parse_locations_and_npcs(blocks, consumed, taken_names=[n for _, n, _, _, _ in found])
        found.extend(ln_ents)

        # Deduplicate identical (kind, normalized name, text) while keeping order
        deduped, seen = [], set()
        for kind, name, data, text, box in found:
            key = (kind, _norm(name), text[:160])
            if name and text and key not in seen:
                seen.add(key)
                deduped.append((kind, name, data, text, [round(float(v), 1) for v in box]))
        return deduped

    def queries(self, question):
        """Expand TTRPG shorthand and British/US variants for hybrid search."""
        if not question:
            return []
        expanded = question
        changed = False
        # First add British/US alternate spellings from original words without colliding with later expansions
        extra_variants = []
        for w in re.findall(r"[A-Za-z]+", question):
            wl = w.casefold()
            alt = _SPELL_VARIANTS.get(wl) or (_SPELL_VARIANTS.get(wl[:-1]) if wl.endswith("s") and len(wl) > 4 else None)
            if alt and alt not in question.casefold() and alt not in extra_variants:
                extra_variants.append(alt)
        for pat, repl in _EXPAND:
            new = pat.sub(repl, expanded)
            if new != expanded:
                expanded = new
                changed = True
        # Expand ability score abbreviations when used in save/check/stat context
        if re.search(r"\b(?:dc|save|saving|check|stat|ac|hp|cr|grab|grasp|bite|touch)\b", question, re.I):
            for abbr, full in _ABILITY_EXPAND.items():
                new = re.sub(rf"\b{abbr}\b", f"{abbr} {full}", expanded, flags=re.I)
                if new != expanded:
                    expanded = new
                    changed = True
        if extra_variants:
            expanded = f"{expanded} {' '.join(extra_variants)}"
            changed = True
        return [expanded] if changed and expanded.casefold() != question.casefold() else []

    def _cached_entities(self, store):
        """Pre-parsed and pre-tokenized entities for fast lookup (< 5 ms per query), invalidated on any change."""
        sig = store.db.execute("SELECT COUNT(*), COALESCE(MAX(id), 0), (SELECT n FROM removals) FROM entities").fetchone()
        key = (store.path, sig)
        cache = getattr(self, "_ent_cache", None)
        if cache is not None and cache[0] == key:
            return cache[1]
        parsed = []
        for doc, page, kind, name, data_raw, text, box_raw in store.db.execute(
            "SELECT doc, page, kind, name, data, text, box FROM entities ORDER BY id"
        ).fetchall():
            try:
                data = json.loads(data_raw) if data_raw else {}
                box = json.loads(box_raw) if box_raw else [0, 0, 0, 0]
            except (ValueError, TypeError):
                continue
            name_norm = _norm(name)
            name_toks = _tokens(name)
            text_norm = _norm(text)
            text_toks = frozenset(text_norm.split())
            row_info = []
            if kind == "random_table":
                raw_lines = [ln for ln in text.splitlines() if ln.strip()]
                for ln in raw_lines[1:]:
                    rn = _norm(ln)
                    # Proper nouns in the row (capitalized words of len >= 4 that aren't sentence-initial stop words)
                    caps = frozenset(_norm(w) for w in re.findall(r"(?<![.|]\s)\b[A-Z][a-z]{3,}\b", ln))
                    # Also include multi-word capitalized phrases (e.g. "Black Squall", "Synde Fenn", "Sedge Widow")
                    caps = caps | frozenset(
                        _norm(w) for m in re.findall(r"\b[A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,})+\b", ln) for w in m.split()
                    )
                    row_info.append((ln, rn, frozenset(rn.split()), caps))
                if not row_info:
                    row_info.append((text, text_norm, text_toks, frozenset()))
            parsed.append({
                "doc": doc, "page": page, "kind": kind, "name": name, "data": data, "text": text, "box": box,
                "name_norm": name_norm, "name_toks": name_toks, "name_set": frozenset(name_toks),
                "text_norm": text_norm, "text_toks": text_toks, "row_info": row_info,
                "type_toks": frozenset(_tokens(f"{data.get('type', '')} {data.get('habitat', '')}")) if kind == "statblock" else frozenset(),
                "npc_loc_toks": frozenset(_tokens(data.get("location", ""))) if kind == "npc" else frozenset(),
                "npc_role_toks": frozenset(_tokens(data.get("role", ""))) if kind == "npc" else frozenset(),
                "parent_toks": frozenset(_tokens(data.get("parent", ""))) if kind == "location" else frozenset(),
            })
        self._ent_cache = (key, parsed)
        return parsed

    def look_up(self, store, question, docs):
        """Find TTRPG entities matching the question by name, kind, CR, spell level, die, location or content."""
        if not question:
            return []
        q_norm = _norm(question)
        q_toks = _tokens(question)
        if not q_toks:
            return []
        q_set = set(q_toks)
        if docs is not None and not docs:
            return []

        want_stat = bool(re.search(r"\b(?:stat\s*block|statblock|statblok|stats?|cr|challenge|ac|armou?r|hp|hit\s*points|dc|lair|legendary|monster|creature|undead|fodder|mooks?|bbegs?)\b", question, re.I))
        want_spell = bool(re.search(r"\b(?:spells?|cantrips?|duration|casting|ritual|abjuration|conjuration|evocation|divination|enchantment|illusion|necromancy|transmutation)\b", question, re.I))
        want_item = bool(re.search(r"\b(?:loot|item|items|relic|relics|magic|weapon|trident|crown|lantern|attunement|charges?|rarity|gp|gold|treasure)\b", question, re.I))
        # Whole-document overview / summary / table-of-contents queries belong to core whole-document reading
        if re.search(r"\b(?:quick\s+rundown|rundown|overview\s+of|summari[sz]e|summary\s+of|what'?s\s+(?:actually\s+)?in\s+the\b.+\b(?:pdf|book|pack|file|guide|module))\b", question, re.I):
            return []
        # Pure illustration/art/picture/map questions belong to picture search, not text statblocks/rumour tables
        if not (want_stat or want_spell or want_item) and re.search(r"\b(?:art|illustration|plate|sketch|drawing|woodcut|picture|pic|photo|portrait|wax\s+seal|stamp|carving|tattoo|doodle|fingers?|map|depicts?|depicted)\b", question, re.I):
            return []

        all_ents = self._cached_entities(store)
        if not all_ents:
            return []
        ents = all_ents if docs is None else [e for e in all_ents if e["doc"] in docs]
        if not ents:
            return []

        # Detect explicit domain intents in the question
        cr_filter = _parse_cr_query(question)
        spell_level = _parse_spell_level_query(question)
        want_schools = q_set & _SCHOOLS
        want_types = q_set & _CREATURE_TYPES
        want_table = bool(re.search(r"\b(?:table|roll|random|generator|rumou?r|weather|encounter)\b", question, re.I) or _match_die(question))
        want_die = _match_die(question)
        want_npc = bool(re.search(r"\b(?:npcs?|who|whos|roster|harbou?rmasters?|fences?|sergeants?|keepers?|landlords?|barkeeps?|innkeepers?|proprietors?|rulers?|syndics?|reeves?|captains?|wardens?|merchants?|clerks?|persons?|people)\b", question, re.I))
        want_everything = bool(re.search(r"\b(?:everything|across\s+(?:my\s+)?books|all\s+(?:about|on)|pull\s+everything)\b", question, re.I))
        want_loc = bool(re.search(r"\b(?:district|quarter|ward|tavern|inn|where|location|place|harbou?r|quay|chapel|hall|crypt|dungeon)\b", question, re.I))
        loc_phrase = ""
        if ml := re.search(r"\b(?:in|at|of|around|from)\s+(?:the\s+)?([a-z0-9' -]{3,40}?)(?:\?|$|,|\.)", q_norm):
            cand = ml[1].strip()
            if not re.search(r"\b(?:book|books|pdf|pdfs|guide|bestiary|compendium|manual|folio|pack|module|adventure)\b", cand):
                loc_phrase = cand
        loc_toks = set(_tokens(loc_phrase)) if loc_phrase else set()

        scored = []
        matched_entity_name_toks = set()
        matched_full_names = []
        matched_statblock_pages = []
        non_summary_names = set()
        for e in ents:
            doc, page, kind, name, data, text, box = e["doc"], e["page"], e["kind"], e["name"], e["data"], e["text"], e["box"]
            name_norm, name_toks, name_set = e["name_norm"], e["name_toks"], e["name_set"]
            text_norm, text_toks = e["text_norm"], e["text_toks"]
            score = 0.0

            # 1. Name matching (strongest signal for specific entity lookups)
            if name_norm and len(name_norm) >= 3 and re.search(rf"(?:^|\s){re.escape(name_norm)}(?:\s|$)", q_norm):
                score += 12.0 + 0.5 * len(name_toks)
                if kind in ("statblock", "spell", "magic_item", "npc"):
                    matched_entity_name_toks.update(name_toks)
                    matched_full_names.append(name_norm)
            elif name_toks:
                hits = [_fuzzy_match_token(nt, q_set) for nt in name_toks]
                matched = sum(h for h in hits if h > 0)
                frac = matched / len(name_toks)
                strong_non_generic = sum(1 for nt, h in zip(name_toks, hits) if h >= 0.78 and nt not in _GENERIC_NAME_WORDS and len(nt) >= 4)
                if len(name_toks) == 1 and matched >= 0.9 and strong_non_generic >= 1:
                    score += 8.0
                elif len(name_toks) == 2 and sum(h >= 0.78 for h in hits) == 2 and strong_non_generic >= 1:
                    score += 9.5 * frac
                    if kind in ("statblock", "spell", "magic_item", "npc"):
                        matched_entity_name_toks.update(name_toks)
                        matched_full_names.append(name_norm)
                elif len(name_toks) >= 3 and frac >= 0.65 and strong_non_generic >= 2:
                    score += 9.0 * frac
                elif len(name_toks) >= 2 and strong_non_generic >= 1:
                    extra_body = sum(
                        _fuzzy_match_token(qt, text_toks)
                        for qt in q_toks
                        if len(qt) >= 4 and qt not in name_set and qt not in _GENERIC_NAME_WORDS and qt not in _CREATURE_TYPES
                    )
                    if extra_body >= 1.0 and (kind in ("statblock", "magic_item", "spell") and (want_stat or want_item or want_spell or "pincers" in q_set)):
                        score += 5.0 + min(3.0, 1.5 * extra_body)
                    elif (
                        kind == "statblock"
                        and want_stat
                        and want_types
                        and (want_types & e["type_toks"])
                        and any(len(nt) >= 5 and nt not in _GENERIC_NAME_WORDS and nt not in _CREATURE_TYPES and h >= 0.90 for nt, h in zip(name_toks, hits))
                    ):
                        score += 5.5

            # 2. Structured filter matching
            if kind == "statblock":
                cr_val = data.get("cr")
                if cr_filter and cr_val is not None:
                    mode, lo, hi, target = cr_filter
                    hit_cr = (
                        (mode == "eq" and abs(cr_val - target) < 0.01)
                        or (mode == "range" and lo <= cr_val <= hi)
                        or (mode == "lt" and cr_val < hi)
                        or (mode == "ge" and cr_val >= lo)
                    )
                    if hit_cr:
                        prox = max(0.0, 2.0 - abs(cr_val - target))
                        score += (6.0 + prox) if not data.get("summary_only") else (3.0 + 0.5 * prox)
                ent_type_toks = e["type_toks"]
                if want_types and (want_types & ent_type_toks):
                    score += 3.0 if cr_filter or want_stat else 2.2
                    if "hag" in ent_type_toks and ({"swamp", "fen", "marsh", "crone"} & q_set):
                        score += 5.5
                        if name_norm:
                            matched_full_names.append(name_norm)
                if data.get("summary_only") and score > 0:
                    if not cr_filter and score < 9.0:
                        score = 0.0
                    else:
                        score *= 0.65
                if want_stat and score >= 4.0:
                    score += 1.5

            elif kind == "spell":
                if spell_level is not None and data.get("level") == spell_level:
                    score += 6.0
                if want_schools and data.get("school") in want_schools:
                    score += 4.0
                if data.get("revision") and score >= 4.0:
                    score += 2.5
                if want_spell and score >= 4.0:
                    score += 1.0
                if data.get("summary_only") and score > 0:
                    score *= 0.82 if (spell_level is not None or want_schools) else 0.65

            elif kind == "magic_item":
                if want_item:
                    if score >= 4.0:
                        score += 2.0
                    phrase_hits = _phrase_in_text(q_toks, text_norm)
                    if phrase_hits:
                        score += 7.0 * phrase_hits
                    content_hits = sum(_fuzzy_match_token(qt, text_toks) for qt in q_toks if len(qt) >= 4 and qt not in _GENERIC_NAME_WORDS)
                    if content_hits >= 2.0:
                        score += 3.0 + min(5.0, 1.5 * content_hits)
                    if re.search(r"\battunement\b", question, re.I) and data.get("attunement"):
                        score += 4.5
                    for r in _RARITIES:
                        if re.search(rf"\b{re.escape(r)}\b", question, re.I) and data.get("rarity") == r:
                            score += 4.5

            elif kind == "random_table":
                ent_die = (data.get("die") or "").lower()
                ent_cat = (data.get("category") or "").lower()
                if want_table:
                    if want_die and ent_die == want_die:
                        score += 4.5
                    if ent_cat != "misc" and (ent_cat in q_norm or (ent_cat == "rumour" and "rumor" in q_norm)):
                        score += 2.5
                    title_hits = sum(_fuzzy_match_token(qt, name_set) for qt in q_toks if len(qt) >= 4 and qt not in _GENERIC_NAME_WORDS)
                    score += 2.8 * title_hits
                table_generic = {
                    "table", "roll", "random", "generator", "rumor", "rumour", "weather", "encounter", "encounters",
                    "d4", "d6", "d8", "d10", "d12", "d20", "d100",
                    "heard", "seen", "find", "know", "tell", "want", "need", "look", "looking", "pull", "check",
                    "prep", "prepping", "give", "show", "list", "print", "loot", "books", "book",
                }
                phrase_q = [qt for qt in q_toks if qt not in table_generic]
                specific_q = [qt for qt in phrase_q if qt not in _GENERIC_NAME_WORDS and len(qt) >= 4]
                if specific_q:
                    best_row_score = 0.0
                    best_rows = []
                    for raw_ln, rnorm, rtoks, rcaps in e["row_info"]:
                        rscore = 0.0
                        p_hits = _phrase_in_text(phrase_q, rnorm)
                        if p_hits:
                            if want_table or (ent_cat in ("encounter", "weather") and (want_stat or ent_cat == "weather")) or not set(specific_q) <= matched_entity_name_toks:
                                extra_row = any(
                                    qt not in matched_entity_name_toks and _fuzzy_match_token(qt, rtoks) >= 0.72
                                    for qt in specific_q
                                )
                                if want_table or extra_row or (ent_cat == "encounter" and want_stat) or (ent_cat == "weather" and any(qt in rcaps for qt in specific_q)):
                                    rscore = 8.0 * p_hits + (2.0 if want_table else 0.0)
                        else:
                            bhits = [_fuzzy_match_token(qt, rtoks) for qt in specific_q]
                            fuzzy_h = sum(1 for h in bhits if h >= 0.72)
                            if want_table and fuzzy_h >= 1:
                                rscore = 2.2 * sum(bhits)
                            elif not want_table and ent_cat in ("rumour", "encounter", "weather") and rcaps:
                                # On non-table questions, require >= 2 query tokens matching PROPER NOUNS in this single row
                                # (catches OCR-garbled names like "Synde Fenn" vs "Syndic Fenn" without firing on ordinary words)
                                cap_hits = [_fuzzy_match_token(qt, rcaps) for qt in specific_q]
                                if sum(1 for h in cap_hits if h >= 0.95) >= 1 and sum(1 for h in cap_hits if h >= 0.72) >= 2:
                                    rscore = 4.0 * sum(cap_hits)
                        if rscore > 0:
                            if rscore > best_row_score:
                                best_row_score = rscore
                                best_rows = [raw_ln]
                            elif rscore == best_row_score and len(best_rows) < 3:
                                best_rows.append(raw_ln)
                    score += best_row_score
                    # On non-table questions, return header + matched row(s) only so evidence & citations focus on the exact roll
                    if not want_table and best_rows and "|" in best_rows[0]:
                        hdr_lines = [ln for ln in text.splitlines()[:2] if ln.strip() and ln.strip().startswith("|")]
                        hdr = hdr_lines[0] if hdr_lines else text.splitlines()[0]
                        text = "\n".join([hdr, *best_rows]) if hdr not in best_rows else "\n".join(best_rows)
                if cr_filter and data.get("crs"):
                    mode, lo, hi, target = cr_filter
                    if any((mode == "eq" and abs(c - target) < 0.01) or (mode == "range" and lo <= c <= hi) for c in data["crs"]):
                        if want_table or want_types:
                            score += 3.0

            elif kind == "npc":
                npc_loc_toks = e["npc_loc_toks"]
                npc_role_toks = e["npc_role_toks"]
                if want_npc:
                    if loc_toks and (loc_toks & npc_loc_toks):
                        overlap_frac = len(loc_toks & npc_loc_toks) / len(loc_toks)
                        score += 7.5 * overlap_frac
                    elif loc_toks and (loc_toks & text_toks):
                        score += 4.5 * (len(loc_toks & text_toks) / len(loc_toks))
                    role_hits = sum(_fuzzy_match_token(qt, npc_role_toks) for qt in q_toks if len(qt) >= 4)
                    if role_hits >= 0.9:
                        score += 6.0 * min(2.0, role_hits)
                    body_hits = sum(_fuzzy_match_token(qt, text_toks) for qt in q_toks if len(qt) >= 4)
                    if body_hits >= 2.0:
                        score += 2.2 * min(3.0, body_hits)

            elif kind == "location":
                parent_toks = e["parent_toks"]
                if want_loc or want_npc:
                    if loc_toks and (loc_toks & (name_set | parent_toks)):
                        score += 5.5 * (len(loc_toks & (name_set | parent_toks)) / len(loc_toks))
                    elif want_loc and name_toks:
                        # Catch 1-letter GM typos on distinctive dungeon/location names (e.g. "lychgat" -> "Lychgate Crypt")
                        distinct = [nt for nt in name_toks if len(nt) >= 6 and nt not in _GENERIC_NAME_WORDS and not _LOCATION_WORDS_RE.fullmatch(nt)]
                        if distinct and any(_fuzzy_match_token(nt, q_set) >= 0.85 for nt in distinct):
                            score += 6.5

            if score >= 5.5:
                scored.append((score, kind, doc, page, text, box, name_norm, bool(data.get("summary_only"))))
                if not data.get("summary_only") and name_norm:
                    non_summary_names.add((kind, name_norm))
                if kind == "statblock" and not data.get("summary_only") and name_norm:
                    matched_statblock_pages.append((score, doc, page, name_norm, text_toks, box))

        # Drop summary-only register/index rows when a full entry for the same entity already matched
        if non_summary_names:
            scored = [item for item in scored if not (item[7] and (item[1], item[6]) in non_summary_names)]

        # Cross-book entity expansion: when asking for "everything across my books" on a matched entity,
        # surface any rumour/encounter table row mentioning that entity by full name.
        if want_everything and matched_full_names:
            seen_tbl = {(d, p) for _, k, d, p, _, _, _, _ in scored if k == "random_table"}
            for e in ents:
                if e["kind"] != "random_table" or (e["doc"], e["page"]) in seen_tbl:
                    continue
                ent_cat = (e["data"].get("category") or "").lower()
                if ent_cat not in ("rumour", "encounter"):
                    continue
                hit_rows = [
                    raw_ln for raw_ln, rnorm, _, _ in e["row_info"]
                    if any(len(fn) >= 6 and fn in rnorm for fn in matched_full_names)
                ]
                if hit_rows:
                    hdr_lines = [ln for ln in e["text"].splitlines()[:2] if ln.strip() and ln.strip().startswith("|")]
                    hdr = hdr_lines[0] if hdr_lines else e["text"].splitlines()[0]
                    snippet = "\n".join([hdr, *hit_rows[:2]]) if hdr not in hit_rows else "\n".join(hit_rows[:2])
                    scored.append((7.0, "random_table", e["doc"], e["page"], snippet, e["box"], e["name_norm"], False))

        # Companion lore/description page: in multi-page bestiaries, a creature's prose/bargain/habitat often
        # sits on page p - 1 immediately before its stat block on page p. On "everything" or non-stat questions
        # about a named creature, surface that companion section (ahead of the stat block when it answers extra query words).
        if (want_everything or not want_stat) and matched_statblock_pages:
            seen_pages = {(d, p) for _, _, d, p, _, _, _, _ in scored}
            extra_q = [qt for qt in q_toks if len(qt) >= 4 and qt not in matched_entity_name_toks and qt not in _GENERIC_NAME_WORDS]
            for sb_score, doc, page, fn, sb_toks, box in matched_statblock_pages:
                if page <= 1 or (doc, page - 1) in seen_pages or len(fn) < 6:
                    continue
                row = store.db.execute("SELECT text FROM pages WHERE doc = ? AND page = ?", (doc, page - 1)).fetchone()
                if not row or not row[0]:
                    continue
                prev_text = row[0]
                if fn not in _norm(prev_text):
                    continue
                m_prev = re.search(re.escape(fn), prev_text, re.I)
                start = max(0, prev_text.rfind("\n", 0, m_prev.start()) + 1) if m_prev else 0
                snippet = prev_text[start:start + 1400].strip()
                if snippet:
                    prev_toks = set(_norm(snippet).split())
                    prev_hits = sum(1 for qt in extra_q if qt in prev_toks)
                    sb_hits = sum(1 for qt in extra_q if qt in sb_toks)
                    prev_score = (sb_score + 1.0) if (not want_stat and prev_hits > sb_hits) else 8.0
                    scored.append((prev_score, "statblock", doc, page - 1, snippet, box, fn, False))
                    seen_pages.add((doc, page - 1))

        # When a random-table generator question specifically asks for a worked example and the matched table
        # lacks the word "example", check the following page (p + 1) for that worked example and surface it first.
        if want_table and "example" in q_set:
            seen_pages = {(d, p) for _, _, d, p, _, _, _, _ in scored}
            for sc, kind, doc, page, text, box, nm, _ in list(scored):
                if kind != "random_table" or "example" in _norm(text) or (doc, page + 1) in seen_pages:
                    continue
                row = store.db.execute("SELECT text FROM pages WHERE doc = ? AND page = ?", (doc, page + 1)).fetchone()
                if row and row[0] and "example" in _norm(row[0]):
                    nxt = row[0]
                    m_ex = re.search(r"\bexample\b", nxt, re.I)
                    start = max(0, nxt.rfind("\n", 0, m_ex.start()) + 1) if m_ex else 0
                    snippet = nxt[start:start + 1200].strip()
                    if snippet:
                        scored.append((sc + 2.0, "random_table", doc, page + 1, snippet, box, nm, False))
                        seen_pages.add((doc, page + 1))

        scored.sort(key=lambda x: (-x[0], x[2], x[3]))
        out, seen_text, per_page, table_pages = [], set(), {}, set()
        for sc, kind, doc, page, text, box, _, _ in scored:
            if (doc, page, text[:120]) in seen_text or per_page.get((doc, page), 0) >= 2:
                continue
            # Do not attach a weaker second random table from the same page when a stronger table on that page already matched
            if kind == "random_table" and (doc, page) in table_pages:
                continue
            seen_text.add((doc, page, text[:120]))
            per_page[(doc, page)] = per_page.get((doc, page), 0) + 1
            if kind == "random_table":
                table_pages.add((doc, page))
            out.append((doc, page, text, box))
            if len(out) >= 8:
                break
        return out
