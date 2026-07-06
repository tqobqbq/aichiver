from webarchiver.scheduler.frontier_strategy import DEFAULT_FRONTIER_STRATEGY


def test_default_frontier_strategy_is_the_runtime_policy_source() -> None:
    assert DEFAULT_FRONTIER_STRATEGY.name == "single-topic-best-first"
    assert DEFAULT_FRONTIER_STRATEGY.version == "single-topic-best-first-v2"
    assert DEFAULT_FRONTIER_STRATEGY.ranking_factors == (
        "domain_eligibility",
        "suppression",
        "topic_score",
        "uncertainty",
        "path_priority",
        "render_hint",
    )


def test_default_frontier_strategy_audit_has_no_durable_version_table_dependency() -> None:
    audit = DEFAULT_FRONTIER_STRATEGY.to_audit_json()

    assert audit["queue_policy"]["source"] == "runtime_projection"
    assert audit["queue_policy"]["queue_model"] == "projection"
    assert audit["queue_policy"]["fast_lane"] == "process_local_fast_feedback"
    assert "strategy_version_id" not in audit


def test_default_frontier_strategy_snapshot_copies_mutable_policy_lists() -> None:
    snapshot = DEFAULT_FRONTIER_STRATEGY.to_policy_snapshot()
    snapshot["ranking_factors"].append("local_test_mutation")
    snapshot["queue_policy"]["fast_lane"] = "local_test_mutation"

    assert "local_test_mutation" not in DEFAULT_FRONTIER_STRATEGY.ranking_factors
    assert DEFAULT_FRONTIER_STRATEGY.queue_policy["fast_lane"] == "process_local_fast_feedback"
