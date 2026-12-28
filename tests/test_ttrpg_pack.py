"""Tests for the TTRPG domain pack: parsers (text, two-column, scanned/OCR), lookup filters and end-to-end answers.

All test material here is original synthetic game text.
"""
import io

from PIL import Image, ImageDraw
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from pdfrag import document, packs, plain
from pdfrag.ingest import ingest
from pdfrag.layout import Block
from pdfrag.reader import Reader
from pdfrag.store import Store
from test_ingest import Vectors
from test_odd_files import make


def _make_scanned_pdf(path, lines):
    """Render synthetic lines into a raster image PDF (no text layer) to exercise OCR + pack extraction."""
    img = Image.new("RGB", (1200, 1600), "white")
    draw = ImageDraw.Draw(img)
    y = 80
    for line in lines:
        draw.text((80, y), line, fill="black")
        y += 42
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    from reportlab.lib.utils import ImageReader
    c = canvas.Canvas(str(path), pagesize=letter)
    c.drawImage(ImageReader(buf), 0, 0, width=letter[0], height=letter[1])
    c.showPage()
    c.save()
    return path


def test_pack_discovery_and_generic_unchanged():
    available = packs.names()
    assert available[0] == "generic"
    assert "ttrpg" in available
    ttrpg = packs.load("ttrpg")
    generic = packs.load("generic")
    assert ttrpg.name == "ttrpg"
    assert generic.name == "generic"
    assert generic.rules == ""
    assert generic.queries("bone hound ac hp cr 5") == []
    assert ttrpg.rules and all(line.startswith("- ") for line in ttrpg.rules.splitlines())


def test_queries_expansion():
    p = packs.load("ttrpg")
    q1 = p.queries("what is the ac and hp of the bone hound cr5")
    assert len(q1) == 1
    assert "Armor Class" in q1[0] and "Hit Points" in q1[0] and "Challenge Rating 5" in q1[0]

    q2 = p.queries("undead statblock dc 14 wis save")
    assert len(q2) == 1
    assert "stat block" in q2[0] and "Wisdom" in q2[0]

    q3 = p.queries("harbor rumor table")
    assert len(q3) == 1
    assert "harbour" in q3[0] and "rumour" in q3[0]

    # Plain non-TTRPG query gets no extra wording
    assert p.queries("when does the lease expire") == []


def test_statblock_parsers_all_formats():
    p = packs.load("ttrpg")
    blocks = [
        # 1. Classic 5e style stat block
        Block("heading", (50, 50, 250, 70), "Bone Hound", 14, True, level=3),
        Block("text", (50, 75, 450, 95), "Medium undead, neutral evil", 10),
        Block("text", (50, 100, 450, 160),
              "Armor Class 14 (ribcage plating) Hit Points 52 (8d8 + 16) Speed 40 ft. "
              "STR 16 (+3) DEX 14 (+2) CON 15 (+2) INT 4 (-3) WIS 12 (+1) CHA 6 (-2) "
              "Challenge 2 (450 XP)", 10),
        Block("heading", (50, 165, 200, 180), "Actions", 11, True, level=4),
        Block("text", (50, 185, 450, 220),
              "Jaw Snap. Melee attack +5 to hit, reach 5 ft., hit deals 2d6 + 3 piercing damage and target must pass a DC 13 Strength save or be knocked prone.", 10),

        # 2. Key-value table stat block with fractional CR and legendary/lair actions
        Block("caption", (50, 240, 260, 255), "Table 1-1: Glass Regent · Large construct", 11),
        Block("table", (50, 260, 450, 400), rows=[
            ["Field", "Value"],
            ["CR", "1/2"],
            ["AC", "17 (fused quartz)"],
            ["HP", "33 (6d8 + 6)"],
            ["Speed", "25 ft."],
            ["Legendary Resistance", "1/day"],
            ["Lair Action", "On initiative 20, prism beams flash across the gallery (DC 14 Dex save)."],
        ], header=True),

        # 3. Single-creature horizontal stat block table
        Block("text", (50, 420, 220, 435), "Cinder Beetles", 11),
        Block("table", (50, 440, 450, 480), rows=[
            ["CR", "AC", "HP", "Mandible", "Swarm size"],
            ["1/4", "13", "11", "1d4+1 fire", "2d4"],
        ], header=True),

        # 4. CR appendix summary table
        Block("table", (50, 500, 450, 580), rows=[
            ["Creature", "CR", "Habitat"],
            ["Ash Moth", "1/8", "Volcanic vents"],
            ["Cinder Wyrm", "7", "Basalt caves"],
        ], header=True),
    ]
    ents = p.entities(blocks)
    by_name = {name: (kind, data, text, box) for kind, name, data, text, box in ents}

    assert by_name["Bone Hound"][0] == "statblock"
    bh = by_name["Bone Hound"][1]
    assert bh["cr"] == 2.0 and bh["ac"] == 14 and bh["hp"] == 52
    assert bh["abilities"]["str"] == 16 and bh["dcs"] == [13]
    assert bh["has_lair"] is False and "Jaw Snap" in by_name["Bone Hound"][2]

    assert by_name["Glass Regent"][0] == "statblock"
    gr = by_name["Glass Regent"][1]
    assert gr["cr"] == 0.5 and gr["cr_text"] == "1/2" and gr["ac"] == 17 and gr["hp"] == 33
    assert gr["has_legendary"] is True and gr["has_lair"] is True and gr["dcs"] == [14]

    assert by_name["Cinder Beetles"][0] == "statblock"
    assert by_name["Cinder Beetles"][1]["cr"] == 0.25 and by_name["Cinder Beetles"][1]["ac"] == 13

    assert by_name["Ash Moth"][1]["cr"] == 0.125 and by_name["Ash Moth"][1]["summary_only"] is True
    assert by_name["Cinder Wyrm"][1]["cr"] == 7.0 and by_name["Cinder Wyrm"][1]["summary_only"] is True


def test_spells_magic_items_random_tables_locations_and_npcs():
    p = packs.load("ttrpg")
    blocks = [
        # Spell block
        Block("heading", (50, 20, 220, 35), "Cinder Veil", 13, True, level=3),
        Block("text", (50, 40, 400, 55), "2nd-level abjuration (ritual)", 10),
        Block("text", (50, 60, 450, 80), "Casting Time: 1 action Range: Self Components: V, S, M (ash) Duration: Concentration, up to 10 minutes", 10),
        Block("text", (50, 85, 450, 110), "A curtain of warm embers orbits you, granting resistance to cold damage.", 10),

        # Spell errata revision
        Block("text", (50, 120, 450, 150), "Errata: amend the entry for Cinder Veil, a level 2 abjuration, to give a duration of 1 hour.", 10),

        # Magic item
        Block("heading", (50, 160, 240, 175), "Compass of Quiet Tides", 13, True, level=3),
        Block("text", (50, 180, 450, 200), "Rarity: Rare Attunement: Required Value: 1,400 gp Capacity: 3 charges", 10),
        Block("text", (50, 205, 450, 235), "Spend 1 charge to calm rough waters in a 60-foot radius for 10 minutes.", 10),

        # Magic item table
        Block("table", (50, 245, 450, 295), rows=[
            ["Piece", "Bonus or AC", "Damage", "Virtue"],
            ["Stormhook Halberd", "+1", "1d10+1 slashing", "Pulls a struck foe 5 ft closer."],
        ], header=True),

        # Random table (list format)
        Block("heading", (50, 310, 340, 325), "Wilderness Encounters at Night (d6)", 13, True, level=3),
        Block("item", (50, 330, 450, 345), "1. 1d4 lantern wolves stalking the camp perimeter.", 10),
        Block("item", (50, 350, 450, 365), "2. A lost tinker repairing a splintered cart wheel.", 10),
        Block("item", (50, 370, 450, 385), "3. Cold mist drifts down; visibility drops to 20 ft.", 10),
        Block("item", (50, 390, 450, 405), "4. Distant chimes from a sunken bell-post.", 10),

        # Random table (grid format with split continuation row)
        Block("caption", (50, 420, 300, 435), "Harbour Weather (d4)", 11),
        Block("table", (50, 440, 450, 500), rows=[
            ["d4", "Sky", "Effect"],
            ["1", "Clear", "Good visibility"],
            ["2", "Fog", "Disadvantage on sight checks"],
            ["3", "Squall", "DC 12 navigation check"],
        ], header=True),
        Block("table", (50, 502, 450, 520), rows=[
            ["4", "Gale", "No vessels leave port"],
        ], header=False),

        # District heading + bulleted NPC roster
        Block("heading", (50, 535, 250, 550), "Harbour District", 14, True, level=2),
        Block("heading", (50, 555, 220, 570), "Notable NPCs", 12, True, level=3),
        Block("item", (50, 575, 450, 590), "• Captain Mara Vance (Harbour Warden): Runs the chain boom at dusk.", 10),
        Block("item", (50, 595, 450, 610), "• Old Barnaby — Ferryman: Knows every submerged piling in the basin.", 10),

        # NPC roster table
        Block("table", (50, 625, 450, 690), rows=[
            ["Name", "Role", "District", "Secret"],
            ["Tessa Flint", "Quartermaster", "Harbour District", "Sells spare signal flares to smugglers."],
        ], header=True),
    ]
    ents = p.entities(blocks)
    kinds = {(k, n): d for k, n, d, _, _ in ents}

    assert ("spell", "Cinder Veil") in kinds
    revisions = [d for k, n, d, _, _ in ents if k == "spell" and n == "Cinder Veil" and d.get("revision")]
    assert len(revisions) == 1 and "1 hour" in revisions[0]["duration"]

    mi = kinds[("magic_item", "Compass of Quiet Tides")]
    assert mi["rarity"] == "rare" and mi["attunement"] is True and mi["value_gp"] == 1400 and mi["charges"] == 3
    assert kinds[("magic_item", "Stormhook Halberd")]["bonus"] == "+1"

    rt_list = kinds[("random_table", "Wilderness Encounters at Night (d6)")]
    assert rt_list["die"] == "d6" and rt_list["category"] == "encounter" and rt_list["row_count"] == 4

    rt_grid = kinds[("random_table", "Harbour Weather (d4)")]
    assert rt_grid["die"] == "d4" and rt_grid["row_count"] == 4  # merged split row 4!

    assert kinds[("npc", "Captain Mara Vance")]["location"] == "Harbour District"
    assert kinds[("npc", "Old Barnaby")]["location"] == "Harbour District"
    assert kinds[("npc", "Tessa Flint")]["location"] == "Harbour District"


def test_two_column_pdf_and_scanned_markdown_layouts(tmp_path):
    """Verify entity extraction on a real two-column PDF and on VLM-rescanned Markdown blocks."""
    def draw_two_col(c, _):
        # Realistic two-column book page (left column x=50..280, right column x=320..560)
        c.setFont("Helvetica-Bold", 13)
        c.drawString(50, 730, "Bone Hound")
        c.setFont("Helvetica", 10)
        left = [
            "Bone hounds prowl abandoned harbour vaults and",
            "sea caves where old shipwrights buried their",
            "dead beneath salt-cured timbers. They hunt in",
            "silent packs and answer the call of necromancers",
            "who carry a whistle carved from driftwood.",
            "",
            "Medium undead, neutral evil",
            "Armour Class: 15 (ribcage plating)",
            "Hit Points: 58 (9d8 + 18)",
            "Speed: 40 ft.",
            "STR 16 (+3) DEX 14 (+2) CON 15 (+2)",
            "INT 4 (-3) WIS 12 (+1) CHA 6 (-2)",
            "Challenge Rating: 3",
            "Bite: +5 to hit, 2d6+3 piercing damage.",
            "DC 13 Strength save or knocked prone.",
            "",
            "Bone hounds never retreat once blood is drawn",
            "and ignore torches unless struck by holy water.",
        ]
        y = 710
        for ln in left:
            if ln:
                c.drawString(50, y, ln)
            y -= 14

        c.setFont("Helvetica-Bold", 13)
        c.drawString(320, 730, "Frost Tether")
        c.setFont("Helvetica", 10)
        right = [
            "Level 2 conjuration",
            "Casting Time: 1 action",
            "Range: 60 ft.",
            "Components: V, S",
            "Duration: Concentration, up to 1 minute",
            "Chains of biting rime erupt from the floor and",
            "bind a single creature you can see in range.",
            "The target must succeed on a Strength saving",
            "throw or be restrained until the spell ends.",
            "",
            "At the end of each of its turns, a restrained",
            "creature may repeat the saving throw to break",
            "the frozen links and regain its movement.",
            "",
            "Mariners use a weaker variant of this rite to",
            "keep loose casks from rolling across wet decks",
            "during winter squalls on the outer estuary.",
        ]
        y = 710
        for ln in right:
            if ln:
                c.drawString(320, y, ln)
            y -= 14

    pdf = make(tmp_path / "twocol.pdf", draw_two_col, pages=1)
    pack = packs.load("ttrpg")
    with Reader(pdf) as r:
        pages_raw = [r.page(0)[0]]
    blocks = document.layout(pages_raw)[0]
    ents = pack.entities(blocks)
    by_name = {n: (k, d) for k, n, d, _, _ in ents}
    assert by_name["Bone Hound"][0] == "statblock"
    assert by_name["Bone Hound"][1]["ac"] == 15 and by_name["Bone Hound"][1]["cr"] == 3.0
    assert by_name["Frost Tether"][0] == "spell"
    assert by_name["Frost Tether"][1]["level"] == 2 and by_name["Frost Tether"][1]["school"] == "conjuration"

    # Scanned / VLM Markdown page (simulates enrich.rescan output with an OCR typo in a rumour table)
    scanned_md = """# Dockside Zine

## Rumours (d6)

| d6 | Rumour |
|---|---|
| 1 | Captain Vance hid a silver key under Pier Nine. |
| 2 | Synde Morrow meets a marsh hag at low tide. |
| 3 | The old bell rings on its own before a squall. |

### Bog Stalker

Type: Medium undead
CR: 5
AC: 14
HP: 78 (12d8 + 24)
Speed: 30 ft., swim 30 ft.
"""
    md_blocks = document.from_markdown(scanned_md)
    md_ents = pack.entities(md_blocks)
    md_kinds = {(k, n): d for k, n, d, _, _ in md_ents}
    assert ("random_table", "Rumours (d6)") in md_kinds
    assert ("statblock", "Bog Stalker") in md_kinds
    assert md_kinds[("statblock", "Bog Stalker")]["cr"] == 5.0

    # Also exercise a rasterized image-only PDF through pure-geometry Reader scan analysis (GPU OCR runs in enrich)
    scan_pdf = _make_scanned_pdf(tmp_path / "scan.pdf", [
        "Mire Stalker",
        "Medium undead",
        "Armor Class: 14",
        "Hit Points: 65",
        "Challenge Rating: 4",
        "Speed: 30 ft.",
    ])
    with Reader(scan_pdf) as r:
        raw_page, status, _ = r.page(0)
    assert status in ("ocr", "image-only")
    assert getattr(raw_page, "scan_boxes", []) or raw_page.figs
    scan_blocks = document.layout([raw_page])[0]
    assert isinstance(pack.entities(scan_blocks), list)


def test_lookup_filters_and_end_to_end_answer(tmp_path):
    """End-to-end test: ingest synthetic TTRPG PDF, verify lookup for stat block, district NPCs, CR filter and roll table."""
    def draw(c, i):
        c.setFont("Helvetica-Bold", 13)
        if i == 0:
            c.drawString(60, 730, "Bone Hound")
            c.setFont("Helvetica", 10)
            y = 710
            for ln in [
                "Medium undead, neutral evil",
                "Armour Class: 15 (ribcage plating)",
                "Hit Points: 52 (8d8 + 16)",
                "Speed: 40 ft.",
                "Challenge Rating: 5",
                "Bite: +6 to hit, 2d6+4 piercing (DC 14 Con save or frightened).",
            ]:
                c.drawString(60, y, ln)
                y -= 16
        elif i == 1:
            c.drawString(60, 730, "Harbour District")
            c.setFont("Helvetica-Bold", 11)
            c.drawString(60, 708, "Notable NPCs")
            c.setFont("Helvetica", 10)
            c.drawString(60, 688, "• Captain Mara Vance (Harbour Warden): Controls the harbour chain at night.")
            c.drawString(60, 670, "• Old Barnaby — Ferryman: Rows travellers across the foggy basin.")
        else:
            c.drawString(60, 730, "Wilderness Encounters at Night (d6)")
            c.setFont("Helvetica", 10)
            y = 708
            for ln in [
                "1. 1d4 lantern wolves circling the firelight.",
                "2. A lost peddler with a broken wagon axle.",
                "3. Heavy bog fog rolling in for 1d4 hours.",
                "4. A lone watchman warning of bandits ahead.",
            ]:
                c.drawString(60, y, ln)
                y -= 16

    pdf = make(tmp_path / "campaign.pdf", draw, pages=3)
    ttrpg = packs.load("ttrpg")
    generic = packs.load("generic")

    s_ttrpg = Store(tmp_path / "ttrpg.db")
    ingest(s_ttrpg, Vectors(), pdf, pack=ttrpg)

    s_gen = Store(tmp_path / "generic.db")
    ingest(s_gen, Vectors(), pdf, pack=generic)
    assert s_gen.db.execute("SELECT COUNT(*) FROM entities").fetchone()[0] == 0

    all_docs = {1}
    # 1. Stat block lookup
    h_bh = ttrpg.look_up(s_ttrpg, "what is the AC of the bone hound", all_docs)
    assert h_bh and h_bh[0][1] == 1 and "Armour Class: 15" in h_bh[0][2]

    # 2. CR + type lookup
    h_cr = ttrpg.look_up(s_ttrpg, "undead around cr5 in my books", all_docs)
    assert h_cr and h_cr[0][1] == 1 and "Bone Hound" in h_cr[0][2]

    # 3. District NPC lookup
    h_npc = ttrpg.look_up(s_ttrpg, "which NPCs are in the harbour district", all_docs)
    npc_texts = " ".join(t for _, p, t, _ in h_npc if p == 2)
    assert "Captain Mara Vance" in npc_texts and "Old Barnaby" in npc_texts

    # 4. Random table lookup
    h_tbl = ttrpg.look_up(s_ttrpg, "roll table for wilderness encounters at night", all_docs)
    assert h_tbl and h_tbl[0][1] == 3 and "lantern wolves" in h_tbl[0][2]

    # 5. Unread filtering (docs excludes doc 1)
    assert ttrpg.look_up(s_ttrpg, "what is the AC of the bone hound", set()) == []

    # 6. End-to-end plain.answer passes pack rules, queries and evidence
    seen_prompt = {}

    class Chat:
        ctx, sees = 16384, False
        def stream(self, talk, **_):
            seen_prompt["system"] = talk[0]["content"]
            seen_prompt["user"] = talk[-1]["content"]
            return iter(["Answer: The Bone Hound has Armour Class 15 [1]."])

    events = list(plain.answer(s_ttrpg, Vectors(), Chat(), "what is the AC of the bone hound", pack=ttrpg))
    ev = next(e["evidence"] for e in events if "evidence" in e)
    assert ev[0][1].startswith("Bone Hound")
    assert "stat block" in seen_prompt["system"].casefold()
    assert "Armour Class: 15" in seen_prompt["user"]


def test_non_ttrpg_prose_produces_no_spurious_statblocks_or_spells():
    """Ordinary lease / technical text should not trigger TTRPG stat block or spell extraction."""
    p = packs.load("ttrpg")
    blocks = [
        Block("heading", (50, 50, 300, 70), "Section 4: Security Deposit", 13, True, level=2),
        Block("text", (50, 80, 450, 140),
              "The Tenant shall pay a deposit of $1,500 within 10 days. The Landlord shall return the deposit within 30 days of lease termination.", 10),
        Block("heading", (50, 160, 300, 180), "Rear Caliper Bolt Torque", 13, True, level=2),
        Block("table", (50, 190, 450, 260), rows=[
            ["Fastener", "Torque", "Thread"],
            ["Caliper mounting bolt", "35 Nm", "M10"],
            ["Banjo bolt", "28 Nm", "M10"],
        ], header=True),
    ]
    ents = p.entities(blocks)
    assert not any(k in ("statblock", "spell", "magic_item", "random_table") for k, _, _, _, _ in ents)


def test_cr_ranges_spell_filters_ocr_rumour_and_per_row_precision(tmp_path):
    """Verify CR range/under/over filters, spell level/school filters, OCR-typo rumour matching, and no cross-row table false positives."""
    p = packs.load("ttrpg")
    store = Store(tmp_path / "filters.db")
    doc = store.add_doc("sha-filters", tmp_path / "synthetic.pdf", "Synthetic Campaign")
    blocks = [
        # OSR-style stat block
        Block("heading", (50, 20, 220, 35), "Salt Ghoul", 13, True, level=3),
        Block("text", (50, 40, 450, 75), "Medium undead. AC 15, HD 4 (18 hp), CR 1, Speed 30 ft., Attacks: 2 claws (1d6).", 10),
        # Higher CR undead
        Block("heading", (50, 90, 220, 105), "Tide Lich", 13, True, level=3),
        Block("text", (50, 110, 450, 150), "Medium undead. AC 17, HP 120, CR 8, Speed 30 ft.", 10),
        # Spell register table
        Block("table", (50, 170, 450, 250), rows=[
            ["Spell", "Level", "School", "Effect"],
            ["Spark Glow", "0", "Evocation", "Soft lantern light for 1 hour."],
            ["Salt Ward", "2", "Abjuration", "Wards a doorway against undead."],
        ], header=True),
        # Scanned/OCR rumour table with a typo ("Synde Morrow" for "Syndic Morrow")
        Block("heading", (50, 270, 260, 285), "Dockside Rumours (d4)", 13, True, level=3),
        Block("table", (50, 290, 450, 390), rows=[
            ["d4", "Rumour"],
            ["1", "A sunken lighthouse bell glows beneath the northern pier."],
            ["2", "Synde Morrow secretly pays tribute to the fen witch."],
            ["3", "Three copper lanterns vanished from the customhouse vault."],
            ["4", "A reef of iron teeth snags trawlers at low tide."],
        ], header=True),
    ]
    store.set_entities(doc, 1, p.entities(blocks))
    store.finish_doc(doc, 1)

    # CR filters
    under2 = p.look_up(store, "undead under cr 2", {doc})
    assert any("Salt Ghoul" in t for _, _, t, _ in under2) and not any("Tide Lich" in t for _, _, t, _ in under2)
    over7 = p.look_up(store, "monsters cr 7+", {doc})
    assert any("Tide Lich" in t for _, _, t, _ in over7) and not any("Salt Ghoul" in t for _, _, t, _ in over7)

    # Spell level & school filter
    abj = p.look_up(store, "level 2 abjuration spells", {doc})
    assert any("Salt Ward" in t for _, _, t, _ in abj)
    cantrips = p.look_up(store, "which cantrips are in my books", {doc})
    assert any("Spark Glow" in t for _, _, t, _ in cantrips)

    # OCR-garbled proper name in a single rumour row DOES match, and narrows to header + matching row (not unrelated rows)
    rumour_hit = p.look_up(store, "syndic morrow paying the witch", {doc})
    assert rumour_hit and "Synde Morrow" in rumour_hit[0][2] and "copper lanterns" not in rumour_hit[0][2]

    # Asking for the random table itself returns the full table with all rows
    full_tbl = p.look_up(store, "d4 dockside rumours table", {doc})
    assert full_tbl and "Synde Morrow" in full_tbl[0][2] and "copper lanterns" in full_tbl[0][2]

    # Two words in DIFFERENT rows ("lighthouse" in row 1, "reef" in row 4) must NOT false-positive on a non-table query
    cross_row = p.look_up(store, "depth of the reef beside the lighthouse", {doc})
    assert not any("Synde Morrow" in t for _, _, t, _ in cross_row)

    # Possessive-without-apostrophe role lookup and cross-book entity-to-rumour expansion
    store2 = Store(tmp_path / "cross.db")
    d2 = store2.add_doc("sha-cross", tmp_path / "cross.pdf", "Cross Book")
    store2.set_entities(d2, 1, p.entities([
        Block("table", (50, 20, 450, 90), rows=[
            ["Name", "Role", "Look"],
            ["Bramwell Tide", "Harbourmaster", "Keeps a tame gull named Pip."],
        ], header=True),
        Block("heading", (50, 110, 220, 125), "Fen Crone", 13, True, level=3),
        Block("text", (50, 130, 450, 170), "Type: Fey humanoid (hag) CR: 5 AC: 14 HP: 78 Habitat: Deep fen", 10),
        Block("heading", (50, 190, 250, 205), "Tavern Rumours (d4)", 13, True, level=3),
        Block("table", (50, 210, 450, 280), rows=[
            ["d4", "Rumour"],
            ["1", "The Fen Crone trades silver pins for stolen shadows."],
            ["2", "The east pier needs new caulking."],
        ], header=True),
    ]))
    store2.finish_doc(d2, 1)
    hm = p.look_up(store2, "whats the harbormasters pet bird called", {d2})
    assert any("Bramwell Tide" in t for _, _, t, _ in hm)
    all_hag = p.look_up(store2, "pull everything on the swamp hag across my books", {d2})
    assert any("Fen Crone" in t and "CR: 5" in t for _, _, t, _ in all_hag)
    assert any("silver pins" in t for _, _, t, _ in all_hag)


def test_eval_tools_default_pack_is_generic_unchanged(tmp_path):
    """Verify --pack defaults to generic in eval_search, eval_evidence and ask_batch, leaving default behavior unchanged."""
    import pathlib
    import subprocess
    import sys

    root = pathlib.Path(__file__).resolve().parents[1]
    for script in ("tools/eval_search.py", "tools/eval_evidence.py", "tools/ask_batch.py"):
        out = subprocess.run([sys.executable, str(root / script), "--help"], capture_output=True, text=True, check=True)
        assert "--pack" in out.stdout and "default: generic" in out.stdout

    # Verify generic pack returns identical empty results to BasePack on a populated store
    store = Store(tmp_path / "gen.db")
    doc = store.add_doc("sha-gen", tmp_path / "doc.pdf", "Plain Doc")
    store.finish_doc(doc, 1)
    g = packs.load("generic")
    assert g.entities([Block("text", (0, 0, 100, 20), "Armor Class 15 Hit Points 50 CR 2", 10)]) == []
    assert g.queries("ac hp cr 5") == []
    assert g.look_up(store, "bone hound", {doc}) == []


def test_overview_guard_typo_dungeon_summary_dedup_and_companion_lore_page(tmp_path):
    """Verify overview guard, book-phrase exclusion, 1-letter dungeon typo, summary dedup, and companion lore page."""
    p = packs.load("ttrpg")
    store = Store(tmp_path / "v5.db")
    doc = store.add_doc("sha-v5", tmp_path / "bestiary.pdf", "Synthetic Bestiary")
    store.add_page(doc, 1, "text", "### Briar Witch\nThe Briar Witch has seven silver knuckles on each hand and dwells in old reed-weirs.")
    store.add_page(doc, 2, "text", "### Briar Witch\nType: Fey humanoid (hag), neutral evil\nCR: 5\nAC: 14\nHP: 68\n")
    store.set_entities(doc, 2, p.entities([
        Block("heading", (50, 20, 220, 35), "Briar Witch", 13, True, level=3),
        Block("text", (50, 40, 450, 90), "Type: Fey humanoid (hag), neutral evil\nCR: 5\nAC: 14\nHP: 68\nHabitat: Deep fen", 10),
        Block("heading", (50, 110, 240, 125), "Blackvault Crypt", 13, True, level=3),
        Block("text", (50, 130, 450, 170), "Three flooded crypt levels beneath the watchtower with iron gates and pit traps.", 10),
        Block("table", (50, 190, 450, 240), rows=[
            ["Spell", "Level", "School", "Principal operation"],
            ["Mire Seal", "—", "—", "see Revisions"],
        ], header=True),
        Block("heading", (50, 260, 220, 275), "Revisions", 13, True, level=2),
        Block("text", (50, 280, 450, 330), "Amend the entry for Mire Seal, a level 2 abjuration spell: its duration is now 1 hour instead of 10 minutes.", 10),
    ]))
    store.finish_doc(doc, 2)

    # 1. Whole-document overview queries return [] so core whole-document reading isn't disrupted
    assert p.look_up(store, "quick rundown of the bestiary adventure for tomorrow", {doc}) == []
    assert p.look_up(store, "what's actually in the bestiary pdf so i know what to print", {doc}) == []

    # 2. 1-letter typo on a distinctive dungeon name matches the location
    typo_hits = p.look_up(store, "prepping the blackvaul dungeon levels and traps", {doc})
    assert any("Blackvault Crypt" in t for _, _, t, _ in typo_hits)

    # 3. Book references ("in the crypt book") do NOT false-match unrelated locations
    book_ref = p.look_up(store, "mudlark ghouls in the fen book vs ghosts in the crypt book", {doc})
    assert not any("Blackvault Crypt" in t for _, _, t, _ in book_ref)

    # 4. Summary-only spell register row ("see Revisions") is dropped when the full revision matched
    spell_hits = p.look_up(store, "mire seal duration", {doc})
    assert spell_hits and any("1 hour" in t for _, _, t, _ in spell_hits)
    assert not any("see Revisions" in t for _, _, t, _ in spell_hits)

    # 5. "pull everything" on a matched stat block also surfaces its companion lore page (page p - 1)
    all_hits = p.look_up(store, "pull everything on the swamp hag across my books", {doc})
    assert any(pg == 2 and "CR: 5" in t for _, pg, t, _ in all_hits)
    assert any(pg == 1 and "seven silver knuckles" in t for _, pg, t, _ in all_hits)

    # 6. Non-NPC location question does not flood results with NPCs; table worked-example surfaces page p + 1
    store3 = Store(tmp_path / "v6.db")
    d3 = store3.add_doc("sha-v6", tmp_path / "port.pdf", "Synthetic Port")
    store3.add_page(d3, 1, "text", "### Lower Dock\nLower Dock gates close at dusk.\n### Tavern Name Generator\n| d4 | Name |\n| 1 | Lamprey |")
    store3.add_page(d3, 2, "text", "### Worked Example\nRolling 1 yields The Rusty Lamprey tavern.")
    store3.set_entities(d3, 1, p.entities([
        Block("heading", (50, 20, 200, 35), "Lower Dock", 13, True, level=3),
        Block("text", (50, 40, 450, 70), "Lower Dock sits beside the stone pier and closes its gates at dusk.", 10),
        Block("heading", (50, 80, 200, 95), "Notable NPCs", 12, True, level=3),
        Block("item", (50, 100, 450, 125), "• Old Gerran (Dock Sweeper): Knows every barrel on Lower Dock.", 10),
        Block("heading", (50, 140, 260, 155), "Tavern Generator (d4)", 13, True, level=3),
        Block("table", (50, 160, 450, 220), rows=[["d4", "Name"], ["1", "Lamprey"], ["2", "Anchor"]], header=True),
    ]))
    store3.finish_doc(d3, 2)
    curfew = p.look_up(store3, "what time do they shut lower dock at night", {d3})
    assert not any("Old Gerran" in t for _, _, t, _ in curfew)
    ex = p.look_up(store3, "tavern generator with the lamprey example which book", {d3})
    assert ex and ex[0][1] == 2 and "Rusty Lamprey" in ex[0][2]

    # 7. Adjective+noun 2-word weather phrase ("black squall") matches across two tables; distinctive name + creature type
    # matches partial monster names without false-matching generic coastal prefixes; non-stat question surfaces companion lore page.
    store4 = Store(tmp_path / "v8.db")
    d4 = store4.add_doc("sha-v8", tmp_path / "weather.pdf", "Synthetic Weather & Undead")
    store4.add_page(d4, 1, "text", "### Briar Witch\nThe Briar Witch demands one silver oath as her bargain price.")
    store4.add_page(d4, 2, "text", "### Briar Witch\nType: Fey humanoid (hag)\nCR: 5\nAC: 14\nHP: 68\n")
    store4.set_entities(d4, 1, p.entities([
        Block("heading", (50, 20, 260, 35), "Harbour Weather (d6)", 13, True, level=3),
        Block("table", (50, 40, 450, 120), rows=[
            ["d6", "Condition", "Effect"],
            ["1", "Calm", "Smooth sailing."],
            ["6", "Black Squall", "No ship leaves harbour under any circumstances."],
        ], header=True),
        Block("heading", (50, 140, 260, 155), "Ashen Chorister", 13, True, level=3),
        Block("text", (50, 160, 450, 200), "Medium undead. CR 1/2, AC 11, HP 13, Speed 25 ft.", 10),
        Block("heading", (50, 210, 260, 225), "Brine-Shroud", 13, True, level=3),
        Block("text", (50, 230, 450, 270), "Medium undead. CR 2, AC 12, HP 32, Speed 20 ft.", 10),
    ]))
    store4.set_entities(d4, 2, p.entities([
        Block("heading", (50, 20, 260, 35), "Sea Weather (d12)", 13, True, level=3),
        Block("table", (50, 40, 450, 120), rows=[
            ["d12", "Weather", "Rule"],
            ["12", "Black Squall", "Ships may still leave harbour on a DC 18 navigation check."],
        ], header=True),
        Block("heading", (50, 140, 260, 155), "Briar Witch", 13, True, level=3),
        Block("text", (50, 160, 450, 200), "Type: Fey humanoid (hag), neutral evil\nCR: 5\nAC: 14\nHP: 68\n", 10),
    ]))
    store4.finish_doc(d4, 2)

    squall = p.look_up(store4, "can a boat leave harbor in a black squall", {d4})
    squall_txt = " ".join(t for _, _, t, _ in squall)
    assert "No ship leaves harbour" in squall_txt and "DC 18 navigation check" in squall_txt

    undead_cmp = p.look_up(store4, "undead fodder: ashen choir thing vs brine wight stats", {d4})
    assert any("Ashen Chorister" in t for _, _, t, _ in undead_cmp)
    assert not any("Brine-Shroud" in t for _, _, t, _ in undead_cmp)

    bargain = p.look_up(store4, "what is the briar witch bargain price", {d4})
    assert bargain and bargain[0][1] == 1 and "silver oath" in bargain[0][2]


def test_ocr_die_confusion_and_bare_continuation_rolls():
    """Scanned tables with OCR die typos (dl2, d2O) or dropped pipe borders (bare sequential rows) still extract cleanly."""
    p = packs.load("ttrpg")
    # 1. OCR read "d12" as "dl2" in table header and caption
    blocks_ocr = document.from_markdown(
        "Known for / What's wrong: roll one dl2 for each column\n\n"
        "| dl2 | Known for | What's wrong |\n"
        "| --- | --- | --- |\n"
        "| 1 | Loud parrot | Tilted floor |\n"
        "| 2 | Hot eel pie | Missing stools |\n"
        "| 3 | Cheap rum | Leaky roof |\n"
    )
    ents = p.entities(blocks_ocr)
    tables = [(n, d) for k, n, d, _, _ in ents if k == "random_table"]
    assert len(tables) == 1
    assert tables[0][1]["die"] == "d12"
    assert tables[0][1]["row_count"] == 3

    # 2. Continuation roll table whose pipe borders dropped into bare numbered paragraphs (rows 12-16)
    blocks_cont = document.from_markdown(
        "12 The harbour clerk only accepts bribes in aged goat cheese from the hills.\n\n"
        "13 A drowned lantern-bearer walks the slipway whenever the mist rolls in.\n\n"
        "14 Bailiff Venn has been rowing out at dusk to bargain with the Bog Crone.\n\n"
        "15 Three crewmen woke up with matching iron keys knotted in their hair.\n\n"
        "16 The night market on the old hulk opens only during spring low tide.\n"
    )
    ents_cont = p.entities(blocks_cont)
    cont_tables = [(n, d, t) for k, n, d, t, _ in ents_cont if k == "random_table"]
    assert len(cont_tables) == 1
    assert cont_tables[0][1]["die"] == "d20"
    assert cont_tables[0][1]["row_count"] == 5
    assert "Bailiff Venn" in cont_tables[0][2]

    # 3. Short numbered room titles (non-prose) must not falsely become a random table
    blocks_rooms = [
        Block("text", (50, 40, 260, 55), "1 North Gatehouse", 10),
        Block("text", (50, 60, 260, 75), "2 Cold Cellar", 10),
        Block("text", (50, 80, 260, 95), "3 Inner Vault", 10),
        Block("text", (50, 100, 260, 115), "4 Crypt Stairs", 10),
    ]
    assert not any(k == "random_table" for k, *_ in p.entities(blocks_rooms))







def test_a_short_bold_stat_line_does_not_end_the_block_of_its_creature():
    pack = packs.load("ttrpg")
    B = lambda kind, text, rows=(): Block(kind, (50, 50, 300, 60), text, 10, rows=[list(r) for r in rows], level=2 if kind == "heading" else 0)

    def creature(name, ac, cr, scores):
        return [B("heading", name), B("text", "Medium beast, unaligned"), B("heading", f"Armor Class {ac}"), B("text", "Hit Points 38 (6d8 + 2) Speed 30 ft., swim 30 ft."), *scores,
                B("text", f"Skills Stealth +4 Senses darkvision 60 ft. Challenge {cr} ({200 * cr} XP)"), B("text", "Patient. The creature can stay still for days and is taken for scenery."),
                B("heading", "Actions"), B("text", "Rake. Melee Weapon Attack: +5 to hit, reach 5 ft., one target. Hit: 7 (1d8 + 3) slashing damage.")]
    ways = ([B("heading", "STR DEX CON INT WIS CHA"), B("text", "14 (+2) 12 (+1) 13 (+1) 6 (-2) 10 (+0) 7 (-2)")], [B("table", "", [["STR", "DEX", "CON"], ["14", "12", "13"]])],
            [B("heading", "STR DEX CON INT WIS CHA"), B("table", "", [["14", "12", "13"], ["(+2)", "(+1)", "(+1)"]])])
    for scores in ways:
        page = creature("Gloam Otter", 14, 2, scores) + creature("Bell Wraith", 17, 5, scores) + [B("heading", "Weather"), B("text", "It rains in the Low Weald on most days of the year.")]
        found = {name: (data, text) for kind, name, data, text, _ in pack.entities(page) if kind == "statblock"}
        assert {n: (d.get("ac"), d.get("cr"), d.get("hp")) for n, (d, _) in found.items()} == {"Gloam Otter": (14, 2, 38), "Bell Wraith": (17, 5, 38)}
        assert all("Rake." in t and "Patient." in t and "rains" not in t for _, t in found.values()) and "Bell" not in found["Gloam Otter"][1]
        assert [b.kind for b in page[:3]] == ["heading", "text", "heading"]


def test_a_spell_with_one_short_bold_line_stays_whole():
    pack = packs.load("ttrpg")
    B = lambda kind, text: Block(kind, (50, 50, 300, 60), text, 10, level=2 if kind == "heading" else 0)
    for bold in ("Components: V", "Range: Self", "Duration: 1 hour", "Casting Time: 1 action"):
        lines = ["Casting Time: 1 action", "Range: Self", "Components: V", "Duration: 1 hour"]
        page = [B("heading", "Ash Step"), B("text", "2nd-level conjuration"), *(B("heading" if x == bold else "text", x) for x in lines),
                B("text", "A small thing comes out of the hedge and obeys one order."), B("text", "At Higher Levels. With a 3rd-level slot or higher, two things come.")]
        (name, data, text), = [(n, d, t) for kind, n, d, t, _ in pack.entities(page) if kind == "spell"]
        assert name == "Ash Step" and data["level"] == 2 and "obeys one order" in text and "two things" in text, bold


def test_the_lookup_sees_a_new_book_that_takes_the_place_of_a_removed_one(tmp_path):
    from pdfrag.app import App
    app = App(tmp_path / "home")
    try:
        store, pack = app.store, packs.load("ttrpg")

        def add(name, ac):
            path = tmp_path / f"{name}.pdf"
            c = canvas.Canvas(str(path), pagesize=letter)
            c.setFont("Helvetica-Bold", 14)
            c.drawString(60, 700, name)
            c.setFont("Helvetica", 10)
            c.drawString(60, 680, f"AC {ac}, HD 3 (13hp), Att 1 x bite (1d6), MV 90', ML 8, AL Chaotic, XP 50")
            c.drawString(60, 640, "It waits by the water and is fond of music.")
            c.save()
            ingest(store, Vectors(), path, pack=pack)
        add("Mire Toad", 13)
        assert pack.look_up(store, "what is the AC of the Mire Toad", None)
        store.drop_doc(1)
        add("Glass Heron", 17)
        assert "17" in pack.look_up(store, "what is the AC of the Glass Heron", None)[0][2]
        assert not pack.look_up(store, "what is the AC of the Mire Toad", None)
    finally:
        app.close()
