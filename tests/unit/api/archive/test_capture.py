from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from site_package_sdk import CaptureRef, ProcessUrlResult
from aichiver.api.deps import db_session
from aichiver.api.archive.routes import router
from aichiver.capture_identity import pack_capture_id
from aichiver.crawl.processing import process_result


def _client(monkeypatch, result):
    calls = []
    session = MagicMock()

    def submit(db, **kwargs):
        calls.append(kwargs)
        return 42

    def capture(db, identity):
        assert identity == 42
        payload = result if isinstance(result, dict) else process_result(result)
        return {**payload, "request_id": identity, "url": calls[0]["url"]}

    app = FastAPI()
    app.include_router(router)
    app.state.resources = SimpleNamespace(
        coordinator=SimpleNamespace(accepting=True),
        capture_requests=SimpleNamespace(submit=submit, execute=capture),
    )
    app.dependency_overrides[db_session] = lambda: session
    return TestClient(app), calls, session


@pytest.mark.parametrize("method", ["get", "post"])
def test_manual_capture_runs_the_current_package_and_consumes_its_result(monkeypatch, method) -> None:
    reference = CaptureRef(method, pack_capture_id(100, 0, 1))
    client, calls, db = _client(monkeypatch, ProcessUrlResult.completed(reference))
    payload = {"url": "https://example.test/page", "method": method, "max_seconds": 17}
    if method == "post":
        payload.update(body="a=1", content_type="application/x-www-form-urlencoded")
    response = client.post("/api/archive/captures", json=payload)
    assert response.status_code == 201
    assert response.json()["capture_id"] == str(reference.id)
    assert calls[0] == {
        "url": payload["url"], "method": method.upper(),
        "body": b"a=1" if method == "post" else b"",
        "content_type": payload.get("content_type"),
        "proxy_url": None, "max_seconds": 17,
    }
    db.commit.assert_not_called()
    db.add.assert_not_called()


def test_package_can_decline_capture_with_request_identity(monkeypatch) -> None:
    client, calls, db = _client(monkeypatch, ProcessUrlResult.skipped("blacklist"))
    response = client.post("/api/archive/captures", json={"url": "https://example.test/"})
    assert response.json() == {"status": "skipped", "reason_code": "blacklist",
                               "url": "https://example.test/", "request_id": 42}
    assert len(calls) == 1
    db.commit.assert_not_called()


def test_get_body_is_rejected_before_a_package_call(monkeypatch) -> None:
    client, calls, _ = _client(monkeypatch, None)
    response = client.post("/api/archive/captures", json={"url": "https://example.test/", "body": "unexpected"})
    assert response.status_code == 400
    assert calls == []


def test_waiting_post_returns_202_with_request_identity(monkeypatch):
    client, calls, _ = _client(monkeypatch, {"status": "pending", "route_state": "waiting"})
    response = client.post("/api/archive/captures", json={
        "url": "https://example.test/submit", "method": "post", "body": "正文", "content_type": "text/plain",
    })
    assert response.status_code == 202
    assert response.json()["request_id"] == 42
    assert calls[0]["body"] == "正文".encode()


def test_handled_processing_failure_is_not_http_success(monkeypatch):
    client, _, _ = _client(monkeypatch, ProcessUrlResult.failed("content_decoding_error"))
    response = client.post("/api/archive/captures", json={"url": "https://example.test/"})
    assert response.status_code == 502
    assert response.json()["request_id"] == 42
    assert response.json()["error_kind"] == "content_decoding_error"
