from aichiver.extract.primitives.lexical import lexical_tokens


def test_lexical_tokens_emits_thai_icu_words_and_bigrams() -> None:
    tokens = lexical_tokens("ภาษาไทย")
    assert "ภาษา" in tokens
    assert "ไทย" in tokens
    assert "ภา" in tokens
    assert "ทย" in tokens


def test_lexical_tokens_keeps_unknown_ideographs_and_cross_word_bigrams() -> None:
    text = "𠀀𠀁𠀂"
    assert lexical_tokens(text) == ["𠀀", "𠀁", "𠀂", "𠀀𠀁", "𠀁𠀂"]


def test_lexical_tokens_does_not_duplicate_a_two_grapheme_run() -> None:
    assert lexical_tokens("中文") == ["中文"]


def test_lexical_tokens_nfkc_normalizes_compatible_forms() -> None:
    assert lexical_tokens("Ｆｉｅｌｄ") == ["field"]


def test_lexical_tokens_reuses_complete_graphemes_and_keeps_repeated_bigrams() -> None:
    text = "𠀀︀𠀁𠀂 𠀀︀𠀁𠀂"
    assert lexical_tokens(text) == [
        "𠀀︀", "𠀁", "𠀂", "𠀀︀", "𠀁", "𠀂",
        "𠀀︀𠀁", "𠀁𠀂", "𠀀︀𠀁", "𠀁𠀂",
    ]
