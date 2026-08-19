from __future__ import annotations

import aichiver.extract.primitives.lexical as lexical

from aichiver.learning.feedback.rewards import training_reward
from aichiver.learning.topic.scale import clamp_score
from aichiver.learning.topic.page_scorer import score_topic_page
from aichiver.learning.topic.profile import TopicProfile, TopicSeedUrl


def _profile(**overrides) -> TopicProfile:
    payload = {
        "canonical_name": "Maria-sama ga Miteru",
        "aliases": ("Marimite",),
        "transliterations": (),
        "negative_terms": ("fanfiction",),
        "seed_urls": (TopicSeedUrl("https://example.com/start"),),
        "approved_terms": ("Yamayurikai", "Yumi"),
        **overrides,
    }
    return TopicProfile(**payload)


def test_score_topic_page_counts_distinct_primary_and_approved_terms() -> None:
    html = "<main><h1>Maria-sama ga Miteru</h1><p>Yamayurikai notes about Yumi.</p></main>"
    # 1 primary (25) + 2 approved (20)
    assert score_topic_page(html, _profile()) == 45


def test_score_topic_page_caps_primary_terms_and_adds_density_bonus() -> None:
    html = (
        "<main><p>Maria-sama ga Miteru Maria-sama ga Miteru Maria-sama ga Miteru "
        "Marimite Marimite</p></main>"
    )
    # 2 distinct primary (50, capped) + density bonus (5 occurrences -> 20)
    assert score_topic_page(html, _profile()) == 70


def test_score_topic_page_negative_terms_subtract_and_clamp_at_zero() -> None:
    html = "<main><p>fanfiction archive with nothing on topic</p></main>"
    assert score_topic_page(html, _profile()) == 0


def test_score_topic_page_without_profile_is_neutral_and_empty_text_is_zero() -> None:
    assert score_topic_page("<p>anything</p>", None) == 50
    assert score_topic_page("", _profile()) == 0
    assert score_topic_page("<script>var x=1;</script>", _profile()) == 0


def test_score_topic_page_ignores_title_and_non_visible_link_attributes() -> None:
    profile = _profile()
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

    assert score_topic_page(first, profile) == score_topic_page(second, profile) == 10


def test_score_topic_page_uses_lexical_boundaries_for_short_words() -> None:
    profile = _profile(
        canonical_name="art",
        aliases=(),
        approved_terms=(),
        negative_terms=(),
    )

    assert score_topic_page("<p>article cart</p>", profile) == 0
    assert score_topic_page("<p>an art exhibit</p>", profile) == 25


def test_score_topic_page_does_not_count_overlapping_phrase_hits() -> None:
    profile = _profile(
        canonical_name="a a",
        aliases=(),
        approved_terms=(),
        negative_terms=(),
    )

    # Three non-overlapping phrase occurrences stay below the density threshold.
    assert score_topic_page("<p>a a a a a a</p>", profile) == 25


def test_score_topic_page_tokenizes_once_for_a_large_word_lexicon(monkeypatch) -> None:
    calls = 0
    original = lexical.lexical_words

    def counted(value):
        nonlocal calls
        calls += 1
        return original(value)

    monkeypatch.setattr(lexical, "lexical_words", counted)
    profile = _profile(
        canonical_name="topic",
        aliases=(),
        approved_terms=tuple(f"term{index}" for index in range(200)),
        negative_terms=(),
    )

    assert score_topic_page("<p>topic term199</p>", profile) == 35
    assert calls == 1


def test_training_reward_bands_match_page_score_thresholds() -> None:
    assert training_reward(100) == 1.0
    assert training_reward(70) == 1.0
    assert training_reward(69) == 0.4
    assert training_reward(40) == 0.4
    assert training_reward(39) == 0.0
    assert training_reward(0) == 0.0


def test_clamp_score_is_the_single_zero_to_hundred_home() -> None:
    assert clamp_score(-5) == 0
    assert clamp_score(0) == 0
    assert clamp_score(64.4) == 64
    assert clamp_score(64.9) == 65
    assert clamp_score(100) == 100
    assert clamp_score(240) == 100
