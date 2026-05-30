from webarchiver.scheduler.frontier_strategy import DEFAULT_FRONTIER_STRATEGY


def test_default_frontier_strategy_is_the_runtime_policy_source() -> None:
    assert DEFAULT_FRONTIER_STRATEGY.name == "single-topic-best-first"
    assert DEFAULT_FRONTIER_STRATEGY.version == "single-topic-best-first-v1"
    assert DEFAULT_FRONTIER_STRATEGY.ranking_factors == (
        "domain_eligibility",
        "suppression",
        "topic_score",
        "branch_yield_adjustment",
        "uncertainty",
        "path_priority",
        "render_hint",
    )


def test_default_frontier_strategy_audit_has_no_durable_version_table_dependency() -> None:
    audit = DEFAULT_FRONTIER_STRATEGY.to_audit_json()

    assert audit["queue_policy"]["source"] == "runtime_projection"
    assert audit["queue_policy"]["queue_model"] == "projection"
    assert audit["audit_policy"]["source"] == "frontier_attempts.result_json.frontier_decision_audit"
    assert "strategy_version_id" not in audit


def test_default_frontier_strategy_snapshot_copies_mutable_policy_lists() -> None:
    snapshot = DEFAULT_FRONTIER_STRATEGY.to_policy_snapshot()
    snapshot["evaluation_policy"]["metrics"].append("local_test_mutation")

    assert "local_test_mutation" not in DEFAULT_FRONTIER_STRATEGY.evaluation_policy["metrics"]
