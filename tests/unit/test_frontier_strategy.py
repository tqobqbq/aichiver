import pytest

from webarchiver.scheduler.frontier_strategy import (
    DEFAULT_FRONTIER_STRATEGY,
    frontier_strategy_descriptor_from_json,
    validate_frontier_strategy_descriptor_json,
)


def test_frontier_strategy_descriptor_includes_focus_policy_for_audit() -> None:
    assert DEFAULT_FRONTIER_STRATEGY.focus_policy == {
        "mode": "soft-focus",
        "irrelevant_page_outlink_policy": "score",
    }
    assert DEFAULT_FRONTIER_STRATEGY.to_policy_snapshot()["focus_policy"] == {
        "mode": "soft-focus",
        "irrelevant_page_outlink_policy": "score",
    }
    assert DEFAULT_FRONTIER_STRATEGY.to_audit_json()["focus_policy"] == {
        "mode": "soft-focus",
        "irrelevant_page_outlink_policy": "score",
    }


def test_frontier_strategy_descriptor_includes_refetch_policy_for_audit() -> None:
    expected = {
        "source": "path_heuristics.revisit_hint",
        "rapid_revisit_seconds": 3600,
        "normal_revisit_seconds": 604800,
        "slow_revisit_seconds": 2592000,
        "rare_revisit_seconds": 7776000,
    }

    assert DEFAULT_FRONTIER_STRATEGY.refetch_policy == expected
    assert DEFAULT_FRONTIER_STRATEGY.to_policy_snapshot()["refetch_policy"] == expected
    assert DEFAULT_FRONTIER_STRATEGY.to_audit_json()["refetch_policy"] == expected


def test_frontier_strategy_descriptor_includes_robots_policy_for_audit() -> None:
    expected = {
        "source": "robots_policy",
        "respect_allow_disallow": True,
        "respect_crawl_delay": True,
        "respect_request_rate": True,
    }

    assert DEFAULT_FRONTIER_STRATEGY.robots_policy == expected
    assert DEFAULT_FRONTIER_STRATEGY.to_policy_snapshot()["robots_policy"] == expected
    assert DEFAULT_FRONTIER_STRATEGY.to_audit_json()["robots_policy"] == expected


def test_frontier_strategy_descriptor_includes_rendering_policy_for_audit() -> None:
    expected = {
        "source": "path_heuristics.should_render",
        "browser_capture_mode": "conditional",
        "browser_engine": "playwright",
        "archive_proxy": "not_configured",
    }

    assert DEFAULT_FRONTIER_STRATEGY.rendering_policy == expected
    assert DEFAULT_FRONTIER_STRATEGY.to_policy_snapshot()["rendering_policy"] == expected
    assert DEFAULT_FRONTIER_STRATEGY.to_audit_json()["rendering_policy"] == expected


def test_frontier_strategy_descriptor_includes_evaluation_policy_for_audit() -> None:
    expected = {
        "source": "historical_frontier_attempts",
        "comparison_mode": "shadow-replay",
        "baseline_strategy_version": "single-topic-best-first-v1",
        "lookback_attempts": 500,
        "minimum_labeled_outcomes": 25,
        "metrics": [
            "topic_hit_rate",
            "capture_success_rate",
            "mean_selected_priority",
            "host_budget_block_rate",
            "duplicate_suppression_rate",
            "discovery_hit_rate",
            "mean_discovered_url_count",
            "saved_information_hit_rate",
            "mean_saved_record_count",
            "mean_structured_field_count",
            "saved_identity_evidence_hit_rate",
            "mean_saved_identity_digest_count",
            "search_index_hit_rate",
            "mean_search_index_document_count",
            "readable_search_index_hit_rate",
            "mean_readable_search_index_document_count",
            "low_noise_search_index_hit_rate",
            "mean_low_noise_search_index_document_count",
        ],
        "auto_activation": False,
    }

    assert DEFAULT_FRONTIER_STRATEGY.evaluation_policy == expected
    assert DEFAULT_FRONTIER_STRATEGY.to_policy_snapshot()["evaluation_policy"] == expected
    assert DEFAULT_FRONTIER_STRATEGY.to_audit_json()["evaluation_policy"] == expected


def test_frontier_strategy_descriptor_includes_queue_policy_for_audit() -> None:
    expected = {
        "source": "runtime_projection",
        "queue_model": "projection",
        "ordering": "priority",
        "dedupe_scope": "canonical_url",
        "max_retries": 3,
        "session_pool": "not_configured",
    }

    assert DEFAULT_FRONTIER_STRATEGY.queue_policy == expected
    assert DEFAULT_FRONTIER_STRATEGY.to_policy_snapshot()["queue_policy"] == expected
    assert DEFAULT_FRONTIER_STRATEGY.to_audit_json()["queue_policy"] == expected


def test_frontier_strategy_descriptor_includes_audit_policy_for_storage_bounds() -> None:
    expected = {
        "source": "frontier_attempts.result_json.frontier_decision_audit",
        "candidate_snapshot_profile": "compact-frontier-candidate-snapshot-v1",
        "candidate_snapshot_limit": 25,
        "candidate_snapshot_max_limit": 100,
        "decision_audit_retention_days": 30,
    }

    assert DEFAULT_FRONTIER_STRATEGY.audit_policy == expected
    assert DEFAULT_FRONTIER_STRATEGY.to_policy_snapshot()["audit_policy"] == expected
    assert DEFAULT_FRONTIER_STRATEGY.to_audit_json()["audit_policy"] == expected


def test_frontier_strategy_descriptor_accepts_hard_focus_policy_from_json() -> None:
    descriptor = frontier_strategy_descriptor_from_json(
        name="single-topic-best-first",
        version="single-topic-best-first-v2",
        descriptor_json={
            "focus_policy": {
                "mode": "hard-focus",
                "irrelevant_page_outlink_policy": "discard",
            }
        },
    )

    assert descriptor.focus_policy == {
        "mode": "hard-focus",
        "irrelevant_page_outlink_policy": "discard",
    }


def test_frontier_strategy_descriptor_accepts_refetch_policy_from_json() -> None:
    descriptor = frontier_strategy_descriptor_from_json(
        name="single-topic-best-first",
        version="single-topic-best-first-v2",
        descriptor_json={
            "refetch_policy": {
                "source": "sitemap.changefreq",
                "rapid_revisit_seconds": 1800,
                "normal_revisit_seconds": 86400,
            }
        },
    )

    assert descriptor.refetch_policy == {
        "source": "sitemap.changefreq",
        "rapid_revisit_seconds": 1800,
        "normal_revisit_seconds": 86400,
        "slow_revisit_seconds": 2592000,
        "rare_revisit_seconds": 7776000,
    }


def test_frontier_strategy_descriptor_accepts_robots_policy_from_json() -> None:
    descriptor = frontier_strategy_descriptor_from_json(
        name="single-topic-best-first",
        version="single-topic-best-first-v2",
        descriptor_json={
            "robots_policy": {
                "source": "robots_policy.crawl_delay",
                "respect_crawl_delay": False,
            }
        },
    )

    assert descriptor.robots_policy == {
        "source": "robots_policy.crawl_delay",
        "respect_allow_disallow": True,
        "respect_crawl_delay": False,
        "respect_request_rate": True,
    }


def test_frontier_strategy_descriptor_accepts_rendering_policy_from_json() -> None:
    descriptor = frontier_strategy_descriptor_from_json(
        name="single-topic-best-first",
        version="single-topic-best-first-v2",
        descriptor_json={
            "rendering_policy": {
                "source": "operator.browser_capture",
                "browser_capture_mode": "always",
                "archive_proxy": "warcprox",
            }
        },
    )

    assert descriptor.rendering_policy == {
        "source": "operator.browser_capture",
        "browser_capture_mode": "always",
        "browser_engine": "playwright",
        "archive_proxy": "warcprox",
    }


def test_frontier_strategy_descriptor_accepts_evaluation_policy_from_json() -> None:
    descriptor = frontier_strategy_descriptor_from_json(
        name="single-topic-best-first",
        version="single-topic-best-first-v2",
        descriptor_json={
            "evaluation_policy": {
                "source": "frontier_attempts.result_json.frontier_decision_audit",
                "comparison_mode": "offline-scorecard",
                "baseline_strategy_version": "single-topic-best-first-v1",
                "lookback_attempts": 1000,
                "minimum_labeled_outcomes": 50,
                "metrics": ["topic_hit_rate", "capture_success_rate", "discovery_hit_rate"],
                "auto_activation": True,
            }
        },
    )

    assert descriptor.evaluation_policy == {
        "source": "frontier_attempts.result_json.frontier_decision_audit",
        "comparison_mode": "offline-scorecard",
        "baseline_strategy_version": "single-topic-best-first-v1",
        "lookback_attempts": 1000,
        "minimum_labeled_outcomes": 50,
        "metrics": ["topic_hit_rate", "capture_success_rate", "discovery_hit_rate"],
        "auto_activation": True,
    }


def test_frontier_strategy_descriptor_accepts_queue_policy_from_json() -> None:
    descriptor = frontier_strategy_descriptor_from_json(
        name="single-topic-best-first",
        version="single-topic-best-first-v2",
        descriptor_json={
            "queue_policy": {
                "source": "crawlee.request_queue",
                "queue_model": "durable_request_queue",
                "ordering": "fifo",
                "dedupe_scope": "canonical_url",
                "max_retries": 5,
                "session_pool": "domain_scoped",
            }
        },
    )

    assert descriptor.queue_policy == {
        "source": "crawlee.request_queue",
        "queue_model": "durable_request_queue",
        "ordering": "fifo",
        "dedupe_scope": "canonical_url",
        "max_retries": 5,
        "session_pool": "domain_scoped",
    }


def test_frontier_strategy_descriptor_accepts_audit_policy_from_json() -> None:
    descriptor = frontier_strategy_descriptor_from_json(
        name="single-topic-best-first",
        version="single-topic-best-first-v2",
        descriptor_json={
            "audit_policy": {
                "source": "operator.compact-audit",
                "candidate_snapshot_limit": 10,
                "candidate_snapshot_max_limit": 50,
                "decision_audit_retention_days": 7,
            }
        },
    )

    assert descriptor.audit_policy == {
        "source": "operator.compact-audit",
        "candidate_snapshot_profile": "compact-frontier-candidate-snapshot-v1",
        "candidate_snapshot_limit": 10,
        "candidate_snapshot_max_limit": 50,
        "decision_audit_retention_days": 7,
    }


@pytest.mark.parametrize(
    "ranking_factors",
    [
        [],
        "topic_score",
        ["topic_score", ""],
        ["topic_score", "unknown_factor"],
        ["topic_score", "topic_score"],
    ],
)
def test_frontier_strategy_descriptor_rejects_invalid_ranking_factors(ranking_factors) -> None:
    with pytest.raises(ValueError, match="invalid frontier strategy descriptor"):
        validate_frontier_strategy_descriptor_json({"ranking_factors": ranking_factors})


@pytest.mark.parametrize(
    "focus_policy",
    [
        [],
        {"mode": "strict-focus", "irrelevant_page_outlink_policy": "discard"},
        {"mode": "hard-focus", "irrelevant_page_outlink_policy": "score"},
        {"mode": "soft-focus", "irrelevant_page_outlink_policy": "discard"},
    ],
)
def test_frontier_strategy_descriptor_rejects_invalid_focus_policy(focus_policy) -> None:
    with pytest.raises(ValueError, match="invalid frontier strategy descriptor"):
        validate_frontier_strategy_descriptor_json({"focus_policy": focus_policy})


@pytest.mark.parametrize(
    "refetch_policy",
    [
        [],
        {"source": ""},
        {"unexpected": 10},
        {"rapid_revisit_seconds": 0},
        {"normal_revisit_seconds": -1},
        {"slow_revisit_seconds": "soon"},
        {"rare_revisit_seconds": True},
    ],
)
def test_frontier_strategy_descriptor_rejects_invalid_refetch_policy(refetch_policy) -> None:
    with pytest.raises(ValueError, match="invalid frontier strategy descriptor"):
        validate_frontier_strategy_descriptor_json({"refetch_policy": refetch_policy})


@pytest.mark.parametrize(
    "robots_policy",
    [
        [],
        {"source": ""},
        {"unexpected": True},
        {"respect_allow_disallow": False},
        {"respect_crawl_delay": "yes"},
        {"respect_request_rate": 1},
    ],
)
def test_frontier_strategy_descriptor_rejects_invalid_robots_policy(robots_policy) -> None:
    with pytest.raises(ValueError, match="invalid frontier strategy descriptor"):
        validate_frontier_strategy_descriptor_json({"robots_policy": robots_policy})


@pytest.mark.parametrize(
    "rendering_policy",
    [
        [],
        {"source": ""},
        {"unexpected": "value"},
        {"browser_capture_mode": "sometimes"},
        {"browser_engine": "selenium"},
        {"archive_proxy": "mitmproxy"},
    ],
)
def test_frontier_strategy_descriptor_rejects_invalid_rendering_policy(rendering_policy) -> None:
    with pytest.raises(ValueError, match="invalid frontier strategy descriptor"):
        validate_frontier_strategy_descriptor_json({"rendering_policy": rendering_policy})


@pytest.mark.parametrize(
    "evaluation_policy",
    [
        [],
        {"source": ""},
        {"unexpected": "value"},
        {"comparison_mode": "live-switch"},
        {"baseline_strategy_version": ""},
        {"lookback_attempts": 0},
        {"minimum_labeled_outcomes": -1},
        {"metrics": []},
        {"metrics": ["unknown_metric"]},
        {"auto_activation": "yes"},
    ],
)
def test_frontier_strategy_descriptor_rejects_invalid_evaluation_policy(evaluation_policy) -> None:
    with pytest.raises(ValueError, match="invalid frontier strategy descriptor"):
        validate_frontier_strategy_descriptor_json({"evaluation_policy": evaluation_policy})


@pytest.mark.parametrize(
    "queue_policy",
    [
        [],
        {"source": ""},
        {"unexpected": "value"},
        {"queue_model": "memory_only"},
        {"ordering": "random"},
        {"dedupe_scope": "raw_url"},
        {"max_retries": 0},
        {"max_retries": True},
        {"session_pool": "global"},
    ],
)
def test_frontier_strategy_descriptor_rejects_invalid_queue_policy(queue_policy) -> None:
    with pytest.raises(ValueError, match="invalid frontier strategy descriptor"):
        validate_frontier_strategy_descriptor_json({"queue_policy": queue_policy})


@pytest.mark.parametrize(
    "audit_policy",
    [
        [],
        {"source": ""},
        {"unexpected": "value"},
        {"candidate_snapshot_profile": "verbose"},
        {"candidate_snapshot_limit": 0},
        {"candidate_snapshot_limit": True},
        {"candidate_snapshot_max_limit": 0},
        {"candidate_snapshot_max_limit": "100"},
        {"decision_audit_retention_days": -1},
        {"decision_audit_retention_days": False},
    ],
)
def test_frontier_strategy_descriptor_rejects_invalid_audit_policy(audit_policy) -> None:
    with pytest.raises(ValueError, match="invalid frontier strategy descriptor"):
        validate_frontier_strategy_descriptor_json({"audit_policy": audit_policy})
