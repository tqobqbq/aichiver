from webarchiver.scoring.link_features import compute_features
from webarchiver.scoring.topic_link_scorer import score_topic_link
from webarchiver.topic_profile import TopicProfile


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
