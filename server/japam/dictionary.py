"""Offline JMdict (English) dictionary in SQLite."""
from __future__ import annotations

import gzip
import json
import sqlite3
import xml.etree.ElementTree as ET
from pathlib import Path

from .kana import to_hira

SCHEMA = """
CREATE TABLE entries (id INTEGER PRIMARY KEY, common INTEGER, kanji TEXT, readings TEXT, senses TEXT);
CREATE TABLE terms (term TEXT, entry_id INTEGER);
"""


def build_dictionary(jmdict_gz: Path, db_path: Path) -> None:
    db_path = Path(db_path)
    tmp = db_path.with_suffix(".building")
    tmp.unlink(missing_ok=True)
    con = sqlite3.connect(tmp)
    con.executescript(SCHEMA)
    rows, terms = [], []
    with gzip.open(jmdict_gz, "rb") as f:
        for _, el in ET.iterparse(f, events=("end",)):
            if el.tag != "entry":
                continue
            eid = int(el.findtext("ent_seq"))
            kanji = [k.findtext("keb") for k in el.findall("k_ele")]
            readings = [r.findtext("reb") for r in el.findall("r_ele")]
            common = int(bool(el.findall("k_ele/ke_pri") or el.findall("r_ele/re_pri")))
            senses, last_pos = [], []
            for s in el.findall("sense"):
                pos = [p.text for p in s.findall("pos")] or last_pos
                last_pos = pos
                gl = "; ".join(g.text for g in s.findall("gloss") if g.text)
                if gl:
                    senses.append({"pos": pos, "gloss": gl})
            rows.append((eid, common, json.dumps(kanji, ensure_ascii=False),
                         json.dumps(readings, ensure_ascii=False), json.dumps(senses, ensure_ascii=False)))
            for t in set(kanji) | {to_hira(r) for r in readings}:
                terms.append((t, eid))
            el.clear()
    con.executemany("INSERT INTO entries VALUES (?,?,?,?,?)", rows)
    con.executemany("INSERT INTO terms VALUES (?,?)", terms)
    con.execute("CREATE INDEX terms_term ON terms(term)")
    con.commit()
    con.close()
    tmp.replace(db_path)


class Dictionary:
    def __init__(self, db_path: Path):
        self.con = sqlite3.connect(db_path, check_same_thread=False)

    def _find(self, term: str) -> list[dict]:
        cur = self.con.execute(
            "SELECT e.kanji, e.readings, e.senses FROM terms t JOIN entries e ON e.id = t.entry_id "
            "WHERE t.term IN (?, ?) GROUP BY e.id ORDER BY e.common DESC, e.id LIMIT 5",
            (term, to_hira(term)),
        )
        out = []
        for kanji, readings, senses in cur:
            senses = json.loads(senses)
            out.append({
                "kanji": json.loads(kanji),
                "readings": json.loads(readings),
                "glosses": [s["gloss"] for s in senses],
                "pos": senses[0]["pos"] if senses else [],
            })
        return out

    def lookup(self, word: str, lemma: str | None = None) -> list[dict]:
        """Exact surface form first, then the dictionary (base) form."""
        for term in (word, lemma):
            if term and (res := self._find(term)):
                return res
        return []
