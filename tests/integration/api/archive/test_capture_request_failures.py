from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from aichiver.api.app import create_app
from aichiver.config import get_settings
from aichiver.crawl.capture_requests import CaptureRequestRunner, request_status
from aichiver.db.models import CaptureRequest, SiteAiPackage
from aichiver.packages.contracts import (
    HostProcessingError,
    PackageCallFailed,
    PackageCallTimedOut,
    PackageCellCrashed,
    PackageContractError,
    PackageSettlementFailed,
)


@pytest.mark.parametrize("background_wins", [False, True])
@pytest.mark.parametrize("failure, status_code, failure_kind", [
    (PackageCallFailed("network_error", "unreachable"), 502, "script"),
    (PackageContractError("invalid result"), 502, "script"),
    (PackageCallTimedOut("deadline expired"), 504, "timeout"),
    (PackageCellCrashed("cell exited"), 503, "host"),
    (HostProcessingError("host processing failed"), 503, "host"),
    (PackageSettlementFailed("receipt outcome unknown"), 503, "host"),
    (TypeError("unexpected host bug"), 500, "unexpected"),
])
def test_capture_failure_http_status_is_independent_of_worker_claim_order(
    postgres_session_factory, background_wins, failure, status_code, failure_kind,
):
    sessions = postgres_session_factory
    calls, submitted, worker_results = [], [], []

    def call(*args, observations, **kwargs):
        request = args[3]["request"]
        calls.append(request)
        observations.started = True
        observations.host_failure = isinstance(failure, HostProcessingError)
        raise failure

    runner = CaptureRequestRunner(SimpleNamespace(call=call))
    with sessions.begin() as db:
        db.add(SiteAiPackage(id=0))

    def submit(db, **kwargs):
        identity = runner.submit(db, **kwargs)
        submitted.append(identity)
        if background_wins:
            # Deterministically let the worker settle after submit's COMMIT but
            # before the HTTP handler calls execute; no scheduling race or sleep.
            with sessions() as worker:
                worker_results.append(runner.run_next_due(worker))
        return identity

    app = create_app()
    app.state.resources = SimpleNamespace(
        session_factory=sessions,
        coordinator=SimpleNamespace(accepting=True),
        capture_requests=SimpleNamespace(submit=submit, execute=runner.execute),
    )
    with TestClient(app, headers={"Origin": get_settings().app_origin}, raise_server_exceptions=False) as client:
        response = client.post("/api/archive/captures", json={
            "url": "https://example.com/submit", "method": "post",
            "body": "submit=once", "content_type": "application/x-www-form-urlencoded",
        })
        assert response.status_code == status_code, response.text
        receipt = client.get(f"/api/archive/capture-requests/{submitted[0]}").json()
        if failure_kind == "unexpected" and not background_wins:
            assert response.text == "Internal Server Error"
        else:
            assert response.json() == receipt
        assert submitted == [receipt["request_id"]]
        assert receipt["status"] == (
            "settlement_failed" if isinstance(failure, PackageSettlementFailed) else "failed"
        )
        assert receipt["state"] == "failed"
        assert receipt["failure_kind"] == failure_kind

    with sessions() as db:
        saved = db.get(CaptureRequest, receipt["request_id"])
        assert request_status(saved) == receipt
        assert saved.body == b"submit=once"
        assert runner.run_next_due(db) is None
        assert runner.execute(db, saved.id) == receipt
    assert len(calls) == 1
    assert calls[0].method == "POST" and calls[0].body == b"submit=once"
    assert len(worker_results) == int(background_wins)
    if background_wins:
        assert worker_results[0]["request_id"] == receipt["request_id"]
        assert worker_results[0]["status"] == receipt["status"]
