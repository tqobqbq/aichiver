from webarchiver.scoring.link_features import compute_features
from webarchiver.scoring.link_context import LinkDomContext
from webarchiver.scoring.topic_link_scorer import (
    DEFAULT_TOPIC_SCORER_PARAMETERS,
    TopicScorerParameters,
    score_topic_link,
    score_topic_link_with_parameters,
)
from webarchiver.scoring.topic_terms import any_term_matches
from webarchiver.scoring.topic_profile import TopicProfile, TopicSeedUrl


def _seed_urls() -> tuple[TopicSeedUrl, ...]:
    return (TopicSeedUrl("https://example.com/topic/maria-sama"),)


def _dom(region: str = "body") -> LinkDomContext:
    return LinkDomContext.bounded(region=region)


def test_any_term_matches_accepts_text_then_terms() -> None:
    assert any_term_matches("マリみて context", ("マリみて",)) is True
    assert any_term_matches(None, ("マリみて",)) is False


def test_score_topic_link_rewards_alias_matches_and_main_content_context() -> None:
    profile = TopicProfile(
        canonical_name="Maria-sama ga Miteru",
        aliases=("マリア様がみてる", "マリみて"),
        transliterations=("Maria-sama ga Miteru",),
        negative_terms=("fanfiction",),
        seed_urls=_seed_urls(),
        approved_terms=("福沢祐巳",),
    )
    features = compute_features(
        anchor_text="マリみて",
        surrounding_text="マリア様がみてるのまとめ",
        dom=_dom("main"),
        source_page_score=80,
    )

    result = score_topic_link(profile, features)

    assert result.hit_score >= 70
    assert result.rule_gap_score <= 30
    assert result.breakdown["anchor_match"] > 0
    assert result.breakdown["surrounding_text_match"] > 0
    assert result.breakdown["main_region_bonus"] > 0


def test_score_topic_link_exposes_reproducible_feature_log() -> None:
    profile = TopicProfile(
        canonical_name="Maria-sama ga Miteru",
        aliases=("マリみて",),
        transliterations=(),
        negative_terms=(),
        seed_urls=_seed_urls(),
        approved_terms=(),
    )
    features = compute_features(
        anchor_text="マリみて",
        surrounding_text="マリみて search result",
        dom=_dom("related"),
        source_page_score=70,
    )

    result = score_topic_link(profile, features)

    assert result.feature_log == {
        "dom_region": "related",
        "dom_path": (),
        "container_tag": "unknown",
        "link_position": "unknown",
        "container_link_count": "0",
        "container_text_length": "0",
        "source_page_score": 70,
        "matched_signals": [
            "anchor_match",
            "surrounding_text_match",
            "boilerplate_region_penalty",
            "source_page_bonus",
        ],
    }


def test_score_topic_link_penalizes_footer_and_negative_term_collisions() -> None:
    profile = TopicProfile(
        canonical_name="Maria-sama ga Miteru",
        aliases=("マリア様がみてる",),
        transliterations=("Maria-sama ga Miteru",),
        negative_terms=("fanfiction",),
        seed_urls=_seed_urls(),
        approved_terms=(),
    )
    features = compute_features(
        anchor_text="fanfiction",
        surrounding_text="fanfiction links",
        dom=_dom("footer"),
        source_page_score=10,
    )

    result = score_topic_link(profile, features)

    assert result.hit_score < 20
    assert result.breakdown["negative_term_penalty"] < 0
    assert result.breakdown["footer_penalty"] < 0


def test_score_topic_link_penalizes_boilerplate_context_regions() -> None:
    profile = TopicProfile(
        canonical_name="Maria-sama ga Miteru",
        aliases=("マリア様がみてる",),
        transliterations=("Maria-sama ga Miteru",),
        negative_terms=(),
        seed_urls=_seed_urls(),
        approved_terms=(),
    )

    scored_regions = {}
    for region in ("nav", "aside", "sidebar", "related", "comment"):
        features = compute_features(
            anchor_text="マリア様がみてる",
            surrounding_text="マリア様がみてる related links",
            dom=_dom(region),
        )

        result = score_topic_link(profile, features)

        scored_regions[region] = result.hit_score
        assert result.breakdown["boilerplate_region_penalty"] < 0

    main_result = score_topic_link(
        profile,
        compute_features(
            anchor_text="マリア様がみてる",
            surrounding_text="マリア様がみてる article body",
            dom=_dom("main"),
        ),
    )

    assert all(score < main_result.hit_score for score in scored_regions.values())


def test_score_topic_link_rewards_article_content_region() -> None:
    profile = TopicProfile(
        canonical_name="Maria-sama ga Miteru",
        aliases=("マリア様がみてる",),
        transliterations=(),
        negative_terms=(),
        seed_urls=_seed_urls(),
        approved_terms=(),
    )

    result = score_topic_link(
        profile,
        compute_features(
            anchor_text="マリア様がみてる",
            dom=_dom("article"),
        ),
    )

    assert result.breakdown["main_region_bonus"] > 0


def test_score_topic_link_counts_approved_terms_as_positive_topic_terms() -> None:
    profile = TopicProfile(
        canonical_name="Maria-sama ga Miteru",
        aliases=(),
        transliterations=(),
        negative_terms=(),
        seed_urls=_seed_urls(),
        approved_terms=("福沢祐巳",),
    )
    features = compute_features(
        anchor_text="福沢祐巳",
        surrounding_text="福沢祐巳の登場回まとめ",
        source_page_score=0,
    )

    result = score_topic_link(profile, features)

    assert result.breakdown["anchor_match"] == 40
    assert result.breakdown["surrounding_text_match"] == 25
    assert result.breakdown["approved_term_match"] == 10


def test_score_topic_link_uses_only_visible_text_not_target_identity() -> None:
    profile = TopicProfile(
        canonical_name="Maria-sama ga Miteru",
        aliases=(),
        transliterations=(),
        negative_terms=(),
        seed_urls=_seed_urls(),
        approved_terms=("Fukuzawa Yumi",),
    )
    features = compute_features(
        anchor_text="Profile",
        surrounding_text="Character profile",
        dom=_dom("main"),
        source_page_score=0,
    )

    result = score_topic_link(profile, features)

    assert result.hit_score == 10
    assert "url_token_match" not in result.breakdown


def test_score_topic_link_does_not_penalize_negative_source_page_score() -> None:
    profile = TopicProfile(
        canonical_name="Maria-sama ga Miteru",
        aliases=("マリみて",),
        transliterations=(),
        negative_terms=(),
        seed_urls=_seed_urls(),
        approved_terms=(),
    )
    features = compute_features(
        anchor_text="マリみて",
        source_page_score=-1,
    )

    result = score_topic_link(profile, features)

    assert result.breakdown["anchor_match"] == 40
    assert result.breakdown["source_page_bonus"] == 0
    assert result.hit_score == 40


def test_parameterized_scorer_reproduces_default_rule_version() -> None:
    profile = TopicProfile(
        canonical_name="Maria-sama ga Miteru",
        aliases=("マリみて",),
        transliterations=(),
        negative_terms=("fanfiction",),
        seed_urls=_seed_urls(),
        approved_terms=("福沢祐巳",),
    )
    features = compute_features(
        anchor_text="マリみて",
        surrounding_text="福沢祐巳",
        dom=_dom("main"),
        source_page_score=80,
    )

    legacy = score_topic_link(profile, features)
    parameterized = score_topic_link_with_parameters(profile, features, DEFAULT_TOPIC_SCORER_PARAMETERS)

    assert parameterized == legacy


def test_custom_parameters_change_score_breakdown() -> None:
    profile = TopicProfile(
        canonical_name="Maria-sama ga Miteru",
        aliases=("マリみて",),
        transliterations=(),
        negative_terms=(),
        seed_urls=_seed_urls(),
        approved_terms=(),
    )
    features = compute_features(
        anchor_text="マリみて",
    )
    params = TopicScorerParameters(
        weights={**DEFAULT_TOPIC_SCORER_PARAMETERS.weights, "anchor_match": 55},
    )

    result = score_topic_link_with_parameters(profile, features, params)

    assert result.breakdown["anchor_match"] == 55
    assert result.hit_score == 55
