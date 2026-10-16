from __future__ import annotations

import aichiver.extract.primitives.lexical as lexical

from aichiver.extract.readable_text import readable_text_preview
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.topic.page_scorer import score_topic_text


def _score_html(html: str, vocabulary: KeywordMatcherSnapshot) -> int:
    return score_topic_text(readable_text_preview(html), vocabulary)


def _vocabulary(**overrides) -> KeywordMatcherSnapshot:
    payload = {
        "canonical_name": "Maria-sama ga Miteru",
        "aliases": ("Marimite",),
        "negative_terms": ("fanfiction",),
        "approved_terms": ("Yamayurikai", "Yumi"),
        **overrides,
    }
    return KeywordMatcherSnapshot.from_terms(version="test", **payload)


def test_score_topic_html_counts_distinct_primary_and_approved_terms() -> None:
    html = "<main><h1>Maria-sama ga Miteru</h1><p>Yamayurikai notes about Yumi.</p></main>"
    # 1 primary (25) + 2 approved (20)
    assert _score_html(html, _vocabulary()) == 45


def test_score_topic_html_caps_primary_terms_and_adds_density_bonus() -> None:
    html = (
        "<main><p>Maria-sama ga Miteru Maria-sama ga Miteru Maria-sama ga Miteru "
        "Marimite Marimite</p></main>"
    )
    # 2 distinct primary (50, capped) + density bonus (5 occurrences -> 20)
    assert _score_html(html, _vocabulary()) == 70


def test_score_topic_html_negative_terms_subtract_and_clamp_at_zero() -> None:
    html = "<main><p>fanfiction archive with nothing on topic</p></main>"
    assert _score_html(html, _vocabulary()) == 0


def test_score_topic_empty_text_is_zero() -> None:
    assert score_topic_text("", _vocabulary()) == 0
    assert _score_html("", _vocabulary()) == 0
    assert _score_html("<script>var x=1;</script>", _vocabulary()) == 0


def test_score_topic_text_preserves_literal_angle_brackets() -> None:
    vocabulary = _vocabulary(aliases=(), approved_terms=(), negative_terms=())
    text = "<Maria-sama ga Miteru>"

    assert score_topic_text(text, vocabulary) == 25
    assert _score_html("<p>&lt;Maria-sama ga Miteru&gt;</p>", vocabulary) == 25
    assert _score_html(text, vocabulary) == 0


def test_score_topic_html_ignores_title_and_non_visible_link_attributes() -> None:
    vocabulary = _vocabulary()
    first = (
        "<head><title>Maria-sama ga Miteru</title></head>"
        '<main><a href="/plain" title="Maria-sama ga Miteru" '
        'aria-label="Maria-sama ga Miteru" rel="nofollow">Yumi</a></main>'
    )
    second = (
        "<head><title>Unrelated browser title</title></head>"
        '<main><a href="https://other.example/random" title="other" '
        'aria-label="other" rel="external">Yumi</a></main>'
    )

    assert _score_html(first, vocabulary) == _score_html(second, vocabulary) == 10


def test_score_topic_html_uses_lexical_boundaries_for_short_words() -> None:
    vocabulary = _vocabulary(
        canonical_name="art",
        aliases=(),
        approved_terms=(),
        negative_terms=(),
    )

    assert _score_html("<p>article cart</p>", vocabulary) == 0
    assert _score_html("<p>an art exhibit</p>", vocabulary) == 25


def test_score_topic_html_does_not_count_overlapping_phrase_hits() -> None:
    vocabulary = _vocabulary(
        canonical_name="a a",
        aliases=(),
        approved_terms=(),
        negative_terms=(),
    )

    # Three non-overlapping phrase occurrences stay below the density threshold.
    assert _score_html("<p>a a a a a a</p>", vocabulary) == 25


def test_score_topic_html_tokenizes_once_for_a_large_word_lexicon(monkeypatch) -> None:
    calls = 0
    original = lexical.lexical_words

    def counted(value):
        nonlocal calls
        calls += 1
        return original(value)

    monkeypatch.setattr(lexical, "lexical_words", counted)
    vocabulary = _vocabulary(
        canonical_name="topic",
        aliases=(),
        approved_terms=tuple(f"term{index}" for index in range(200)),
        negative_terms=(),
    )

    assert _score_html("<p>topic term199</p>", vocabulary) == 35
    assert calls == 1
