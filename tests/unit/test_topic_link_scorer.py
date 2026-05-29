from webarchiver.scoring.link_features import compute_features
from webarchiver.scoring.topic_link_scorer import (
    TopicScorerParameters,
    score_topic_link,
    score_topic_link_with_parameters,
)
from webarchiver.scoring.topic_scorer_versions import DEFAULT_TOPIC_SCORER_PARAMETERS, scorer_parameters_from_json
from webarchiver.scoring.topic_terms import any_term_matches
from webarchiver.scoring.topic_profile import TopicProfile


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


def test_score_topic_link_exposes_reproducible_feature_log() -> None:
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
        target_url="https://example.com/search?q=maria-sama",
        anchor_text="マリみて",
        surrounding_text="マリみて search result",
        dom_region="related",
        source_page_score=70,
    )

    result = score_topic_link(profile, features)

    assert result.feature_log == {
        "same_domain": True,
        "likely_content_path": False,
        "looks_like_trap": True,
        "dom_region": "related",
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


def test_score_topic_link_penalizes_boilerplate_context_regions() -> None:
    profile = TopicProfile(
        canonical_name="Maria-sama ga Miteru",
        aliases=("マリア様がみてる",),
        transliterations=("Maria-sama ga Miteru",),
        negative_terms=(),
        seed_urls=("https://example.com/topic/maria-sama",),
        approved_terms=(),
    )

    scored_regions = {}
    for region in ("nav", "aside", "sidebar", "related", "comment"):
        features = compute_features(
            source_url="https://example.com/",
            target_url="https://example.com/topic/maria-sama",
            anchor_text="マリア様がみてる",
            surrounding_text="マリア様がみてる related links",
            dom_region=region,
        )

        result = score_topic_link(profile, features)

        scored_regions[region] = result.hit_score
        assert result.breakdown["boilerplate_region_penalty"] < 0

    main_result = score_topic_link(
        profile,
        compute_features(
            source_url="https://example.com/",
            target_url="https://example.com/topic/maria-sama",
            anchor_text="マリア様がみてる",
            surrounding_text="マリア様がみてる article body",
            dom_region="main",
        ),
    )

    assert all(score < main_result.hit_score for score in scored_regions.values())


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


def test_parameterized_scorer_reproduces_default_rule_version() -> None:
    profile = TopicProfile(
        canonical_name="Maria-sama ga Miteru",
        aliases=("マリみて",),
        transliterations=(),
        negative_terms=("fanfiction",),
        seed_urls=("https://example.com/topic/maria-sama",),
        approved_terms=("福沢祐巳",),
    )
    features = compute_features(
        source_url="https://example.com/post/1",
        target_url="https://example.com/wiki/Fukuzawa-Yumi",
        anchor_text="マリみて",
        surrounding_text="福沢祐巳",
        dom_region="main",
        source_page_score=80,
    )

    legacy = score_topic_link(profile, features)
    parameterized = score_topic_link_with_parameters(profile, features, DEFAULT_TOPIC_SCORER_PARAMETERS)

    assert parameterized == legacy


def test_scorer_parameters_from_json_bounds_weight_values() -> None:
    params = scorer_parameters_from_json(
        {
            "weights": {
                "anchor_match": 999,
                "footer_penalty": -999,
            },
            "thresholds": {
                "strong": 150,
                "weak": -1,
            },
        }
    )

    assert params.weights["anchor_match"] == 100
    assert params.weights["footer_penalty"] == -100
    assert params.thresholds["strong"] == 100
    assert params.thresholds["weak"] == 0


def test_scorer_parameters_from_json_bounds_source_page_bonus_cap_to_nonnegative() -> None:
    params = scorer_parameters_from_json({"weights": {"source_page_bonus_cap": -5}})

    assert params.weights["source_page_bonus_cap"] == 0


def test_default_scorer_does_not_apply_trap_penalty_for_rule_v1() -> None:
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
        target_url="https://example.com/search?q=maria-sama",
        anchor_text="マリみて",
    )

    result = score_topic_link(profile, features)

    assert result.breakdown["anchor_match"] == 40
    assert result.breakdown["trap_penalty"] == 0
    assert result.hit_score == 40


def test_compute_features_flags_repeated_query_parameter_traps() -> None:
    features = compute_features(
        source_url="https://example.com/post/1",
        target_url=(
            "https://example.com/products?color=red&color=blue&color=green&color=black&"
            "sort=price&view=grid&session=abc&ref=nav"
        ),
        anchor_text="Products",
    )

    assert features.looks_like_trap is True


def test_custom_parameters_change_score_breakdown() -> None:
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
    )
    params = TopicScorerParameters(
        version="custom",
        weights={**DEFAULT_TOPIC_SCORER_PARAMETERS.weights, "anchor_match": 55},
        thresholds=DEFAULT_TOPIC_SCORER_PARAMETERS.thresholds,
    )

    result = score_topic_link_with_parameters(profile, features, params)

    assert result.breakdown["anchor_match"] == 55
    assert result.hit_score == 55


def test_score_topic_link_applies_precomputed_graph_feature_evidence_without_raw_urls() -> None:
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
    )
    params = TopicScorerParameters(
        version="graph-aware",
        weights={**DEFAULT_TOPIC_SCORER_PARAMETERS.weights, "graph_inlink_bonus_cap": 12},
        thresholds=DEFAULT_TOPIC_SCORER_PARAMETERS.thresholds,
    )

    result = score_topic_link_with_parameters(
        profile,
        features,
        params,
        graph_features={
            "graph_feature_version": "topic-graph-feature-snapshot-2026-05-21",
            "target": {
                "target_url_id": 42,
                "in_degree": 6,
                "observation_count": 30,
                "max_topic_score": 88,
                "raw_url": "https://example.com/topic/maria-sama",
            },
        },
    )

    assert result.breakdown["graph_inlink_bonus"] == 10
    assert result.hit_score == 50
    assert result.feature_log["graph_feature_version"] == "topic-graph-feature-snapshot-2026-05-21"
    assert result.feature_log["graph_priority_adjustment"] == {
        "profile": "graphx-inspired-topic-link-graph-priority-adjustment-v1",
        "source": "precomputed_topic_graph_features",
        "target_url_id": 42,
        "in_degree": 6,
        "observation_count": 30,
        "max_topic_score": 88,
        "bonus": 10,
        "cap": 12,
        "raw_url_persisted": False,
    }
    assert "graph_inlink_bonus" in result.feature_log["matched_signals"]
    assert "https://example.com" not in repr(result.feature_log["graph_priority_adjustment"])
