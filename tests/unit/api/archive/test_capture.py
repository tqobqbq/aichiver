from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
import pytest

from site_package_sdk import CaptureRef, ProcessUrlResult
from aichiver.api.app import create_app
from aichiver.api.deps import db_session
from aichiver.capture_identity import pack_capture_id
from aichiver.config import get_settings
from aichiver.crawl.capture_requests import CaptureRequestRunner, request_status
from aichiver.crawl.processing import process_result
from aichiver.db.models import CaptureRequest
from aichiver.packages.contracts import (
    HostProcessingError, PackageCallFailed, PackageCallTimedOut,
    PackageCellCrashed, PackageContractError, PackageSettlementFailed,
)


def _client(monkeypatch, result):
    calls = []
    session = MagicMock()

    def submit(db, **kwargs):
        calls.append(kwargs)
        return 42

    def capture(db, identity):
        assert identity == 42
        if isinstance(result, Exception):
            raise result
        payload = result if isinstance(result, dict) else process_result(result)
        return {**payload, "request_id": identity, "url": calls[0]["url"]}

    app = create_app()
    app.state.resources = SimpleNamespace(
        coordinator=SimpleNamespace(accepting=True),
        capture_requests=SimpleNamespace(submit=submit, execute=capture),
    )
    app.dependency_overrides[db_session] = lambda: session
    return TestClient(app, headers={"Origin": get_settings().app_origin}), calls, session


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


@pytest.mark.parametrize("extra", [{"body": "unexpected"}, {"content_type": "text/plain"}])
def test_get_request_shape_is_validated_by_submit_before_a_package_call(monkeypatch, extra) -> None:
    client, calls, db = _client(monkeypatch, None)
    client.app.state.resources.capture_requests.submit = CaptureRequestRunner(MagicMock()).submit
    response = client.post("/api/archive/captures", json={"url": "https://example.test/", **extra})
    assert response.status_code == 400
    assert response.json()["detail"] == "GET capture cannot include a request body or Content-Type"
    assert calls == []
    db.add.assert_not_called()
    db.rollback.assert_called_once()


@pytest.mark.parametrize("body", ["a" * (1024 * 1024), "界" * 349525 + "x"], ids=["ascii", "utf8"])
def test_post_body_accepts_exactly_one_mib_of_utf8(monkeypatch, body):
    client, calls, _ = _client(monkeypatch, ProcessUrlResult.skipped("not_selected"))
    response = client.post("/api/archive/captures", json={
        "url": "https://example.test/submit", "method": "post", "body": body,
        "content_type": "text/plain",
    })
    assert response.status_code == 201
    assert len(calls) == 1
    assert len(calls[0]["body"]) == 1024 * 1024


@pytest.mark.parametrize("body", ["a" * (1024 * 1024 + 1), "界" * 349526], ids=["ascii", "utf8"])
def test_post_body_over_one_mib_is_413_before_submission(monkeypatch, body):
    client, calls, db = _client(monkeypatch, None)
    response = client.post("/api/archive/captures", json={
        "url": "https://example.test/submit", "method": "post", "body": body,
        "content_type": "text/plain",
    })
    assert response.status_code == 413
    assert response.json()["detail"] == "POST capture body must not exceed 1 MiB"
    assert calls == []
    db.add.assert_not_called()
    db.commit.assert_not_called()


@pytest.mark.parametrize("status", ["pending", "running"])
def test_active_post_returns_202_with_request_identity(monkeypatch, status):
    client, calls, _ = _client(monkeypatch, {"status": status})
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


@pytest.mark.parametrize("returned_receipt", [False, True], ids=["http-first", "worker-first"])
@pytest.mark.parametrize("failure, status_code, result_status, failure_kind", [
    (PackageCallFailed("network_error", "unreachable"), 502, "failed", "script"),
    (PackageContractError("invalid result"), 502, "failed", "script"),
    (PackageCallTimedOut("deadline expired"), 504, "failed", "timeout"),
    (PackageCellCrashed("cell exited"), 503, "failed", "host"),
    (HostProcessingError("host processing failed"), 503, "failed", "host"),
    (PackageSettlementFailed("settlement failed"), 503, "settlement_failed", None),
])
def test_expected_capture_failure_keeps_the_saved_receipt_and_http_status(
    monkeypatch, failure, status_code, result_status, failure_kind, returned_receipt,
) -> None:
    payload = {"status": result_status, "error": "opaque saved failure detail"}
    if failure_kind is not None:
        payload["failure_kind"] = failure_kind
    saved = CaptureRequest(
        id=42, url="https://example.test/submit", method="POST", state="failed",
        result=payload, error=payload["error"],
    )
    receipt = request_status(saved)
    client, calls, db = _client(monkeypatch, receipt if returned_receipt else failure)
    db.get.return_value = saved
    response = client.post("/api/archive/captures", json={
        "url": saved.url, "method": "post", "body": "do not replay", "content_type": "text/plain",
    })
    assert response.status_code == status_code
    assert response.json() == receipt
    if returned_receipt:
        db.get.assert_not_called()
    else:
        db.get.assert_called_once_with(CaptureRequest, 42)
    assert client.get("/api/archive/capture-requests/42").json() == receipt
    assert len(calls) == 1


def test_saved_unexpected_worker_failure_returns_500_without_replay(monkeypatch) -> None:
    payload = {
        "status": "failed", "failure_kind": "unexpected", "state": "failed",
        "method": "POST", "error": "opaque saved failure detail",
    }
    client, calls, db = _client(monkeypatch, payload)
    response = client.post("/api/archive/captures", json={
        "url": "https://example.test/submit", "method": "post", "body": "do not replay",
    })
    assert response.status_code == 500
    assert response.json() == {**payload, "request_id": 42, "url": "https://example.test/submit"}
    assert len(calls) == 1
    db.get.assert_not_called()


def test_unexpected_capture_error_is_not_hidden_as_a_saved_runtime_failure(monkeypatch) -> None:
    client, _, db = _client(monkeypatch, TypeError("unexpected host bug"))
    with pytest.raises(TypeError, match="unexpected host bug"):
        client.post("/api/archive/captures", json={"url": "https://example.test/"})
    db.get.assert_not_called()
