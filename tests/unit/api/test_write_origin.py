from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from aichiver.api.app import create_app
from aichiver.api.deps import db_session
from aichiver.api.packages.dependencies import console_service
from aichiver.api.pagination import decode_cursor, encode_cursor
from aichiver.config import Settings


@pytest.fixture
def origin_app():
    return create_app(settings=Settings(
        _env_file=None,
        app_origin="https://console.example",
        replay_origin="https://replay.example",
        package_render_origin="https://packages.example",
    ))


@pytest.mark.parametrize("path", [
    "/api/frontier/1/retry",
    "/api/frontier/1/suppress",
    "/api/domains/1/blacklist",
    "/api/site-ai/jobs/1/cancel",
    "/api/site-ai/jobs/1/resume",
    "/api/topic-review/llm-labels/batch",
])
@pytest.mark.parametrize("origin", [None, "null", "https://elsewhere.example", "https://console.example/"])
def test_empty_write_requests_require_the_configured_app_origin(origin_app, path, origin):
    headers = {} if origin is None else {"Origin": origin}
    response = TestClient(origin_app).post(path, headers=headers)
    assert response.status_code == 403
    detail = "archive sandbox cannot access console routes" if origin == "null" else "request origin rejected"
    assert response.json() == {"detail": detail}


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_write_guard_covers_methods_outside_the_api_namespace(origin_app, method):
    calls = []

    @origin_app.api_route("/write-probe", methods=[method])
    def write_probe():
        calls.append(method)
        return {"ok": True}

    client = TestClient(origin_app)
    assert client.request(method, "/write-probe").status_code == 403
    assert calls == []
    response = client.request(method, "/write-probe", headers={"Origin": "https://console.example"})
    assert response.status_code == 200
    assert calls == [method]


def test_explicit_factory_settings_allow_canonical_origin_without_a_second_settings_read(origin_app, monkeypatch):
    def unexpected_settings_read():
        raise AssertionError("Origin policy must use create_app settings")

    monkeypatch.setattr("aichiver.api.app.get_settings", unexpected_settings_read)
    calls = []
    origin_app.state.resources = SimpleNamespace(
        package_runtime=SimpleNamespace(cancel=lambda run_id: calls.append(run_id) or True),
    )
    response = TestClient(origin_app).post(
        "/api/operator/scripts/run-1/cancel",
        json={}, headers={"Origin": "HTTPS://CONSOLE.EXAMPLE:443"},
    )
    assert response.status_code == 200
    assert calls == ["run-1"]


def test_operator_json_content_type_guard_is_independent_of_origin(origin_app):
    response = TestClient(origin_app).post(
        "/api/operator/scripts/run-1/cancel", content="{}",
        headers={"Origin": "https://console.example", "Content-Type": "text/plain"},
    )
    assert response.status_code == 415
    assert response.json() == {"detail": "operator request requires JSON"}


@pytest.mark.parametrize("origin", [None, "https://frp.example:18443"])
def test_frp_deployment_accepts_writes_without_a_fixed_host_or_origin(origin):
    app = create_app(settings=Settings(_env_file=None, enforce_write_origin=False))
    calls = []
    app.state.resources = SimpleNamespace(
        package_runtime=SimpleNamespace(cancel=lambda run_id: calls.append(run_id) or True),
    )
    headers = {} if origin is None else {"Origin": origin}
    client = TestClient(app, base_url="http://forwarded-host.example:8001")
    response = client.post("/api/operator/scripts/run-1/cancel", json={}, headers=headers)
    assert response.status_code == 200
    assert calls == ["run-1"]

    response = client.post("/api/operator/scripts/run-1/cancel", content="{}", headers=headers)
    assert response.status_code == 415
    assert calls == ["run-1"]


@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS"])
def test_safe_methods_do_not_require_origin(origin_app, method):
    response = TestClient(origin_app).request(method, "/health")
    assert response.status_code != 403


@pytest.mark.parametrize("origin", [None, "https://elsewhere.example"])
def test_render_forms_remain_exempt_from_the_app_write_guard(origin_app, origin):
    @origin_app.post("/render/origin-probe")
    def render_probe():
        return {"rendered": True}

    headers = {"Host": "replay.example"}
    if origin is not None:
        headers["Origin"] = origin
    response = TestClient(origin_app, base_url="https://replay.example").post(
        "/render/origin-probe", headers=headers,
    )
    assert response.status_code == 200
    assert response.json() == {"rendered": True}


@pytest.mark.parametrize("host", ["replay.example", "packages.example"])
def test_host_isolation_precedes_write_origin_validation(origin_app, host):
    response = TestClient(origin_app, base_url=f"https://{host}").post(
        "/api/frontier/1/retry", headers={"Origin": "https://console.example"},
    )
    assert response.status_code == 404
    assert response.json() == {"detail": "not found"}


def test_frontend_action_keeps_its_origin_error_detail(origin_app):
    response = TestClient(origin_app).post("/frontend/example/_rev/current/_action", json={})
    assert response.status_code == 403
    assert response.json() == {"detail": "frontend_action_origin_rejected"}
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("path,payload", [
    ("/api/site-ai/jobs", {"operation": "select", "apex_domain_id": 1, "target_package_id": 2}),
    ("/api/site-ai/jobs", {"operation": "repair", "apex_domain_id": 1}),
    ("/api/site-ai/jobs/1/review", {
        "action": "modify", "instruction": " \t\n ",
        "expected_review_epoch": 1, "expected_candidate_commit_oid": "a" * 40,
    }),
    ("/api/site-ai/jobs/1/review", {
        "action": "reject", "instruction": "unexpected",
        "expected_review_epoch": 1, "expected_candidate_commit_oid": "a" * 40,
    }),
])
def test_job_request_shape_errors_are_422_before_business_actions(origin_app, path, payload):
    origin_app.dependency_overrides[db_session] = lambda: object()
    origin_app.dependency_overrides[console_service] = lambda: object()
    response = TestClient(origin_app).post(
        path, json=payload, headers={"Origin": "https://console.example"},
    )
    assert response.status_code == 422
    assert response.json()["detail"][0]["type"] == "value_error"


@pytest.mark.parametrize("operation", ["decode", "encode"])
def test_cursor_errors_share_the_existing_http_envelope(origin_app, operation):
    @origin_app.post("/api/cursor-probe")
    def cursor_probe():
        if operation == "decode":
            return decode_cursor("invalid", "probe")
        return encode_cursor("probe", {"large": "x" * (64 * 1024)})

    response = TestClient(origin_app).post(
        "/api/cursor-probe", headers={"Origin": "https://console.example"},
    )
    assert response.status_code == 400
    assert response.json()["detail"] == {
        "status": "error", "error_kind": "validation_error",
        "reason": "invalid_cursor", "next_action": "fix_request",
        "message": (
            "The cursor is malformed. Reload the list from the first page."
            if operation == "decode" else "The cursor state is too large to encode."
        ),
    }
