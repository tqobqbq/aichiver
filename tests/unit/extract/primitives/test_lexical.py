from __future__ import annotations

from aichiver.extract.primitives.lexical import (
    compact_grapheme_runs,
    grapheme_clusters,
    normalize_text,
    term_match_mode,
    term_occurrence_counts,
    word_phrases,
    word_tokens,
)


def test_uax29_graphemes_keep_combining_and_zwj_sequences_together() -> None:
    assert grapheme_clusters("e\u0301 👩‍🔬") == ("é", " ", "👩‍🔬")
    assert word_tokens("👩‍🔬 science") == ["science"]


def test_word_phrases_require_whitespace_and_word_terms_use_boundaries() -> None:
    assert word_phrases("climate change research") == [
        "climate change",
        "change research",
        "climate change research",
    ]
    assert word_phrases("climate, change") == []
    assert term_occurrence_counts(
        "cart art article climate change climate-change",
        ("art", "climate change"),
    ) == {"art": 1, "climate change": 1}


def test_bulk_term_occurrences_normalize_deduplicate_and_keep_zero_counts() -> None:
    assert term_occurrence_counts(
        "Art, C++ and 中文測試",
        ("ART", "art", "C++", "文測", "missing"),
    ) == {"art": 1, "c++": 1, "文測": 1, "missing": 0}


def test_compact_runs_keep_mixed_no_space_text_but_stop_at_punctuation() -> None:
    assert [run.value for run in compact_grapheme_runs("第2章 foo-bar")] == [
        "第2章",
        "foo",
        "bar",
    ]


def test_mixed_no_space_terms_have_explicit_match_modes() -> None:
    assert term_match_mode("第2章") == "no_space"
    assert term_occurrence_counts("目录 第2章 开始", ("第2章",))["第2章"] == 1
    assert term_match_mode("C++") == "literal"
    assert term_occurrence_counts("C++ and C++", ("C++",))["c++"] == 2


def test_grapheme_layer_covers_no_space_scripts_and_cjk_extension_b() -> None:
    for sample in ("กำลัง", "ກຳລັງ", "កុំភ្លេច", "ကမ္ဘာ", "𠀀𠀁𠀂"):
        clusters = grapheme_clusters(sample)
        assert clusters
        assert "".join(clusters) == normalize_text(sample)
