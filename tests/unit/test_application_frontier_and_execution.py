from types import SimpleNamespace
from unittest.mock import MagicMock
from pathlib import Path

import pytest

from webarchiver.application.frontier import FrontierRunner
from webarchiver.application.frontier_decision_audit import serialize_decision_item
from webarchiver.application.script_execution import ScriptExecutionService
from webarchiver.db.models import Artifact, ContentTypeCode, RequestBody, RequestMethodCode


def test_application_script_execution_service_supports_dependency_injection() -> None:
    db = MagicMock()
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = SimpleNamespace(
        id=7, apex_hostname="example.com", route_script_id=42
    )
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = SimpleNamespace(
        id=42,
        script_path="/tmp/package-root/site_packages/42/capture.py",
    )
    db.query.side_effect = [apex_query, script_query]

    service = ScriptExecutionService(
        extract_apex_domain_fn=lambda url: "example.com",
        load_script_module_fn=MagicMock(return_value=SimpleNamespace(route_url=lambda url: "capture.py")),
        get_script_root_fn=lambda: Path("/tmp/package-root"),
    )
    expected = object()
    service.execute_with_script = MagicMock(return_value=expected)

    result = service.execute_url(db, "https://example.com/a")

    assert result is expected
    service.execute_with_script.assert_called_once_with(
        db,
        url="https://example.com/a",
        script_id=42,
        script_path="/tmp/package-root/site_packages/42/capture.py",
    )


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


def test_frontier_decision_item_serializes_compact_topic_metadata() -> None:
    item = SimpleNamespace(
        frontier_id=4,
        url=SimpleNamespace(
            id=42,
            original_url="https://example.com/topic/raw-url-not-copied",
            state="queued",
            consecutive_failures=0,
        ),
        hints=SimpleNamespace(priority_hint=75, reason_tags=("topic",), should_render_hint=False, suppression_hint=None),
        status="queued",
        eligible_by_domain=True,
        topic_hit_score=62,
        topic_uncertainty_score=38,
        scorer_version="topic-rule",
        canonical_key=None,
        duplicate_of_frontier_id=None,
    )

    payload = serialize_decision_item(item)

    assert payload["url"] == "https://example.com/topic/raw-url-not-copied"
    assert payload["topic_hit_score"] == 62
    assert payload["consecutive_failures"] == 0
    assert payload["scorer_version"] == "topic-rule"
    assert "duplicate_of_frontier_id" not in payload


def test_frontier_restore_carries_exact_idempotency_key_and_retry_policy() -> None:
    frontier_url = SimpleNamespace(
        id=9,
        original_url="https://example.com/commit",
        method_code=2,
        request_body_id=5,
        request_retry_safe=True,
        idempotency_key="operation-123",
    )
    request_body = SimpleNamespace(
        id=5,
        artifact_id=7,
        request_content_type_code=8,
    )
    artifact = SimpleNamespace(id=7, storage_path="artifact-pack://1/0/2")
    method = SimpleNamespace(name="post")
    content_type = SimpleNamespace(name="application/json")

    url_query = MagicMock()
    url_query.filter.return_value.one_or_none.return_value = frontier_url
    artifact_query = MagicMock()
    artifact_query.filter.return_value.one_or_none.return_value = artifact
    db = MagicMock()
    db.query.side_effect = [url_query, artifact_query]

    def get(model, identity):
        return {
            (RequestMethodCode, 2): method,
            (RequestBody, 5): request_body,
            (ContentTypeCode, 8): content_type,
        }.get((model, identity))

    db.get.side_effect = get
    service = ScriptExecutionService(
        artifact_storage_factory=lambda: SimpleNamespace(
            get_bytes=lambda path: b"{}",
        )
    )

    restored = service._restore_frontier_request_identity(
        db,
        url="https://example.com/commit",
        url_id=9,
        capture_kwargs={"headers": {"X-Trace": "trace-1"}},
    )

    assert restored == {
        "headers": {
            "X-Trace": "trace-1",
            "Idempotency-Key": "operation-123",
        },
        "request_method": "post",
        "request_body": b"{}",
        "request_content_type": "application/json",
        "retry_safe": True,
        "idempotency_key": "operation-123",
    }


def test_frontier_restore_rejects_different_idempotency_key() -> None:
    frontier_url = SimpleNamespace(
        id=9,
        original_url="https://example.com/commit",
        method_code=2,
        request_body_id=5,
        request_retry_safe=True,
        idempotency_key="operation-123",
    )
    request_body = SimpleNamespace(
        id=5,
        artifact_id=7,
        request_content_type_code=8,
    )
    artifact = SimpleNamespace(id=7, storage_path="artifact-pack://1/0/2")
    url_query = MagicMock()
    url_query.filter.return_value.one_or_none.return_value = frontier_url
    artifact_query = MagicMock()
    artifact_query.filter.return_value.one_or_none.return_value = artifact
    db = MagicMock()
    db.query.side_effect = [url_query, artifact_query]
    db.get.side_effect = lambda model, identity: {
        (RequestMethodCode, 2): SimpleNamespace(name="post"),
        (RequestBody, 5): request_body,
        (ContentTypeCode, 8): SimpleNamespace(name="application/json"),
    }.get((model, identity))
    service = ScriptExecutionService(
        artifact_storage_factory=lambda: SimpleNamespace(
            get_bytes=lambda path: b"{}",
        )
    )

    with pytest.raises(ValueError, match="Idempotency-Key conflicts"):
        service._restore_frontier_request_identity(
            db,
            url="https://example.com/commit",
            url_id=9,
            capture_kwargs={
                "headers": {"idempotency-key": "operation-other"},
            },
        )
