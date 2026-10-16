from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from site_package_sdk import CaptureRef
from aichiver.api.deps import db_session
from aichiver.api.archive.routes import router
from aichiver.capture_identity import pack_capture_id


def _client(monkeypatch, result):
    calls = []
    session = MagicMock()

    def capture(*args, **kwargs):
        assert session.rollback.call_count == 1
        calls.append((args, kwargs))
        return result

    monkeypatch.setattr("aichiver.api.archive.routes.url_package_id", lambda _session, _url: 7)
    app = FastAPI()
    app.include_router(router)
    app.state.resources = SimpleNamespace(
        coordinator=SimpleNamespace(accepting=True),
        package_runtime=SimpleNamespace(call=capture),
    )
    app.dependency_overrides[db_session] = lambda: session
    return TestClient(app), calls, session


@pytest.mark.parametrize("method", ["get", "post"])
def test_manual_capture_runs_the_current_package_and_consumes_its_result(monkeypatch, method) -> None:
    reference = CaptureRef(method, pack_capture_id(100, 0, 1))
    client, calls, db = _client(monkeypatch, reference)
    payload = {"url": "https://example.test/page", "method": method, "max_seconds": 17}
    if method == "post":
        payload.update(body="a=1", content_type="application/x-www-form-urlencoded")
    response = client.post("/api/archive/captures", json=payload)
    assert response.status_code == 201
    assert response.json()["capture_id"] == str(reference.id)
    args, kwargs = calls[0]
    assert args[:3] == (7, "router", "capture_url")
    assert args[3] == {
        "url": payload["url"], "method": method.upper(),
        "body": b"a=1" if method == "post" else b"",
        "content_type": payload.get("content_type"),
    }
    assert kwargs == {"url": payload["url"], "timeout": 17}
    db.commit.assert_not_called()
    db.add.assert_not_called()


def test_package_can_decline_capture_without_platform_writes(monkeypatch) -> None:
    client, calls, db = _client(monkeypatch, None)
    response = client.post("/api/archive/captures", json={"url": "https://example.test/"})
    assert response.json() == {"status": "skipped", "url": "https://example.test/"}
    assert len(calls) == 1
    db.commit.assert_not_called()


def test_get_body_is_rejected_before_a_package_call(monkeypatch) -> None:
    client, calls, _ = _client(monkeypatch, None)
    response = client.post("/api/archive/captures", json={"url": "https://example.test/", "body": "unexpected"})
    assert response.status_code == 400
    assert calls == []
