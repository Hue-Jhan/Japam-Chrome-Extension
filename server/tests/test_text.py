from japam.text import romaji_line, tokenize_line


def test_conjugated_verb_grouped_with_base_form():
    toks = tokenize_line("食べちゃった")
    assert len(toks) == 1
    assert toks[0]["romaji"] == "tabechatta"
    assert toks[0]["lemma"] == "食べる"
    assert toks[0]["surface"] == "食べちゃった"


def test_particle_wa_and_spacing():
    toks = tokenize_line("私は学生です")
    assert romaji_line(toks).startswith("watashi wa")


def test_greeting():
    assert romaji_line(tokenize_line("こんにちは")).lower() == "konnichiwa"


def test_punctuation_not_clickable_word():
    toks = tokenize_line("東京、ほんとに！")
    assert all(t["romaji"].strip() for t in toks)
    assert toks[0]["lemma"] == "東京"


def test_empty():
    assert tokenize_line("") == []
