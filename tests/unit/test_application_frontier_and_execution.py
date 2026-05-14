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
    )

    result = runner.run_next(db)

    assert result == {"status": "trial_captured", "package_id": 5, "trial_run_id": 9}
    evaluate_path_heuristics_fn.assert_called_once()
    script_execution.execute_url.assert_called_once_with(db, url="https://example.com/a", url_id=1)
    record_domain_failure_fn.assert_not_called()
    record_domain_success_fn.assert_not_called()
