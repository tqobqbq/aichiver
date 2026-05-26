from types import SimpleNamespace
from unittest.mock import MagicMock
from pathlib import Path

from webarchiver.application.frontier import FrontierRunner
from webarchiver.application.script_execution import ScriptExecutionService, TrialCapturedResult


def test_application_script_execution_service_supports_dependency_injection() -> None:
    db = MagicMock()
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = SimpleNamespace(id=7, apex_hostname="example.com")
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = SimpleNamespace(id=42, script_path="/tmp/package/capture.py")
    db.query.side_effect = [apex_query, script_query]

    registry = MagicMock()
    registry.resolve.return_value = SimpleNamespace(package_id=5, folder_id=10, status="active")
    route_package_service = MagicMock()
    trial_staging = MagicMock()
    load_script_module_fn = MagicMock(return_value=SimpleNamespace(route_url=lambda url: "/tmp/package/capture.py"))

    service = ScriptExecutionService(
        route_package_service=route_package_service,
        trial_staging=trial_staging,
        registry_getter=lambda: registry,
        extract_apex_domain_fn=lambda url: "example.com",
        load_script_module_fn=load_script_module_fn,
        get_script_root_fn=lambda: Path("/tmp/package-root"),
    )
    expected = object()
    service.execute_with_script = MagicMock(return_value=expected)

    result = service.execute_url(db, "https://example.com/a")

    assert result is expected
    registry.resolve.assert_called_once_with(7)
    load_script_module_fn.assert_called_once()
    service.execute_with_script.assert_called_once_with(db, url="https://example.com/a", script_id=42)
    route_package_service.claim_trial_execution.assert_not_called()
    trial_staging.execution_context.assert_not_called()


def test_application_frontier_runner_supports_dependency_injection() -> None:
    db = MagicMock()
    apex = SimpleNamespace(id=1, apex_hostname="example.com", cooldown_until=None, success_count=0, failure_count=0, crawl_count=0)
    full = SimpleNamespace(id=1, apex_domain_id=1, subdomain=None)
    url = SimpleNamespace(
        id=1,
        original_url="https://example.com/a",
        last_attempted_at=None,
        last_success_at=None,
        last_capture_id=None,
        last_http_status=None,
        last_error_kind=None,
        consecutive_failures=0,
    )
    query = MagicMock()
    query.join.return_value = query
    query.outerjoin.return_value = query
    query.filter.return_value = query
    query.order_by.return_value = query
    query.limit.return_value = query
    query.all.return_value = [(url, full, apex)]
    db.query.return_value = query

    script_execution = MagicMock()
    script_execution.execute_url.return_value = TrialCapturedResult(package_id=5, trial_run_id=9)
    evaluate_path_heuristics_fn = MagicMock(
        return_value=SimpleNamespace(
            priority_hint=50,
            should_render_hint=False,
            suppression_hint=None,
            reason_tags=("content",),
        )
    )
    record_domain_failure_fn = MagicMock()
    record_domain_success_fn = MagicMock()

    runner = FrontierRunner(
        script_execution=script_execution,
        evaluate_path_heuristics_fn=evaluate_path_heuristics_fn,
        record_domain_failure_fn=record_domain_failure_fn,
        record_domain_success_fn=record_domain_success_fn,
        is_retry_candidate_fn=lambda latest_state: False,
        is_revisit_candidate_fn=lambda latest_state: False,
        allow_runtime_projection_fallback=True,
    )
    runner.run_next_from_frontier_ready_queue = MagicMock(return_value=None)
    runner.sync_frontier_ready_queue = MagicMock(return_value={"synced_count": 0})

    result = runner.run_next(db)

    assert result == {
        "status": "trial_captured",
        "package_id": 5,
        "trial_run_id": 9,
        "default_run_next_source": "runtime_projection_fallback",
    }
    assert runner.run_next_from_frontier_ready_queue.call_count == 2
    runner.sync_frontier_ready_queue.assert_called_once_with(db, limit=100)
    evaluate_path_heuristics_fn.assert_called_once()
    script_execution.execute_url.assert_called_once_with(db, url="https://example.com/a", url_id=1)
    record_domain_failure_fn.assert_not_called()
    record_domain_success_fn.assert_not_called()


def test_frontier_decision_item_includes_precomputed_graph_feature_audit_without_raw_urls() -> None:
    runner = FrontierRunner(
        script_execution=MagicMock(),
        evaluate_path_heuristics_fn=MagicMock(),
        record_domain_failure_fn=MagicMock(),
        record_domain_success_fn=MagicMock(),
        is_retry_candidate_fn=lambda latest_state: False,
        is_revisit_candidate_fn=lambda latest_state: False,
    )
    item = SimpleNamespace(
        frontier_id=4,
        url=SimpleNamespace(id=42, original_url="https://example.com/topic/raw-url-not-copied"),
        hints=SimpleNamespace(
            priority_hint=75,
            reason_tags=("topic",),
            should_render_hint=False,
            suppression_hint=None,
        ),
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

    payload = runner._serialize_decision_item(item)

    assert payload["graph_feature_audit_summary"] == {
        "profile": "graphx-inspired-frontier-graph-feature-audit-summary-v1",
        "source": "precomputed_topic_graph_features",
        "graph_feature_version": "topic-graph-feature-snapshot-2026-05-21",
        "target_url_id": 42,
        "in_degree": 6,
        "observation_count": 30,
        "max_topic_score": 88,
        "bonus": 10,
        "cap": 12,
        "matched_graph_signal": True,
        "raw_url_persisted": False,
        "limitations": ["precomputed_feature_only", "no_live_graph_traversal", "raw_url_not_returned"],
    }
    assert "raw-url-not-copied" not in repr(payload["graph_feature_audit_summary"])
