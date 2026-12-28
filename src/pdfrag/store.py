"""One SQLite file per library: documents, pages, passages, vectors and the full-text index."""
import contextlib
import hashlib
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
CREATE TABLE IF NOT EXISTS sums(path TEXT PRIMARY KEY, size INTEGER NOT NULL, changed INTEGER NOT NULL, sha256 TEXT NOT NULL);
CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5(text, content='', contentless_delete=1, tokenize="unicode61 remove_diacritics 2");
CREATE VIRTUAL TABLE IF NOT EXISTS grams USING fts5(text, content='', contentless_delete=1, tokenize='trigram');
"""


_CONNS = threading.Lock()
AGAIN = " again"


def pdfs(folder):
    return sorted(str(f) for f in pathlib.Path(folder).rglob("*") if f.suffix.lower() == ".pdf" and f.is_file() and not f.name.startswith("._"))


def about(path):
    """What tells one state of a file from another without reading it: its size and date."""
    s = os.stat(path)
    return s.st_size, s.st_mtime_ns


class Store:
    def __init__(self, path):
        pathlib.Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path, self._local, self._lock, self._turn, self._matrix = str(path), threading.local(), threading.Lock(), threading.RLock(), None
        self._summing, self._became = threading.Lock(), {}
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

    def unchanged(self, events):
        """What a generator yields when all that it reads is the library of its beginning. Nothing may be written meanwhile in this thread."""
        db = self.db
        db.execute("BEGIN")
        try:
            db.execute("SELECT 1 FROM docs LIMIT 1").fetchone()
            yield from events
        finally:
            with contextlib.suppress(sqlite3.ProgrammingError):
                db.rollback()

    def add_doc(self, sha, path, title, again=True, **info):
        """Start a document; returns its id, or None if the same bytes are already indexed. A document that the user wants read
        again stays until the new reading beside it is done; again=False: the file can't be read now, so there is none."""
        row = self.db.execute("SELECT id, status, path FROM docs WHERE sha256 = ?", (sha,)).fetchone()
        for (i,) in self.db.execute("SELECT id FROM docs WHERE path = ? AND status != 'done' AND sha256 != ?", (str(path), sha)).fetchall():
            self.drop_doc(i)
        again = bool(again and row and row[1] == "done" and row[2] == str(path) and str(path) in self.again())
        if row and row[1] == "done" and not again:
            if row[2] != str(path) and not self.holds(row[2], sha):
                with self.writing():
                    self.db.execute("UPDATE docs SET path = ? WHERE id = ?", (str(path), row[0]))
            self._give_way(str(path), row[0])
            return None
        if row and not again:
            self.drop_doc(row[0])
        with self.writing() as db:
            return db.execute("INSERT INTO docs(id, sha256, path, title, author, dated, read, status) VALUES (?, ?, ?, ?, ?, ?, ?, 'working')",
                              (self._number(db), sha + AGAIN * again, str(path), title, info.get("author", ""), info.get("dated", ""), self._used(db, str(path)))).lastrowid

    def _used(self, db, path):
        """Whether a document may be used in answers while it is being read: not one that was left out, nor a new reading beside the earlier one."""
        return int(not db.execute("SELECT EXISTS(SELECT 1 FROM queue WHERE path = :path AND unread = 1) OR EXISTS(SELECT 1 FROM docs WHERE path = :path AND status = 'done')", {"path": path}).fetchone()[0])

    def again(self):
        """{path: title} of the documents that wait to be read again."""
        row = self.db.execute("SELECT value FROM settings WHERE name = 'again'").fetchone()
        return json.loads(row[0]) if row else {}

    def _number(self, db):
        """A number that no document has had: SQLite gives a freed highest one out again, and answers, addresses and marks in the window still mean the old document."""
        last = db.execute("SELECT max(ifnull((SELECT CAST(value AS INTEGER) FROM settings WHERE name = 'last doc'), 0), ifnull((SELECT max(id) FROM docs), 0))").fetchone()[0]
        db.execute("INSERT INTO settings VALUES ('last doc', ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value", (str(last + 1),))
        return last + 1

    def now(self, doc):
        """The number that this document has now: a window that has not heard of the end of a refresh still says the earlier one."""
        while doc in self._became:
            doc = self._became[doc]
        return doc

    def add_unread(self, path, why):
        """A file that could never be opened gets a row that says so, unless it has one."""
        with self.writing() as db:
            if not db.execute("UPDATE docs SET note = ? WHERE sha256 = ?", (why, f"unread {path}")).rowcount and not db.execute("SELECT 1 FROM docs WHERE path = ?", (str(path),)).fetchone():
                db.execute("INSERT INTO docs(id, sha256, path, title, status, note) VALUES (?, ?, ?, ?, 'failed', ?)", (self._number(db), f"unread {path}", str(path), pathlib.Path(path).stem, why))

    def locked(self):
        row = self.db.execute("SELECT value FROM settings WHERE name = 'locked'").fetchone()
        return set(json.loads(row[0])) if row else set()

    def mark_locked(self, sha, on=True):
        kept = self.locked() - {sha} | ({sha} if on else set())
        with self.writing():
            self.db.execute("INSERT INTO settings VALUES ('locked', ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value", (json.dumps(sorted(kept)),))

    def sum_of(self, path, afresh=False):
        """The checksum of the file at this path. The file is read for it only when its size or date is another than the last time. afresh: in any case."""
        def noted():
            row = None if afresh else self.db.execute("SELECT size, changed, sha256 FROM sums WHERE path = ?", (str(path),)).fetchone()
            return row and row[:2] == about(path) and row[2]
        if known := noted():
            return known
        with self._summing:
            if known := noted():
                return known
            now = about(path)
            with open(path, "rb") as f:
                sha = hashlib.file_digest(f, "sha256").hexdigest()
            if about(path) == now and not self.db.in_transaction:
                with self.writing() as db:
                    db.execute("INSERT OR REPLACE INTO sums VALUES (?, ?, ?, ?)", (str(path), *now, sha))
            return sha

    def holds(self, path, sha):
        """Whether the file at this path has these bytes."""
        try:
            return self.sum_of(path) == sha.removesuffix(AGAIN)
        except OSError:
            return False

    def replaced(self, path, sha):
        """Whether another file stands at this path now."""
        return os.path.exists(path) and not self.holds(path, sha)

    def _loose(self):
        """The files that belong to no document: first those that the library knows of, then the new ones in the watched folders."""
        yield from [p for (p,) in self.db.execute("SELECT path FROM (SELECT path FROM files WHERE removed = 0 UNION SELECT path FROM queue) WHERE path NOT IN (SELECT path FROM docs) ORDER BY path")]
        known = {p for (p,) in self.db.execute("SELECT path FROM files UNION SELECT path FROM queue UNION SELECT path FROM docs")}
        row = self.db.execute("SELECT value FROM settings WHERE name = 'folders'").fetchone()
        for folder in json.loads(row[0]) if row else []:
            yield from [f for f in pdfs(folder) if f not in known] if os.path.isdir(folder) else []

    def _give_way(self, path, doc):
        """This document stands for the file at this path now. An earlier one goes, unless another file of the library still has its content:
        an old edition that was renamed, also one that still waits its turn or that nobody has seen yet in a watched folder, or a copy beside the file
        that was edited."""
        for old, sha in self.db.execute("SELECT id, sha256 FROM docs WHERE path = ? AND id != ?", (path, doc)).fetchall():
            if copy := next((p for p in self._loose() if self.holds(p, sha)), None):
                with self.writing():
                    self.db.execute("UPDATE docs SET path = ? WHERE id = ?", (copy, old))
                    self._became.pop(old, None)
                continue
            self.drop_doc(old)
            if sha in self.locked():
                self.mark_locked(sha, False)

    def drop_doc(self, doc):
        with self.writing() as db:
            self._drop(db, doc)

    def _drop(self, db, doc):
        for table in ("words", "grams"):
            db.execute(f"DELETE FROM {table} WHERE rowid IN (SELECT id FROM passages WHERE doc = ?)", (doc,))
        db.execute("DELETE FROM docs WHERE id = ?", (doc,))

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

    def finish_doc(self, doc, pages, status="done", note="", check=lambda: None):
        """An earlier version of the file hands on its read mark and gives way. check: fails when the document isn't wanted any more; nothing can be removed
        between that and the end."""
        path, sha = self.db.execute("SELECT path, sha256 FROM docs WHERE id = ?", (doc,)).fetchone()
        with self._turn:
            with self.writing() as db:
                check()
                earlier = [i for (i,) in db.execute("SELECT id FROM docs WHERE path = ? AND id != ? AND status = 'done'", (path, doc))] if status == "done" else []
                if status == "done":
                    db.execute("UPDATE docs SET read = ifnull((SELECT read FROM docs WHERE path = ? AND id != ? AND status = 'done'), read) WHERE id = ?", (path, doc, doc))
                    if sha.endswith(AGAIN):
                        for (old,) in db.execute("SELECT id FROM docs WHERE sha256 = ?", (sha.removesuffix(AGAIN),)).fetchall():
                            self._drop(db, old)
                        db.execute("UPDATE docs SET sha256 = ? WHERE id = ?", (sha.removesuffix(AGAIN), doc))
                db.execute("UPDATE docs SET pages = ?, status = ?, note = ? WHERE id = ?", (pages, status, note, doc))
            self._became.update(dict.fromkeys(earlier, doc))
        if status == "done":
            self._give_way(path, doc)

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
