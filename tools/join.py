"""Puts finished libraries into one, with their vectors, cards and picture descriptions, so that nothing has to be read again.

  python tools/join.py NEW.db CORPUS DOMAIN=DATABASE ...     (the PDFs are expected in CORPUS/DOMAIN)"""
import json
import pathlib
import sys

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from pdfrag.store import Store  # noqa: E402


def join(store, corpus, domain, path):
    db = Store(path).db
    for i, sha, old, title, author, dated, card, pages in db.execute("SELECT id, sha256, path, title, author, dated, card, pages FROM docs WHERE status = 'done'").fetchall():
        doc = store.add_doc(sha, pathlib.Path(corpus) / domain / old.replace("\\", "/").rsplit("/", 1)[-1], title, author=author)
        if doc is None:  # joined before
            continue
        with store.db as new:
            new.execute("UPDATE docs SET dated = ?, card = ?, enriched = 1 WHERE id = ?", (dated, card, doc))
            for table, columns in (("pages", "page, status, text, note, width, height, score, close"), ("lines", "page, runs")):
                rows = db.execute(f"SELECT {columns} FROM {table} WHERE doc = ?", (i,)).fetchall()
                new.executemany(f"INSERT INTO {table}(doc, {columns}) VALUES ({doc}, {', '.join('?' * len(columns.split(',')))})", rows)
        store.add_passages(doc, [(page, kind, section, text, json.loads(box), None if vec is None else np.frombuffer(vec, np.int8).astype(np.float32) / 127)
                                 for page, kind, section, text, box, vec in db.execute("SELECT page, kind, section, text, box, vec FROM passages WHERE doc = ? ORDER BY id", (i,))])
        store.finish_doc(doc, pages, "done", "")


if __name__ == "__main__":
    new = Store(sys.argv[1])
    for item in sys.argv[3:]:
        join(new, sys.argv[2], *item.split("="))
    print(*(f"{n} {what}" for what in ("docs", "pages", "passages") for n in new.db.execute(f"SELECT count(*) FROM {what}").fetchone()))
