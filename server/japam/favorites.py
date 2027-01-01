"""Saved favourite words, persisted in SQLite."""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

from .kana import to_hira, to_kata

FIELDS = ("word", "lemma", "reading", "romaji", "meanings", "sentence", "sentence_romaji")


class Favorites:
    def __init__(self, db_path: Path):
        self.lock = threading.Lock()
        self.con = sqlite3.connect(db_path, check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.con.execute(
            "CREATE TABLE IF NOT EXISTS favorites (id INTEGER PRIMARY KEY, word TEXT, lemma TEXT, reading TEXT,"
            " romaji TEXT, meanings TEXT, sentence TEXT, sentence_romaji TEXT,"
            " created_at TEXT DEFAULT (datetime('now','localtime')), UNIQUE(word, lemma))"
        )
        cols = {r["name"] for r in self.con.execute("PRAGMA table_info(favorites)")}
        if "pos" not in cols:  # manual order (drag & drop); older databases: newest first, as before
            self.con.execute("ALTER TABLE favorites ADD COLUMN pos REAL")
            self.con.execute("UPDATE favorites SET pos = -id")
        if self.con.execute("PRAGMA user_version").fetchone()[0] < 1:
            self._fix_compound_lemmas()
            self.con.execute("PRAGMA user_version = 1")
        self.con.commit()

    def _fix_compound_lemmas(self) -> None:
        # Older versions stored only the first piece of a compound as its dictionary form (新時代 -> 新),
        # which made different words look the same. Recompute it from the saved word.
        try:
            from .text import tokenize_line
        except Exception:
            return
        for r in self.con.execute("SELECT id, word, lemma FROM favorites").fetchall():
            toks = tokenize_line(r["word"] or "")
            if len(toks) == 1 and toks[0]["lemma"] and toks[0]["lemma"] != r["lemma"]:
                try:
                    self.con.execute("UPDATE favorites SET lemma=? WHERE id=?", (toks[0]["lemma"], r["id"]))
                except sqlite3.IntegrityError:
                    pass  # an identical row already exists: leave it

    # Same word = same dictionary form (食べた and 食べる are one favourite), or the same text if there is none.
    _KEY = "COALESCE(NULLIF(lemma, ''), word)"

    def _find(self, word: str, lemma: str):
        return self.con.execute(f"SELECT id FROM favorites WHERE {self._KEY} = ?", (lemma or word,)).fetchone()

    def has(self, word: str, lemma: str = "") -> bool:
        with self.lock:
            return self._find(word, lemma) is not None

    def add(self, item: dict) -> int:
        vals = [str(item.get(f) or "") for f in FIELDS]
        with self.lock:
            row = self._find(vals[0], vals[1])
            if row:
                return row["id"]
            top = self.con.execute("SELECT MIN(pos) FROM favorites").fetchone()[0]
            cur = self.con.execute(
                f"INSERT INTO favorites ({','.join(FIELDS)}, pos) VALUES ({','.join('?' * len(FIELDS))}, ?)",
                [*vals, (top if top is not None else 0) - 1])  # new words go on top
            self.con.commit()
            return cur.lastrowid

    def search(self, q: str = "") -> list[dict]:
        q = q.strip()
        hay = "lower(word||' '||lemma||' '||reading||' '||romaji||' '||meanings)"
        with self.lock:
            if not q:
                rows = self.con.execute("SELECT * FROM favorites ORDER BY pos, id DESC").fetchall()
            else:
                variants = {q.lower(), to_hira(q), to_kata(q)}
                where = " OR ".join(f"{hay} LIKE ?" for _ in variants)
                rows = self.con.execute(f"SELECT * FROM favorites WHERE {where} ORDER BY pos, id DESC",
                                        [f"%{v}%" for v in variants]).fetchall()
        return [dict(r) for r in rows]

    def delete(self, fav_id: int) -> None:
        self.delete_many([fav_id])

    def delete_many(self, ids: list[int]) -> int:
        ids = [int(i) for i in ids]
        with self.lock:
            n = self.con.executemany("DELETE FROM favorites WHERE id=?", [(i,) for i in ids]).rowcount
            self.con.commit()
        return n

    def reorder(self, ids: list[int]) -> None:
        """Put these ids in this order (the full list as shown, top first)."""
        with self.lock:
            self.con.executemany("UPDATE favorites SET pos=? WHERE id=?", [(i, int(f)) for i, f in enumerate(ids)])
            self.con.commit()
