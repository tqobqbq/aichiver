from types import SimpleNamespace
from unittest.mock import MagicMock
from pathlib import Path

from webarchiver.application.frontier import FrontierRunner
from webarchiver.application.frontier_decision_audit import serialize_decision_item
from webarchiver.application.script_execution import ScriptExecutionService


def test_application_script_execution_service_supports_dependency_injection() -> None:
    db = MagicMock()
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = SimpleNamespace(id=7, apex_hostname="example.com")
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = SimpleNamespace(id=42, script_path="/tmp/package/capture.py")
    db.query.side_effect = [apex_query, script_query]

    registry = MagicMock()
    registry.resolve.return_value = SimpleNamespace(package_id=5, folder_id=10, status="active")
    service = ScriptExecutionService(
        route_package_service=MagicMock(),
        trial_staging=MagicMock(),
        registry_getter=lambda: registry,
        extract_apex_domain_fn=lambda url: "example.com",
        load_script_module_fn=MagicMock(return_value=SimpleNamespace(route_url=lambda url: "/tmp/package/capture.py")),
        get_script_root_fn=lambda: Path("/tmp/package-root"),
    )
    expected = object()
    service.execute_with_script = MagicMock(return_value=expected)

    result = service.execute_url(db, "https://example.com/a")

    assert result is expected
    service.execute_with_script.assert_called_once_with(db, url="https://example.com/a", script_id=42)


def test_application_frontier_runner_accepts_current_dependency_injection() -> None:
    script_execution = MagicMock()
    evaluate_path_heuristics_fn = MagicMock(
        return_value=SimpleNamespace(
            path_class="content",
            priority_hint=50,
            should_render_hint=False,
            suppression_hint=None,
            reason_tags=("content",),
        )
    )

    runner = FrontierRunner(
        script_execution=script_execution,
        evaluate_path_heuristics_fn=evaluate_path_heuristics_fn,
        is_retry_candidate_fn=lambda latest_state: False,
        is_revisit_candidate_fn=lambda latest_state: False,
    )

    assert runner.script_execution is script_execution


def test_frontier_decision_item_includes_graph_feature_summary_without_raw_url() -> None:
    item = SimpleNamespace(
        frontier_id=4,
        url=SimpleNamespace(id=42, original_url="https://example.com/topic/raw-url-not-copied"),
        hints=SimpleNamespace(priority_hint=75, reason_tags=("topic",), should_render_hint=False, suppression_hint=None),
        status="queued",
        eligible_by_domain=True,
        next_eligible_at=None,
        attempt_count=0,
        topic_hit_score=62,
        topic_uncertainty_score=38,
        topic_breakdown={"anchor_match": 40, "graph_inlink_bonus": 10},
        branch_yield_adjustment=0,
        scorer_version="graph-aware",
        canonical_key=None,
        duplicate_of_frontier_id=None,
        frontier_state=SimpleNamespace(
            metadata_json={
                "topic_feature_log": {
                    "graph_feature_version": "topic-graph-feature-snapshot-2026-05-21",
                    "matched_signals": ["anchor_match", "graph_inlink_bonus"],
                    "graph_priority_adjustment": {
                        "profile": "graphx-inspired-topic-link-graph-priority-adjustment-v1",
                        "source": "precomputed_topic_graph_features",
                        "target_url_id": 42,
                        "in_degree": 6,
                        "observation_count": 30,
                        "max_topic_score": 88,
                        "bonus": 10,
                        "cap": 12,
                        "raw_url": "https://example.com/topic/raw-url-not-copied",
                        "raw_url_persisted": False,
                    },
                }
            }
        ),
    )

    payload = serialize_decision_item(item)

    assert payload["graph_feature_audit_summary"]["target_url_id"] == 42
    assert "raw-url-not-copied" not in str(payload["graph_feature_audit_summary"])
