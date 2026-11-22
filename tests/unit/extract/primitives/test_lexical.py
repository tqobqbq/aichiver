from __future__ import annotations

import pytest

from aichiver.extract.primitives.lexical import (
    TermSpan,
    grapheme_clusters,
    lexical_feature_tokens,
    lexical_words,
    normalize_text,
    term_match_mode,
    term_occurrence_counts,
    term_occurrence_spans,
    word_tokens,
)


def test_uax29_graphemes_keep_combining_and_zwj_sequences_together() -> None:
    assert grapheme_clusters("e\u0301 👩‍🔬") == ("é", " ", "👩‍🔬")
    assert word_tokens("👩‍🔬 science") == ["science"]


def test_cached_normalization_keeps_newline_policy_separate() -> None:
    value = " Ａ\tＢ\r\nＣ "
    for _ in range(2):
        assert normalize_text(value) == "a b c"
        assert normalize_text(value, preserve_newlines=True) == "a b\r\nc"


def test_lexical_caches_do_not_retain_long_inputs() -> None:
    from aichiver.extract.primitives import lexical

    lexical._cached_normalize_text.cache_clear()
    lexical._cached_term_match_mode.cache_clear()
    value = "Ａ" * 256
    assert normalize_text(value) == "a" * 256
    assert term_match_mode(value) == "word"
    assert lexical._cached_normalize_text.cache_info().currsize == 0
    assert lexical._cached_term_match_mode.cache_info().currsize == 0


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
    assert [token for token in lexical_feature_tokens("climate change research") if token.startswith("phrase:")] == [
        "phrase:climate change",
        "phrase:change research",
        "phrase:climate change research",
    ]
    assert not any(token.startswith("phrase:") for token in lexical_feature_tokens("climate, change"))
    assert term_occurrence_counts(
        "cart art article climate change climate-change",
        ("art", "climate change"),
    ) == {"art": 1, "climate change": 1}


@pytest.mark.parametrize(("text", "terms", "limit", "max_bytes", "expected"), [
    (
        "Alpha beta, gamma delta! alpha beta", (), 64, 112,
        ("word:alpha", "phrase:alpha beta", "word:beta", "phrase:gamma delta", "word:gamma", "word:delta"),
    ),
    (
        "Ｆｕｋｕｚａｗａ Yumi, 祐巳𠀀𠀁。福沢祐巳", ("Fukuzawa Yumi", "福沢祐巳", "祐巳"), 64, 112,
        (
            "word:fukuzawa", "phrase:fukuzawa yumi", "domain:fukuzawa yumi", "ngram:祐巳",
            "word:yumi", "domain:祐巳", "ngram:巳𠀀", "word:祐", "domain:福沢祐巳", "ngram:𠀀𠀁",
            "word:巳", "ngram:福沢", "word:𠀀", "ngram:沢祐", "word:𠀁", "ngram:祐巳𠀀",
            "word:福沢", "ngram:巳𠀀𠀁", "ngram:福沢祐", "ngram:沢祐巳", "ngram:祐巳𠀀𠀁", "ngram:福沢祐巳",
        ),
    ),
    (
        "中文 hello world 日本語", ("hello world",), 7, 112,
        ("word:中文", "phrase:中文 hello", "domain:hello world", "ngram:中文",
         "word:日本語", "phrase:hello world 日本語", "ngram:日本語"),
    ),
    ("中文 hello world 日本語", ("hello world",), 64, 10, ("word:hello", "word:world")),
    ("中文 hello world 日本語", ("hello world",), 0, 112, ()),
    (
        "e\u0301 cafe\u0301 q\u0301 𠀀𠀁 👩‍💻", (), 64, 112,
        ("word:é", "phrase:é café", "ngram:𠀀𠀁", "word:café", "phrase:café q́", "word:q́",
         "phrase:q́ 𠀀", "word:𠀀", "phrase:é café q́", "word:𠀁", "phrase:café q́ 𠀀"),
    ),
])
def test_feature_tokens_preserve_order_boundaries_and_channel_budgets(text, terms, limit, max_bytes, expected) -> None:
    assert lexical_feature_tokens(
        text, domain_terms=iter(terms), limit=limit, max_token_bytes=max_bytes,
    ) == expected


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
        ("中abc", "中a", "no_space", ()),
        ("qwa猫", "a猫", "no_space", ()),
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


@pytest.mark.parametrize("gap", ["\x1c", "\x1d", "\x1e", "\x1f"])
@pytest.mark.parametrize("preserve_newlines", [False, True])
def test_phrase_presence_filter_keeps_python_whitespace_gaps(gap, preserve_newlines):
    assert list(term_occurrence_spans(
        f"alpha{gap}beta", ("absent phrase", "alpha beta"),
        preserve_newlines=preserve_newlines,
    )) == [TermSpan("alpha beta", 0, 10)]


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


@pytest.mark.parametrize("text", [
    "中文分词可以识别自然语言中的基本词语",
    "福沢祐巳と小笠原祥子の関係について解説します",
    "ภาษาไทยเป็นภาษาที่ใช้เขียนเรื่องราวต่างๆ",
])
def test_icu_words_segment_unspaced_languages_and_keep_original_spans(text: str) -> None:
    normalized = normalize_text(text)
    words = lexical_words(text)

    assert len(words) >= 5
    assert all(word.value == normalized[word.start:word.end] for word in words)
    assert "".join(word.value for word in words) == normalized


def test_domain_names_add_complete_spans_without_replacing_base_words() -> None:
    text = "福沢祐巳とQwen喵Cloud-v9βの紹介"
    base = lexical_words(text)
    expanded = lexical_words(text, domain_terms=("福沢祐巳", "Qwen喵Cloud-v9β"))

    assert set(base).issubset(expanded)
    assert {"福沢祐巳", "qwen喵cloud-v9β"}.issubset(word.value for word in expanded)
    assert lexical_words(text) == base


def test_icu_utf16_offsets_return_python_offsets_after_non_bmp_graphemes() -> None:
    text = "𠀀𠀁 👩‍🔬 中文hello"
    words = lexical_words(text)

    assert all(text[word.start:word.end] == word.value for word in words)
    assert list(term_occurrence_spans(text, ("中文", "hello"))) == [
        TermSpan("中文", 7, 9), TermSpan("hello", 9, 14),
    ]


def test_counts_and_spans_share_complete_mixed_atom_boundaries() -> None:
    text = "qwa猫 a猫 中abc 中a 甲\ufe00乙"
    terms = ("a猫", "中a", "甲")

    assert term_occurrence_counts(text, terms) == {"a猫": 1, "中a": 1, "甲": 0}
    assert [span.term for span in term_occurrence_spans(text, terms)] == ["a猫", "中a"]


def test_preserved_newlines_keep_word_and_domain_offsets_on_the_mining_text() -> None:
    text = "\n\n福沢祐巳\n\nalpha beta"
    words = lexical_words(text, domain_terms=("福沢祐巳",), preserve_newlines=True)
    assert all(text[word.start:word.end] == word.value for word in words)
    assert next(word.start for word in words if word.value == "alpha") == text.index("alpha")


@pytest.mark.parametrize("text, terms", [
    ("cart art article climate\x1cchange climate-change", ("art", "climate change", "missing")),
    ("a a a a a a and c++ c++", ("a a", "c++")),
    ("甲︀乙 𠀀𠀁 👩‍🔬 中文hello", ("甲", "甲︀", "𠀀𠀁", "👩‍🔬", "hello")),
    ("福沢祐巳と小笠原祥子の物語", ("福沢祐巳", "小笠原祥子")),
])
def test_precomputed_base_words_keep_counts_spans_and_overlap(monkeypatch, text, terms):
    from aichiver.extract.primitives import lexical

    normalized = normalize_text(text)
    normalized_terms = tuple(normalize_text(term) for term in terms)
    words = lexical._lexical_words_normalized(normalized)
    counts = term_occurrence_counts(text, terms)
    spans = list(term_occurrence_spans(text, terms, overlapping=True))
    tokenize = lexical._lexical_words_normalized

    def no_repeated_document(value):
        assert value != normalized, "the complete document was tokenized again"
        return tokenize(value)

    monkeypatch.setattr(lexical, "_lexical_words_normalized", no_repeated_document)
    assert lexical._term_occurrence_counts_normalized(normalized, normalized_terms, words=words) == counts
    assert list(lexical._term_occurrence_spans_normalized(
        normalized, normalized_terms, words=words, overlapping=True,
    )) == spans


def test_term_presence_filter_still_avoids_tokenization_without_matches(monkeypatch):
    from aichiver.extract.primitives import lexical

    def unwanted(_value):
        pytest.fail("absent terms must not trigger word segmentation")

    monkeypatch.setattr(lexical, "_lexical_words_normalized", unwanted)
    assert lexical._term_occurrence_counts_normalized("article body", ("absent",)) == {"absent": 0}
    assert list(lexical._term_occurrence_spans_normalized("article body", ("absent",))) == []


def test_normalized_ngrams_do_not_renormalize_or_split_graphemes(monkeypatch):
    from aichiver.extract.primitives import lexical

    normalized = normalize_text("甲︀乙丙 𠀀𠀁𠀂 ไทย")
    expected = lexical.no_space_ngrams(normalized, limit=20)

    def unwanted(_value, **_kwargs):
        pytest.fail("already-normalized fallback text must not be normalized again")

    monkeypatch.setattr(lexical, "normalize_text", unwanted)
    assert lexical._no_space_ngrams_normalized(normalized, limit=20) == expected
