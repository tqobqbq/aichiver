from __future__ import annotations

import pytest

from aichiver.extract.primitives.lexical import (
    TermSpan,
    grapheme_clusters,
    lexical_words,
    normalize_text,
    term_match_mode,
    term_occurrence_counts,
    term_occurrence_spans,
    word_phrases,
    word_tokens,
)


def test_uax29_graphemes_keep_combining_and_zwj_sequences_together() -> None:
    assert grapheme_clusters("e\u0301 👩‍🔬") == ("é", " ", "👩‍🔬")
    assert word_tokens("👩‍🔬 science") == ["science"]


def test_script_switches_preserve_combining_graphemes_and_skip_empty_runs() -> None:
    assert [
        (word.value, word.start, word.end, word.no_space)
        for word in lexical_words("\u0301 \u200d e\u0301甲\ufe00q\u0301")
    ] == [
        ("é", 4, 5, False),
        ("甲\ufe00", 5, 7, True),
        ("q\u0301", 7, 9, False),
    ]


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


@pytest.mark.parametrize(
    ("text", "term", "default_spans", "overlap_spans"),
    [
        (
            "a a a a a a",
            "a a",
            ((0, 3), (4, 7), (8, 11)),
            ((0, 3), (2, 5), (4, 7), (6, 9), (8, 11)),
        ),
        ("甲甲甲", "甲甲", ((0, 2),), ((0, 2), (1, 3))),
        ("a-a-a", "a-a", ((0, 3),), ((0, 3), (2, 5))),
    ],
)
def test_term_spans_only_overlap_when_requested_and_counts_stay_nonoverlapping(
    text: str,
    term: str,
    default_spans: tuple[tuple[int, int], ...],
    overlap_spans: tuple[tuple[int, int], ...],
) -> None:
    assert list(term_occurrence_spans(text, (term,))) == [
        TermSpan(term, start, end) for start, end in default_spans
    ]
    assert list(term_occurrence_spans(text, (term,), overlapping=True)) == [
        TermSpan(term, start, end) for start, end in overlap_spans
    ]
    assert term_occurrence_counts(text, (term,)) == {term: len(default_spans)}


@pytest.mark.parametrize(
    ("text", "term", "mode", "spans"),
    [
        ("cart art article", "art", "word", ((5, 8),)),
        ("中art文", "art", "word", ((1, 4),)),
        ("foo_bar", "bar", "word", ((4, 7),)),
        ("a,b a b a-b", "a b", "phrase", ((4, 7),)),
        ("中abc", "中a", "no_space", ((0, 2),)),
        ("qwa猫", "a猫", "no_space", ((2, 4),)),
        ("xc++ c++_ 中c++ c++中 c++", "c++", "literal", ((20, 23),)),
        ("c c ++ c++", "c ++", "literal", ((2, 6),)),
        ("foo bar foo. bar", "foo. bar", "literal", ((8, 16),)),
    ],
)
def test_term_spans_preserve_boundaries_for_each_match_mode(
    text: str,
    term: str,
    mode: str,
    spans: tuple[tuple[int, int], ...],
) -> None:
    assert term_match_mode(term) == mode
    assert list(term_occurrence_spans(text, (term,), overlapping=True)) == [
        TermSpan(term, start, end) for start, end in spans
    ]


def test_term_spans_normalize_deduplicate_and_interleave_by_end() -> None:
    assert list(
        term_occurrence_spans(
            "  Ａrt,\tＣ++  and  文測 art 文測  ",
            ("文測", "ART", "art", "Ｃ++", "c++", "missing"),
        )
    ) == [
        TermSpan("art", 0, 3),
        TermSpan("c++", 5, 8),
        TermSpan("文測", 13, 15),
        TermSpan("art", 16, 19),
        TermSpan("文測", 20, 22),
    ]


@pytest.mark.parametrize(
    "linebreak",
    ["\n", "\r\n", "\r", "\v", "\f", "\x85", "\u2028", "\u2029"],
    ids=["lf", "crlf", "cr", "vt", "ff", "nel", "line-separator", "paragraph-separator"],
)
def test_preserved_linebreaks_keep_offsets_and_block_cross_line_spans(
    linebreak: str,
) -> None:
    text = f"  Ａlpha{linebreak}BETA\t word  "
    assert normalize_text(text) == "alpha beta word"
    assert normalize_text(text, preserve_newlines=True) == f"alpha{linebreak}beta word"
    assert term_occurrence_counts(text, ("alpha beta",)) == {"alpha beta": 1}
    assert list(term_occurrence_spans(text, ("alpha beta",))) == [
        TermSpan("alpha beta", 0, 10),
    ]
    beta_start = 5 + len(linebreak)
    assert list(
        term_occurrence_spans(
            text,
            ("alpha beta", "beta word", "alpha", "beta"),
            preserve_newlines=True,
        )
    ) == [
        TermSpan("alpha", 0, 5),
        TermSpan("beta", beta_start, beta_start + 4),
        TermSpan("beta word", beta_start, beta_start + 9),
    ]


def test_preserved_linebreak_matching_rejects_multiline_terms() -> None:
    with pytest.raises(ValueError):
        list(
            term_occurrence_spans(
                "alpha beta", ("alpha\nbeta",), preserve_newlines=True,
            )
        )


@pytest.mark.parametrize(
    ("text", "complete_term", "partial_terms"),
    [
        ("甲\uFE00乙", "甲\uFE00", ("甲", "\uFE00乙")),
        ("👩‍🔬", "👩‍🔬", ("👩", "🔬")),
    ],
)
def test_term_spans_require_complete_graphemes(
    text: str,
    complete_term: str,
    partial_terms: tuple[str, ...],
) -> None:
    terms = (*partial_terms, complete_term)
    expected = [TermSpan(complete_term, 0, len(complete_term))]
    assert list(term_occurrence_spans(text, terms)) == expected
    assert list(
        term_occurrence_spans(text, terms, overlapping=True)
    ) == expected


def test_literal_span_scan_continues_after_an_invalid_prefix() -> None:
    assert list(term_occurrence_spans("xa-a-a", ("a-a",))) == [
        TermSpan("a-a", 3, 6),
    ]
    assert list(term_occurrence_spans("xa-a-a", ("a-a",), overlapping=True)) == [
        TermSpan("a-a", 3, 6),
    ]


def test_han_extension_g_uses_no_space_spans_and_can_overlap() -> None:
    term = "\U00030000" * 13
    text = "\U00030000" * 14
    assert term_match_mode(term) == "no_space"
    assert list(term_occurrence_spans(text, (term,))) == [TermSpan(term, 0, 13)]
    assert list(term_occurrence_spans(text, (term,), overlapping=True)) == [
        TermSpan(term, 0, 13),
        TermSpan(term, 1, 14),
    ]
