from aichiver.extract.primitives.lexical import lexical_tokens


def test_lexical_tokens_emits_thai_run_and_bigrams() -> None:
    tokens = lexical_tokens("ภาษาไทย")
    assert "ภาษาไทย" in tokens
    assert "ภา" in tokens
    assert "ทย" in tokens


def test_lexical_tokens_emits_cjk_extension_b_run_and_bigrams() -> None:
    text = "𠀀𠀁𠀂"
    assert lexical_tokens(text) == [text, "𠀀𠀁", "𠀁𠀂"]


def test_lexical_tokens_does_not_duplicate_a_two_grapheme_run() -> None:
    assert lexical_tokens("中文") == ["中文"]


def test_lexical_tokens_nfkc_normalizes_compatible_forms() -> None:
    assert lexical_tokens("Ｆｉｅｌｄ") == ["field"]
