from webarchiver.scoring.link_features import compute_features
from webarchiver.scoring.topic_link_scorer import score_topic_link
from webarchiver.topic_profile import TopicProfile
from webarchiver.topic_terms import any_term_matches


def test_any_term_matches_accepts_text_then_terms() -> None:
    assert any_term_matches("マリみて context", ("マリみて",)) is True
    assert any_term_matches(None, ("マリみて",)) is False


def test_score_topic_link_rewards_alias_matches_and_main_content_context() -> None:
    profile = TopicProfile(
        canonical_name="Maria-sama ga Miteru",
        aliases=("マリア様がみてる", "マリみて"),
        transliterations=("Maria-sama ga Miteru",),
        negative_terms=("fanfiction",),
        seed_urls=("https://example.com/topic/maria-sama",),
        approved_terms=("福沢祐巳",),
    )
    features = compute_features(
        source_url="https://example.com/post/1",
        target_url="https://other.example.org/topic/maria-sama",
        anchor_text="マリみて",
        surrounding_text="マリア様がみてるのまとめ",
        dom_region="main",
        source_page_score=80,
    )

    result = score_topic_link(profile, features)

    assert result.hit_score >= 70
    assert result.uncertainty_score <= 30
    assert result.breakdown["anchor_match"] > 0
    assert result.breakdown["surrounding_text_match"] > 0
    assert result.breakdown["main_region_bonus"] > 0


def test_score_topic_link_penalizes_footer_and_negative_term_collisions() -> None:
    profile = TopicProfile(
        canonical_name="Maria-sama ga Miteru",
        aliases=("マリア様がみてる",),
        transliterations=("Maria-sama ga Miteru",),
        negative_terms=("fanfiction",),
        seed_urls=("https://example.com/topic/maria-sama",),
        approved_terms=(),
    )
    features = compute_features(
        source_url="https://example.com/",
        target_url="https://example.com/search?q=maria-sama+fanfiction",
        anchor_text="fanfiction",
        surrounding_text="fanfiction links",
        dom_region="footer",
        source_page_score=10,
    )

    result = score_topic_link(profile, features)

    assert result.hit_score < 20
    assert result.breakdown["negative_term_penalty"] < 0
    assert result.breakdown["footer_penalty"] < 0


def test_score_topic_link_counts_approved_terms_as_positive_topic_terms() -> None:
    profile = TopicProfile(
        canonical_name="Maria-sama ga Miteru",
        aliases=(),
        transliterations=(),
        negative_terms=(),
        seed_urls=("https://example.com/topic/maria-sama",),
        approved_terms=("福沢祐巳",),
    )
    features = compute_features(
        source_url="https://example.com/post/1",
        target_url="https://example.com/topic/maria-sama",
        anchor_text="福沢祐巳",
        surrounding_text="福沢祐巳の登場回まとめ",
        source_page_score=0,
    )

    result = score_topic_link(profile, features)

    assert result.breakdown["anchor_match"] == 40
    assert result.breakdown["surrounding_text_match"] == 25
    assert result.breakdown["approved_term_match"] == 10


def test_score_topic_link_rewards_topic_terms_in_target_url_tokens() -> None:
    profile = TopicProfile(
        canonical_name="Maria-sama ga Miteru",
        aliases=(),
        transliterations=(),
        negative_terms=(),
        seed_urls=("https://example.com/topic/maria-sama",),
        approved_terms=("Fukuzawa Yumi",),
    )
    features = compute_features(
        source_url="https://example.com/post/1",
        target_url="https://other.example.org/wiki/Fukuzawa-Yumi",
        anchor_text="Profile",
        surrounding_text="Character profile",
        dom_region="main",
        source_page_score=0,
    )

    result = score_topic_link(profile, features)

    assert result.breakdown["url_token_match"] == 20
    assert result.hit_score == 30


def test_score_topic_link_does_not_penalize_negative_source_page_score() -> None:
    profile = TopicProfile(
        canonical_name="Maria-sama ga Miteru",
        aliases=("マリみて",),
        transliterations=(),
        negative_terms=(),
        seed_urls=("https://example.com/topic/maria-sama",),
        approved_terms=(),
    )
    features = compute_features(
        source_url="https://example.com/post/1",
        target_url="https://example.com/topic/maria-sama",
        anchor_text="マリみて",
        source_page_score=-1,
    )

    result = score_topic_link(profile, features)

    assert result.breakdown["anchor_match"] == 40
    assert result.breakdown["source_page_bonus"] == 0
    assert result.hit_score == 40
