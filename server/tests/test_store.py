import gzip

import pytest

from japam.dictionary import Dictionary, build_dictionary
from japam.favorites import Favorites

JMDICT = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE JMdict [
<!ELEMENT JMdict (entry*)>
<!ENTITY v1 "Ichidan verb">
<!ENTITY n "noun (common) (futsuumeishi)">
]>
<JMdict>
<entry><ent_seq>1</ent_seq>
 <k_ele><keb>食べる</keb><ke_pri>ichi1</ke_pri></k_ele>
 <r_ele><reb>たべる</reb></r_ele>
 <sense><pos>&v1;</pos><gloss>to eat</gloss></sense>
 <sense><gloss>to live on</gloss></sense>
</entry>
<entry><ent_seq>2</ent_seq>
 <r_ele><reb>ほんと</reb></r_ele>
 <sense><pos>&n;</pos><gloss>truth</gloss><gloss>reality</gloss></sense>
</entry>
</JMdict>
"""


@pytest.fixture
def dic(tmp_path):
    gz = tmp_path / "jm.gz"
    with gzip.open(gz, "wt", encoding="utf-8") as f:
        f.write(JMDICT)
    db = tmp_path / "d.sqlite"
    build_dictionary(gz, db)
    return Dictionary(db)


def test_lookup_by_kanji(dic):
    r = dic.lookup("食べる")
    assert r[0]["kanji"] == ["食べる"]
    assert r[0]["readings"] == ["たべる"]
    assert r[0]["glosses"] == ["to eat", "to live on"]
    assert r[0]["pos"] == ["Ichidan verb"]


def test_lookup_by_kana(dic):
    assert dic.lookup("ほんと")[0]["glosses"] == ["truth; reality"]


def test_conjugated_falls_back_to_lemma(dic):
    assert dic.lookup("食べちゃった", lemma="食べる")[0]["kanji"] == ["食べる"]


def test_katakana_reading_matches_hiragana_entry(dic):
    assert dic.lookup("ホント")[0]["readings"] == ["ほんと"]


def test_unknown_word_returns_empty(dic):
    assert dic.lookup("ぬぬぬぬ", lemma="ぬぬぬぬ") == []


@pytest.fixture
def fav(tmp_path):
    return Favorites(tmp_path / "f.sqlite")


WORD = {"word": "食べちゃった", "lemma": "食べる", "reading": "タベチャッタ", "romaji": "tabechatta",
        "meanings": "to eat; to live on", "sentence": "全部食べちゃった", "sentence_romaji": "zenbu tabechatta"}


def test_add_and_search_every_field(fav):
    i = fav.add(WORD)
    for q in ["食べ", "tabe", "TABE", "eat", "たべ", "タベ"]:
        assert [r["id"] for r in fav.search(q)] == [i], q
    assert fav.search("") [0]["romaji"] == "tabechatta"
    assert fav.search("sushi") == []


def test_duplicate_add_returns_same_id(fav):
    assert fav.add(WORD) == fav.add(dict(WORD))
    assert len(fav.search("")) == 1


def test_delete(fav):
    i = fav.add(WORD)
    fav.delete(i)
    assert fav.search("") == []


def test_favorites_migration_keeps_newest_first(tmp_path):
    import sqlite3
    db = tmp_path / "old.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE favorites (id INTEGER PRIMARY KEY, word TEXT, lemma TEXT, reading TEXT, romaji TEXT,"
                " meanings TEXT, sentence TEXT, sentence_romaji TEXT, created_at TEXT, UNIQUE(word, lemma))")
    con.executemany("INSERT INTO favorites (word, lemma) VALUES (?, ?)", [("a", "a"), ("b", "b")])
    con.commit(); con.close()
    fav = Favorites(db)
    assert [f["word"] for f in fav.search()] == ["b", "a"]
    fav.add({"word": "c", "lemma": "c"})
    assert [f["word"] for f in fav.search()] == ["c", "b", "a"]


def test_delete_model_follows_hf_links(tmp_path, monkeypatch):
    from japam import storage
    hub = tmp_path / "hub"
    shared = hub / "blobs" / "28"
    shared.mkdir(parents=True)
    weights = shared / "abc"; weights.write_bytes(b"x" * 1000)
    common = shared / "cfg"; common.write_bytes(b"c" * 10)
    def repo(name, links):
        d = hub / f"models--{name}"
        (d / "snapshots" / "r").mkdir(parents=True)
        for ln, target in links.items():
            (d / "snapshots" / "r" / ln).symlink_to(target)
        return d
    a = repo("A--a", {"model.bin": weights, "config.json": common})
    repo("B--b", {"config.json": common})
    monkeypatch.setattr(storage, "model_path", lambda eid: a)
    monkeypatch.setitem(__import__("japam.asr", fromlist=["ENGINES"]).ENGINES, "fake", {"repo": "A/a", "label": "A"})
    assert storage._size(a) == 1010
    assert storage.delete_model("fake") == 1000
    assert not a.exists() and not weights.exists() and common.exists()  # shared blob kept


def test_old_compound_lemmas_fixed_once(tmp_path):
    import sqlite3
    from japam.favorites import Favorites
    db = tmp_path / "f.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE favorites (id INTEGER PRIMARY KEY, word TEXT, lemma TEXT, reading TEXT, romaji TEXT,"
                " meanings TEXT, sentence TEXT, sentence_romaji TEXT, created_at TEXT, UNIQUE(word, lemma))")
    con.execute("INSERT INTO favorites (word, lemma) VALUES ('新時代', '新'), ('食べた', '食べる')")
    con.commit(); con.close()
    f = Favorites(db)
    assert {r["word"]: r["lemma"] for r in f.search()} == {"新時代": "新時代", "食べた": "食べる"}
    assert f.has("新時代", "新時代") and not f.has("新", "新")
