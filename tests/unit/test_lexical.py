from __future__ import annotations

from webarchiver.candidate_discovery.features import (
    FEATURE_NAMESPACE_SHIFT,
    HASH_DIM,
    FeatureNamespace,
    feature_namespace,
    hashed_feature_vector,
    partition_feature_vector,
    _hash_name,
)
from webarchiver.candidate_discovery.types import UrlCandidate
from webarchiver.scoring.lexical import (
    compact_grapheme_runs,
    grapheme_clusters,
    grapheme_ngrams,
    normalize_text,
    term_match_mode,
    term_matches,
    term_occurrence_counts,
    term_occurrences,
    word_phrases,
    word_tokens,
)
from webarchiver.scoring.link_context import LinkDomContext


def _candidate(*, anchor_text: str | None, surrounding_text: str | None = None) -> UrlCandidate:
    return UrlCandidate(
        url="https://example.test/target",
        source_url="https://example.test/source",
        source_attr="href",
        source_selector="a[href]",
        raw_value="/target",
        anchor_text=anchor_text,
        surrounding_text=surrounding_text,
        dom=LinkDomContext.bounded(region="main"),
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
    assert term_matches("cart art article", "art") is True
    assert term_matches("cart article", "art") is False
    assert term_matches("climate change research", "climate change") is True
    assert term_matches("climate-change research", "climate change") is False


def test_phrase_occurrences_are_non_overlapping() -> None:
    assert term_occurrences("a a a", "a a") == 1
    assert term_occurrences("a a a a", "a a") == 2


def test_bulk_term_occurrences_normalize_deduplicate_and_keep_zero_counts() -> None:
    assert term_occurrence_counts(
        "Art, C++ and 中文測試",
        ("ART", "art", "C++", "文測", "missing"),
    ) == {
        "art": 1,
        "c++": 1,
        "文測": 1,
        "missing": 0,
    }


def test_no_space_terms_use_substring_mode_and_ngrams_use_graphemes() -> None:
    assert term_match_mode("文測") == "no_space"
    assert term_matches("中文測試", "文測") is True
    assert grapheme_ngrams("中文測試", min_n=2, max_n=3) == [
        "中文",
        "文測",
        "測試",
        "中文測",
        "文測試",
    ]


def test_compact_runs_keep_mixed_no_space_text_but_stop_at_punctuation() -> None:
    assert [run.value for run in compact_grapheme_runs("第2章 foo-bar")] == [
        "第2章",
        "foo",
        "bar",
    ]
    assert grapheme_ngrams("第2章", min_n=3, max_n=3) == ["第2章"]
    assert grapheme_ngrams("foo-bar", min_n=2, max_n=6) == [
        "fo",
        "oo",
        "foo",
        "ba",
        "ar",
        "bar",
    ]
    assert grapheme_ngrams(
        "甲afoob乙",
        min_n=3,
        max_n=3,
        no_space_only=True,
    ) == ["甲af", "ob乙"]


def test_mixed_no_space_and_punctuation_terms_have_explicit_match_modes() -> None:
    assert term_match_mode("第2章") == "no_space"
    assert term_matches("目录 第2章 开始", "第2章") is True
    assert term_match_mode("C++") == "literal"
    assert term_occurrences("C++ and C++", "C++") == 2
    assert term_matches("XC++", "C++") is False
    assert term_match_mode("C ++") == "literal"
    assert term_occurrences("C ++ and C alone", "C ++") == 1


def test_grapheme_layer_covers_no_space_scripts_and_cjk_extension_b() -> None:
    samples = (
        "กำลัง",
        "ກຳລັງ",
        "កុំភ្លេច",
        "ကမ္ဘာ",
        "𠀀𠀁𠀂",
    )
    for sample in samples:
        clusters = grapheme_clusters(sample)
        assert clusters
        assert "".join(clusters) == normalize_text(sample)
        assert all(not cluster.startswith("\u0301") for cluster in clusters)


def test_namespace_bits_are_recoverable_without_changing_vector_shape() -> None:
    candidate = _candidate(
        anchor_text="climate change",
        surrounding_text="before climate change after",
    )
    vector = hashed_feature_vector(candidate)

    assert isinstance(vector, tuple)
    assert all(0 <= index < HASH_DIM for index in vector)
    grouped = partition_feature_vector(vector)
    assert FeatureNamespace.STRUCTURE in grouped
    assert FeatureNamespace.ANCHOR in grouped
    assert FeatureNamespace.CONTEXT_LEFT in grouped
    assert FeatureNamespace.CONTEXT_RIGHT in grouped
    assert FeatureNamespace.INTERACTION in grouped
    assert all(
        index >> FEATURE_NAMESPACE_SHIFT == int(namespace)
        for namespace, values in grouped.items()
        for index in values
    )


def test_same_payload_in_different_namespaces_never_shares_an_index() -> None:
    indices = {
        namespace: _hash_name("shared", namespace=namespace)
        for namespace in (
            FeatureNamespace.STRUCTURE,
            FeatureNamespace.ANCHOR,
            FeatureNamespace.CONTEXT_LEFT,
            FeatureNamespace.CONTEXT_RIGHT,
            FeatureNamespace.CONTEXT,
            FeatureNamespace.LEXICON,
            FeatureNamespace.INTERACTION,
        )
    }
    assert len(set(indices.values())) == len(indices)
    assert {feature_namespace(index) for index in indices.values()} == set(indices)
