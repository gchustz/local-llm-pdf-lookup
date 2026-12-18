"""The core with a small pack for a kind of library that it knows nothing about: plant lists."""
import re

from pdfrag import packs, plain
from pdfrag.ingest import ingest
from pdfrag.store import Store
from test_ingest import Vectors
from test_odd_files import make


class Plants(packs.Pack):
    name, title = "plants", "Plant lists"
    rules = "- Give the height of a plant in centimetres."

    def entities(self, blocks):
        return [("plant", m[1], {"height": int(m[2])}, b.text, list(b.box)) for b in blocks for m in re.finditer(r"(\w+): grows to (\d+) cm", b.text)]

    def queries(self, question):
        return [question.replace("ht", "height")] if "ht" in question.split() else []

    def look_up(self, store, question, docs):
        most = re.search(r"under (\d+) cm", question)
        return [(d, p, t, __import__("json").loads(b)) for d, p, t, b in store.db.execute(
            "SELECT doc, page, text, box FROM entities WHERE kind = 'plant' AND json_extract(data, '$.height') < ? ORDER BY name", (int(most[1]),)) if d in docs] if most else []


def test_a_pack_adds_entities_wordings_and_rules_and_the_generic_one_adds_nothing(tmp_path):
    def draw(c, i):
        c.drawString(72, 700, ["Yarrow: grows to 60 cm in dry ground and flowers from June.", "Mullein: grows to 180 cm in its second year and needs sun."][i])
    f = make(tmp_path / "plants.pdf", draw, pages=2)
    asked = {}

    class Chat:
        ctx, sees = 16384, False
        def stream(self, talk, **_):
            asked["talk"] = talk
            return iter(["Answer: Yarrow [1]."])
    for pack in (Plants(), packs.load("generic")):
        s = Store(tmp_path / f"{pack.name}.db")
        ingest(s, Vectors(), f, pack=pack)
        events = list(plain.answer(s, Vectors(), Chat(), "which plants are under 100 cm, ht please", pack=pack))
        rows = s.db.execute("SELECT page, name, data FROM entities ORDER BY id").fetchall()
        found = next(e["evidence"] for e in events if "evidence" in e)
        if pack.name == "plants":
            assert rows == [(1, "Yarrow", '{"height": 60}'), (2, "Mullein", '{"height": 180}')]
            assert found[0][1].startswith("Yarrow: grows to 60 cm") and "in centimetres" in asked["talk"][0]["content"]
            assert next(e["searches"] for e in events if "searches" in e) == ["which plants are under 100 cm, height please"]
            s.drop_doc(1)
            assert not s.db.execute("SELECT * FROM entities").fetchall()
        else:
            assert rows == [] and "in centimetres" not in asked["talk"][0]["content"]
    assert packs.names()[0] == "generic" and packs.load("no such pack").name == "generic"
