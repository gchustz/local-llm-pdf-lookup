"""One SQLite file per library: documents, pages, passages, vectors and the full-text index."""
import contextlib
import json
import os
import pathlib
import sqlite3
import threading

import numpy as np

DIM = 768
VERSION = 5
SCHEMA = """
PRAGMA journal_mode = WAL;
CREATE TABLE IF NOT EXISTS docs(
  id INTEGER PRIMARY KEY, sha256 TEXT UNIQUE NOT NULL, path TEXT NOT NULL, title TEXT NOT NULL, author TEXT NOT NULL DEFAULT '',
  dated TEXT NOT NULL DEFAULT '', card TEXT NOT NULL DEFAULT '', enriched INTEGER NOT NULL DEFAULT 0, pages INTEGER NOT NULL DEFAULT 0, read INTEGER NOT NULL DEFAULT 1,
  status TEXT NOT NULL, note TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS pages(
  doc INTEGER NOT NULL REFERENCES docs ON DELETE CASCADE, page INTEGER NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('text', 'ocr', 'image-only', 'failed')),
  text TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', width REAL NOT NULL DEFAULT 0, height REAL NOT NULL DEFAULT 0,
  score REAL NOT NULL DEFAULT 1, close INTEGER NOT NULL DEFAULT 0,  -- close: a vision model should read this scan again
  PRIMARY KEY(doc, page));
CREATE TABLE IF NOT EXISTS passages(
  id INTEGER PRIMARY KEY, doc INTEGER NOT NULL REFERENCES docs ON DELETE CASCADE, page INTEGER NOT NULL,
  kind TEXT NOT NULL CHECK(kind IN ('text', 'table', 'figure', 'picture', 'card')),
  section TEXT NOT NULL, text TEXT NOT NULL, box TEXT NOT NULL, vec BLOB);
CREATE INDEX IF NOT EXISTS passages_doc ON passages(doc, page);
CREATE TABLE IF NOT EXISTS lines(  -- of scans only: where each line stands, [[x0, y0, x1, y1, text], ...]
  doc INTEGER NOT NULL REFERENCES docs ON DELETE CASCADE, page INTEGER NOT NULL, runs TEXT NOT NULL, PRIMARY KEY(doc, page));
CREATE TABLE IF NOT EXISTS work(  -- what the closer reading of a document has finished, until all of it is done
  doc INTEGER NOT NULL REFERENCES docs ON DELETE CASCADE, what TEXT NOT NULL, item TEXT NOT NULL, text TEXT NOT NULL DEFAULT '', PRIMARY KEY(doc, what, item));
CREATE TABLE IF NOT EXISTS entities(  -- what the domain pack found; empty without one
  id INTEGER PRIMARY KEY, doc INTEGER NOT NULL REFERENCES docs ON DELETE CASCADE, page INTEGER NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL,
  data TEXT NOT NULL, text TEXT NOT NULL, box TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS entities_kind ON entities(kind, name);
CREATE INDEX IF NOT EXISTS entities_doc ON entities(doc, page);
CREATE TABLE IF NOT EXISTS removals(one INTEGER PRIMARY KEY CHECK(one = 1), n INTEGER NOT NULL);
INSERT OR IGNORE INTO removals VALUES (1, 0);
CREATE TRIGGER IF NOT EXISTS passage_gone AFTER DELETE ON passages BEGIN UPDATE removals SET n = n + 1; END;
CREATE TABLE IF NOT EXISTS settings(name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, changed REAL NOT NULL, removed INTEGER NOT NULL DEFAULT 0);  -- for the watched folders
CREATE TABLE IF NOT EXISTS queue(path TEXT PRIMARY KEY, unread INTEGER NOT NULL DEFAULT 0);  -- files that wait to be indexed, kept for the next start
CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5(text, content='', contentless_delete=1, tokenize="unicode61 remove_diacritics 2");
CREATE VIRTUAL TABLE IF NOT EXISTS grams USING fts5(text, content='', contentless_delete=1, tokenize='trigram');
"""


_CONNS = threading.Lock()


class Store:
    def __init__(self, path):
        pathlib.Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path, self._local, self._lock, self._turn, self._matrix = str(path), threading.local(), threading.Lock(), threading.RLock(), None
        found = self.db.execute("PRAGMA user_version").fetchone()[0]
        if found not in (0, VERSION):
            raise RuntimeError(f"this library was made by another version (layout {found}, this program needs {VERSION})")
        self.db.executescript(SCHEMA)
        self.db.execute(f"PRAGMA user_version = {VERSION}")

    @property
    def db(self):
        """This thread's own connection."""
        if not hasattr(self._local, "db"):
            if getattr(self, "closed", False):
                raise sqlite3.ProgrammingError("the library was closed")
            self._local.db = sqlite3.connect(self.path, timeout=30, check_same_thread=False)  # only this thread uses it; close() may end it from another
            self._local.db.execute("PRAGMA foreign_keys = ON")
            self._local.db.execute("PRAGMA synchronous = NORMAL")
            with _CONNS:  # not self._lock: matrix() holds that while it opens a connection. Connections of threads that ended are closed here.
                self._all = [(t, c) for t, c in getattr(self, "_all", []) if t.is_alive() or c.close()] + [(threading.current_thread(), self._local.db)]
        return self._local.db

    def close(self):
        """End every thread's connection, so that the files can be moved or deleted (Windows keeps open files)."""
        self.closed = True
        with _CONNS:
            for _, db in getattr(self, "_all", []):
                with contextlib.suppress(sqlite3.Error):
                    db.close()
            self._all = []

    @contextlib.contextmanager
    def writing(self):
        """One change to the library, whole or not at all. Writers take turns here: SQLite lets them all try again and again, and one may never get its turn."""
        with self._turn, self.db as db:
            yield db

    def add_doc(self, sha, path, title, **info):
        """Start a document; returns its id, or None if the same bytes are already indexed."""
        row = self.db.execute("SELECT id, status, path FROM docs WHERE sha256 = ?", (sha,)).fetchone()
        if row and row[1] == "done":
            if row[2] != str(path) and not os.path.exists(row[2]):  # the file was moved
                with self.writing():
                    self.db.execute("UPDATE docs SET path = ? WHERE id = ?", (str(path), row[0]))
            return None
        if row:
            self.drop_doc(row[0])
        with self.writing():
            return self.db.execute("INSERT INTO docs(sha256, path, title, author, dated, status) VALUES (?, ?, ?, ?, ?, 'working')",
                                   (sha, str(path), title, info.get("author", ""), info.get("dated", ""))).lastrowid

    def locked(self):
        row = self.db.execute("SELECT value FROM settings WHERE name = 'locked'").fetchone()
        return set(json.loads(row[0])) if row else set()

    def mark_locked(self, sha, on=True):
        kept = self.locked() - {sha} | ({sha} if on else set())
        with self.writing():
            self.db.execute("INSERT INTO settings VALUES ('locked', ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value", (json.dumps(sorted(kept)),))

    def replace_older(self, doc):
        """The file at this path has changed: drop its earlier version, and keep the read mark."""
        for old, read, sha in self.db.execute("SELECT id, read, sha256 FROM docs WHERE path = (SELECT path FROM docs WHERE id = ?) AND id != ?", (doc, doc)).fetchall():
            with self.writing():
                self.db.execute("UPDATE docs SET read = ? WHERE id = ?", (read, doc))
            self.drop_doc(old)
            if sha in self.locked():
                self.mark_locked(sha, False)

    def drop_doc(self, doc):
        with self.writing():
            for table in ("words", "grams"):
                self.db.execute(f"DELETE FROM {table} WHERE rowid IN (SELECT id FROM passages WHERE doc = ?)", (doc,))
            self.db.execute("DELETE FROM docs WHERE id = ?", (doc,))

    def removals(self):
        return self.db.execute("SELECT n FROM removals").fetchone()[0]

    def settle_words(self):
        with self.writing():
            gone = self.removals()
            row = self.db.execute("SELECT value FROM settings WHERE name = 'words_settled'").fetchone()
            if gone == int(row[0] if row else 0):
                return False
            for table in ("words", "grams"):
                self.db.execute(f"INSERT INTO {table}({table}) VALUES ('delete-all')")
                self.db.execute(f"INSERT INTO {table}(rowid, text) SELECT id, section || char(10) || text FROM passages WHERE text != '' ORDER BY id")
            self.db.execute("INSERT INTO settings VALUES ('words_settled', ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value", (str(gone),))
        return True

    def set_title(self, doc, title):
        with self.writing():
            self.db.execute("UPDATE docs SET title = ? WHERE id = ?", (title, doc))

    def add_page(self, doc, page, status, text, note="", size=(0, 0), score=1.0, close=False):
        with self.writing():
            self.db.execute("INSERT INTO pages VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (doc, page, status, text, note, *size, score, int(close)))

    def add_lines(self, doc, page, runs):
        with self.writing():
            rows = [
                [
                    *(round(v, 1) for v in r[0]),
                    r[1],
                    *([0 if r[2] else 3] if len(r) > 2 and isinstance(r[2], bool) else ([int(r[2])] if len(r) > 2 else [])),
                ]
                for r in runs
            ]
            self.db.execute("INSERT OR REPLACE INTO lines VALUES (?, ?, ?)", (doc, page, json.dumps(rows, ensure_ascii=False)))

    def add_passages(self, doc, items):
        """items: (page, kind, section, text, box, unit vector or None)."""
        with self.writing():
            for page, kind, section, text, box, vec in items:
                blob = None if vec is None else np.round(np.asarray(vec) * 127).astype(np.int8).tobytes()
                pid = self.db.execute("INSERT INTO passages(doc, page, kind, section, text, box, vec) VALUES (?, ?, ?, ?, ?, ?, ?)",
                                      (doc, page, kind, section, text, json.dumps(box), blob)).lastrowid
                if text:
                    body = f"{section}\n{text}"
                    self.db.execute("INSERT INTO words(rowid, text) VALUES (?, ?)", (pid, body))
                    self.db.execute("INSERT INTO grams(rowid, text) VALUES (?, ?)", (pid, body))

    def replace_passage(self, doc, page, kind, section, text, box, vec):
        """Add a passage in place of the one with the same kind, page and box."""
        with self.writing():
            for (pid,) in self.db.execute("SELECT id FROM passages WHERE doc = ? AND page = ? AND kind = ? AND box = ?",
                                          (doc, page, kind, json.dumps(box))).fetchall():
                for table in ("words", "grams"):
                    self.db.execute(f"DELETE FROM {table} WHERE rowid = ?", (pid,))
                self.db.execute("DELETE FROM passages WHERE id = ?", (pid,))
        self.add_passages(doc, [(page, kind, section, text, box, vec)])

    def replace_page(self, doc, page, text, note, items):
        """New text for a page, and new text and table passages; its pictures stay."""
        with self.writing():
            old = [i for (i,) in self.db.execute("SELECT id FROM passages WHERE doc = ? AND page = ? AND kind IN ('text', 'table')", (doc, page))]
            for table, key in (("words", "rowid"), ("grams", "rowid"), ("passages", "id")):
                self.db.executemany(f"DELETE FROM {table} WHERE {key} = ?", [(i,) for i in old])
            self.db.execute("UPDATE pages SET text = ?, note = ?, status = 'ocr', close = 0 WHERE doc = ? AND page = ?", (text, note, doc, page))
        self.add_passages(doc, items)

    def set_entities(self, doc, page, items):
        """items: (kind, name, {field: value}, text, box), in place of what was there for this page."""
        with self.writing():
            self.db.execute("DELETE FROM entities WHERE doc = ? AND page = ?", (doc, page))
            self.db.executemany("INSERT INTO entities(doc, page, kind, name, data, text, box) VALUES (?, ?, ?, ?, ?, ?, ?)",
                                [(doc, page, kind, name, json.dumps(data, ensure_ascii=False), text, json.dumps(box)) for kind, name, data, text, box in items])

    def finish(self, doc, what, item, text=""):
        with self.writing():
            self.db.execute("INSERT OR REPLACE INTO work VALUES (?, ?, ?, ?)", (doc, what, str(item), text))

    def finished(self, doc, what):
        """{item: text}"""
        return dict(self.db.execute("SELECT item, text FROM work WHERE doc = ? AND what = ?", (doc, what)))

    def finish_doc(self, doc, pages, status="done", note=""):
        with self.writing():
            self.db.execute("UPDATE docs SET pages = ?, status = ?, note = ? WHERE id = ?", (pages, status, note, doc))
        if status == "done":
            self.replace_older(doc)

    def matrix(self):
        """(passage ids, their documents, is it a picture, vectors) of the whole library. An exact scan is fast enough for a few hundred books.

        New passages are added to the end, so a growing library doesn't have to be loaded again for every page."""
        with self._lock:
            gone, last = self.db.execute("SELECT (SELECT n FROM removals), (SELECT max(id) FROM passages)").fetchone()
            m = self._matrix
            if m is None or m["gone"] != gone:
                m = self._matrix = {"gone": gone, "last": 0, "n": 0, "ids": np.zeros(0, np.int64), "doc": np.zeros(0, np.int32), "pic": np.zeros(0, bool),
                                    "vecs": np.zeros((0, DIM), np.float32)}
            if (last or 0) > m["last"]:
                rows = self.db.execute("SELECT id, kind = 'picture', vec, doc FROM passages WHERE id > ? AND id <= ? AND vec IS NOT NULL ORDER BY id",
                                       (m["last"], last)).fetchall()
                n, new = m["n"], m["n"] + len(rows)
                if new > len(m["ids"]):  # grow by half, so that adding pages one by one stays cheap
                    room = max(new, len(m["ids"]) * 3 // 2)
                    for key, old in (("ids", m["ids"]), ("doc", m["doc"]), ("pic", m["pic"]), ("vecs", m["vecs"])):
                        m[key] = np.zeros((room, *old.shape[1:]), old.dtype)
                        m[key][:n] = old[:n]
                if rows:
                    m["ids"][n:new] = [r[0] for r in rows]
                    m["doc"][n:new] = [r[3] for r in rows]
                    m["pic"][n:new] = [r[1] for r in rows]
                    m["vecs"][n:new] = np.frombuffer(b"".join(r[2] for r in rows), np.int8).reshape(-1, DIM).astype(np.float32) / 127
                m["n"], m["last"] = new, last
            n = m["n"]
            return m["ids"][:n], m["doc"][:n], m["pic"][:n], m["vecs"][:n]
