from unittest.mock import ANY, MagicMock, patch

from fastapi.testclient import TestClient

from webarchiver.api.app import create_app
from webarchiver.application.archive_service import ArchiveService
from webarchiver.application.script_execution_types import TrialCapturedResult
from webarchiver.api.routes_captures import (
    capture_debug_package,
    capture_dependency_index,
    capture_manifest,
    capture_revisit_candidate_profile_route,
    execute_capture,
    get_capture,
    list_captures,
    render_capture,
)

def test_revisit_candidate_profile_route_returns_compact_capture_profile() -> None:
    db = MagicMock()
    expected = {"profile": "capture-payload-reuse-candidate-profile-v1"}

    with patch("webarchiver.api.routes_captures.capture_revisit_candidate_profile", return_value=expected) as mock_profile:
        result = capture_revisit_candidate_profile_route("get", 7, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, capture_kind="get", capture_id=7, limit=5)


def test_revisit_candidate_profile_route_forwards_limit() -> None:
    db = MagicMock()
    expected = {"profile": "capture-payload-reuse-candidate-profile-v1"}

    with patch("webarchiver.api.routes_captures.capture_revisit_candidate_profile", return_value=expected) as mock_profile:
        result = capture_revisit_candidate_profile_route("get", 7, limit=11, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, capture_kind="get", capture_id=7, limit=11)


def test_revisit_candidate_profile_route_returns_400_for_invalid_limit() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_captures.capture_revisit_candidate_profile",
        side_effect=ValueError("limit must be >= 1"),
    ):
        try:
            capture_revisit_candidate_profile_route("get", 7, limit=0, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == {
                "status": "error",
                "error_kind": "validation_error",
                "reason": "invalid_revisit_profile_request",
                "next_action": "fix_request",
            }
        else:
            raise AssertionError("expected 400")


def test_revisit_candidate_profile_route_returns_404_when_capture_is_missing() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_captures.capture_revisit_candidate_profile", return_value=None):
        try:
            capture_revisit_candidate_profile_route("get", 404, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
        else:
            raise AssertionError("expected 404")


def test_list_captures_returns_items() -> None:
    get_item = type(
        "GetCaptureRow",
        (),
        {
            "id": 1,
            "final_url": "https://example.com/get",
            "http_status": 200,
            "finished_at": None,
            "script_id": 7,
            "artifact_id": 5,
            "artifact_processor_script_id": 0,
            "content_type_code": 10,
        },
    )()
    post_item = type(
        "PostCaptureRow",
        (),
        {
            "id": 2,
            "final_url": "https://example.com/post",
            "http_status": 201,
            "finished_at": None,
            "script_id": 8,
            "request_body_id": 4,
            "response_artifact_id": 9,
            "artifact_processor_script_id": 0,
            "content_type_code": 11,
        },
    )()
    request_body = type(
        "RequestBodyRow",
        (),
        {"id": 4, "artifact_id": 6, "request_content_type_code": 13},
    )()
    db = MagicMock()
    db.query.return_value.filter.return_value.order_by.return_value.limit.return_value.all.side_effect = [[get_item], [post_item]]
    db.get.return_value = request_body

    result = list_captures(db=db)

    assert result["items"] == [
        {
            "id": 1,
            "kind": "get",
            "final_url": "https://example.com/get",
            "http_status": 200,
            "captured_at": None,
            "script_id": 7,
            "artifact_id": 5,
            "artifact_processor_script_id": 0,
            "content_type_code": 10,
        },
        {
            "id": 2,
            "kind": "post",
            "final_url": "https://example.com/post",
            "http_status": 201,
            "captured_at": None,
            "script_id": 8,
            "request_body_id": 4,
            "request_artifact_id": 6,
            "request_content_type_code": 13,
            "response_artifact_id": 9,
            "artifact_processor_script_id": 0,
            "content_type_code": 11,
        },
    ]


def test_execute_capture_calls_service() -> None:
    db = MagicMock()
    expected = {"capture_id": 9}

    with patch("webarchiver.api.routes_captures.service.capture_url", return_value=expected) as mock_capture:
        result = execute_capture({"url": "https://example.com"}, db=db)

    assert result == expected
    mock_capture.assert_called_once_with(db, url="https://example.com", proxy_url=None)


def test_execute_capture_passes_one_off_proxy_url() -> None:
    db = MagicMock()
    expected = {"capture_id": 9}

    with patch("webarchiver.api.routes_captures.service.capture_url", return_value=expected) as mock_capture:
        result = execute_capture({"url": "https://example.com", "proxy_url": " http://proxy.local:8080 "}, db=db)

    assert result == expected
    mock_capture.assert_called_once_with(db, url="https://example.com", proxy_url="http://proxy.local:8080")


def test_execute_capture_accepts_null_proxy_url_from_ui() -> None:
    client = TestClient(create_app())
    expected = {"capture_id": 9}

    with patch("webarchiver.api.routes_captures.service.capture_url", return_value=expected) as mock_capture:
        response = client.post("/api/captures/execute", json={"url": "https://example.com", "proxy_url": None})

    assert response.status_code == 200
    assert response.json() == expected
    mock_capture.assert_called_once_with(ANY, url="https://example.com", proxy_url=None)


def test_execute_capture_passes_post_request_identity() -> None:
    db = MagicMock()
    expected = {"capture_id": 10, "capture_kind": "post"}

    with patch("webarchiver.api.routes_captures.service.capture_url", return_value=expected) as mock_capture:
        result = execute_capture(
            {
                "url": "https://example.com/form",
                "request_method": "POST",
                "request_body": "a=1",
                "request_content_type": "application/x-www-form-urlencoded",
                "retry_safe": True,
            },
            db=db,
        )

    assert result == expected
    mock_capture.assert_called_once_with(
        db,
        url="https://example.com/form",
        proxy_url=None,
        request_method="post",
        request_body="a=1",
        request_content_type="application/x-www-form-urlencoded",
        retry_safe=True,
    )


def test_execute_capture_real_service_chain_forwards_replay_policy() -> None:
    db = MagicMock()
    calls: list[dict[str, object]] = []

    class Execution:
        def execute_url(self, db, *, url, **kwargs):
            calls.append({"url": url, **kwargs})
            return TrialCapturedResult(package_id=3, trial_run_id=4)

    actual_service = ArchiveService(script_execution=Execution())
    with patch("webarchiver.api.routes_captures.service", actual_service):
        result = execute_capture(
            {
                "url": "https://example.com/form",
                "request_method": "post",
                "request_body": "{}",
                "request_content_type": "application/json",
                "retry_safe": True,
                "idempotency_key": "operation-123",
            },
            db=db,
        )

    assert result["status"] == "trial_captured"
    assert calls == [
        {
            "url": "https://example.com/form",
            "request_method": "post",
            "request_body": "{}",
            "request_content_type": "application/json",
            "retry_safe": True,
            "idempotency_key": "operation-123",
        }
    ]


def test_execute_capture_rejects_get_replay_policy_before_capture() -> None:
    client = TestClient(create_app())

    for replay_policy in (
        {"retry_safe": True},
        {"idempotency_key": "operation-123"},
    ):
        with patch("webarchiver.api.routes_captures.service.capture_url") as mock_capture:
            response = client.post(
                "/api/captures/execute",
                json={
                    "url": "https://example.com/form",
                    "request_method": "get",
                    **replay_policy,
                },
            )

        assert response.status_code == 400
        assert response.json()["detail"]["reason"] == "get_request_identity_conflict"
        mock_capture.assert_not_called()


def test_execute_capture_rejects_invalid_idempotency_key() -> None:
    client = TestClient(create_app())

    with patch("webarchiver.api.routes_captures.service.capture_url") as mock_capture:
        response = client.post(
            "/api/captures/execute",
            json={
                "url": "https://example.com/form",
                "request_method": "post",
                "idempotency_key": "bad\nkey",
            },
        )

    assert response.status_code == 400
    assert response.json()["detail"]["reason"] == "invalid_idempotency_key"
    mock_capture.assert_not_called()


def test_execute_capture_rejects_conflicting_method_aliases_before_capture() -> None:
    client = TestClient(create_app())

    with patch("webarchiver.api.routes_captures.service.capture_url") as mock_capture:
        response = client.post(
            "/api/captures/execute",
            json={
                "url": "https://example.com/form",
                "request_method": "get",
                "method": "post",
            },
        )

    assert response.status_code == 400
    assert response.json()["detail"]["reason"] == "conflicting_request_method"
    mock_capture.assert_not_called()


def test_execute_capture_rejects_get_body_or_content_type_before_capture() -> None:
    client = TestClient(create_app())

    for identity in (
        {"request_body": "a=1"},
        {"request_content_type": "application/json"},
    ):
        with patch("webarchiver.api.routes_captures.service.capture_url") as mock_capture:
            response = client.post(
                "/api/captures/execute",
                json={
                    "url": "https://example.com/form",
                    "request_method": "get",
                    **identity,
                },
            )

        assert response.status_code == 400
        assert response.json()["detail"]["reason"] == "get_request_identity_conflict"
        mock_capture.assert_not_called()


def test_execute_capture_rejects_non_boolean_retry_safe() -> None:
    client = TestClient(create_app())

    with patch("webarchiver.api.routes_captures.service.capture_url") as mock_capture:
        response = client.post(
            "/api/captures/execute",
            json={
                "url": "https://example.com/form",
                "request_method": "post",
                "retry_safe": "yes",
            },
        )

    assert response.status_code == 400
    assert response.json()["detail"]["reason"] == "invalid_retry_safe"
    mock_capture.assert_not_called()


def test_execute_capture_rejects_non_scalar_request_body() -> None:
    client = TestClient(create_app())

    response = client.post(
        "/api/captures/execute",
        json={
            "url": "https://example.com/form",
            "request_method": "post",
            "request_body": {"a": 1},
        },
    )

    assert response.status_code == 400
    assert response.json() == {
        "detail": {
            "status": "error",
            "error_kind": "validation_error",
            "reason": "invalid_request_body",
            "next_action": "fix_request",
        }
    }


def test_execute_capture_returns_structured_failure_for_missing_url() -> None:
    client = TestClient(create_app())

    response = client.post("/api/captures/execute", json={"url": ""})

    assert response.status_code == 400
    assert response.json() == {
        "detail": {
            "status": "error",
            "error_kind": "validation_error",
            "reason": "url_required",
            "next_action": "fix_request",
        }
    }


def test_get_capture_returns_payload() -> None:
    capture = type(
        "GetCaptureRow",
        (),
        {
            "id": 7,
            "final_url": "https://example.com/get",
            "http_status": 200,
            "finished_at": None,
            "script_id": 3,
            "content_type_code": 12,
            "artifact_id": 99,
        },
    )()
    script = type("Script", (), {"script_path": "scripts/example.py"})()
    capture_query = MagicMock()
    capture_query.filter.return_value.one_or_none.return_value = capture
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script
    db = MagicMock()
    db.query.side_effect = [capture_query, script_query]

    result = get_capture("get", 7, db=db)

    assert result == {
        "id": 7,
        "kind": "get",
        "final_url": "https://example.com/get",
        "http_status": 200,
        "captured_at": None,
        "script_id": 3,
        "script_path": "scripts/example.py",
        "artifact_processor_script_id": 0,
        "used_session_reuse": False,
        "content_type_code": 12,
        "artifact_id": 99,
    }


def test_get_post_capture_returns_normalized_request_identity() -> None:
    capture = type(
        "PostCaptureRow",
        (),
        {
            "id": 8,
            "final_url": "https://example.com/post",
            "http_status": 201,
            "finished_at": None,
            "script_id": 4,
            "content_type_code": 14,
            "request_body_id": 5,
            "response_artifact_id": 101,
        },
    )()
    request_body = type(
        "RequestBodyRow",
        (),
        {"id": 5, "artifact_id": 100, "request_content_type_code": 13},
    )()
    script = type("Script", (), {"script_path": "scripts/post.py"})()
    capture_query = MagicMock()
    capture_query.filter.return_value.one_or_none.return_value = capture
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script
    db = MagicMock()
    db.query.side_effect = [capture_query, script_query]
    db.get.return_value = request_body

    result = get_capture("post", 8, db=db)

    assert result == {
        "id": 8,
        "kind": "post",
        "final_url": "https://example.com/post",
        "http_status": 201,
        "captured_at": None,
        "script_id": 4,
        "script_path": "scripts/post.py",
        "artifact_processor_script_id": 0,
        "used_session_reuse": False,
        "content_type_code": 14,
        "request_body_id": 5,
        "request_artifact_id": 100,
        "request_content_type_code": 13,
        "response_artifact_id": 101,
    }


def test_render_capture_calls_service() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_captures.service.render_capture", return_value="<html>ok</html>") as mock_render:
        result = render_capture("get", 7, db=db)

    assert result == "<html>ok</html>"
    mock_render.assert_called_once_with(db, capture_kind="get", capture_id=7)


def test_capture_manifest_returns_page_manifest() -> None:
    db = MagicMock()
    expected = {"capture": {"id": 7}, "artifacts": [], "replay": {"replay_ready": False}}

    with patch("webarchiver.api.routes_captures.build_capture_manifest", return_value=expected) as mock_manifest:
        result = capture_manifest("get", 7, db=db)

    assert result == expected
    mock_manifest.assert_called_once_with(db, capture_kind="get", capture_id=7)


def test_capture_dependency_index_returns_replay_interpretation_without_full_export_package() -> None:
    db = MagicMock()
    expected = {
        "capture": {"kind": "get", "id": 7},
        "dependency_indexes": [{"artifact_id": 99, "index": {"dependencies": []}}],
        "dependency_qa": {"status": "passed"},
    }

    with patch("webarchiver.api.routes_captures.build_capture_dependency_index", return_value=expected) as mock_index:
        result = capture_dependency_index("get", 7, db=db)

    assert result == expected
    mock_index.assert_called_once_with(db, capture_kind="get", capture_id=7)


def test_debug_capture_package_returns_internal_debug_package() -> None:
    db = MagicMock()
    expected = {
        "package_kind": "capture_debug_package",
        "scope": "internal_debug_only",
        "manifest": {"capture": {"id": 7}},
    }

    with patch("webarchiver.api.routes_captures.build_capture_debug_package", return_value=expected) as mock_package:
        result = capture_debug_package("get", 7, db=db)

    assert result == expected
    mock_package.assert_called_once_with(db, capture_kind="get", capture_id=7)


def test_capture_manifest_returns_404_for_missing_capture() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_captures.build_capture_manifest", return_value=None):
        try:
            capture_manifest("get", 404, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == {
                "status": "error",
                "error_kind": "not_found",
                "reason": "capture_not_found",
                "next_action": "fix_request",
            }
        else:
            raise AssertionError("expected 404")


def test_capture_dependency_index_returns_404_for_missing_capture() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_captures.build_capture_dependency_index", return_value=None):
        try:
            capture_dependency_index("get", 404, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == {
                "status": "error",
                "error_kind": "not_found",
                "reason": "capture_not_found",
                "next_action": "fix_request",
            }
        else:
            raise AssertionError("expected 404")
