"""Japanese text -> clickable word tokens with Romaji, reading and dictionary (base) form."""
from __future__ import annotations

import cutlet

_katsu = cutlet.Cutlet()  # Hepburn, particles は->wa, を->o, へ->e
for _k, _v in {"こんにちは": "konnichiwa", "こんばんは": "konbanwa", "今日は": "konnichiwa", "今晩は": "konbanwa", "私": "watashi"}.items():
    _katsu.add_exception(_k, _v)


def _base_form(word) -> str:
    f = word.feature
    base = getattr(f, "orthBase", None) or getattr(f, "lemma", None) or word.surface
    return base.split("-")[0]


def tokenize_line(ja: str) -> list[dict]:
    """Split a line into display words.

    Consecutive morphemes that cutlet writes without a space between them
    (verb + auxiliaries, e.g. 食べ+ちゃっ+た -> "tabechatta") become one word.
    The word's lemma is the base form of its first content morpheme.
    """
    ja = ja.strip()
    if not ja:
        return []
    words = _katsu.tagger(ja)
    rtoks = _katsu.romaji_tokens(words, capitalize=False)
    out: list[dict] = []
    cur: dict | None = None
    for w, rt in zip(words, rtoks):
        is_punct = (w.feature.pos1 or "").startswith(("補助記号", "空白"))
        if cur is None:
            cur = {"surface": "", "reading": "", "romaji": "", "lemma": "", "pos": ""}
        cur["surface"] += w.surface
        cur["reading"] += (w.feature.kana or "") if not is_punct else ""
        r = rt.surface
        if (w.feature.pos2 or "") == "固有名詞":
            r = r[:1].upper() + r[1:]
        cur["romaji"] += r
        if not cur["lemma"] and not is_punct:
            cur["lemma"] = _base_form(w)
            cur["pos"] = w.feature.pos1 or ""
        if rt.space:
            out.append(cur)
            cur = None
    if cur is not None:
        out.append(cur)
    # Merge words that are pure punctuation into the previous word.
    merged: list[dict] = []
    for t in out:
        if not t["lemma"] and merged:
            merged[-1]["surface"] += t["surface"]
            merged[-1]["romaji"] += t["romaji"]
        elif t["lemma"] or t["romaji"].strip():
            merged.append(t)
    return merged


def romaji_line(tokens: list[dict]) -> str:
    return " ".join(t["romaji"] for t in tokens)
