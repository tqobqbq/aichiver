from __future__ import annotations

from threading import get_ident
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from aichiver.api.app import create_app
from aichiver.api.deps import db_session
from aichiver.config import Settings
from aichiver.packages.contracts import (
    HostProcessingError,
    PackageCallFailed,
    PackageCallTimedOut,
    PackageCellCrashed,
    PackageContractError,
    PackageDraining,
    PackageRevisionChanged,
    PackageSettlementFailed,
    PackageUnavailable,
)
from aichiver.packages.frontend.models import (
    FrontendCurrentUnavailable,
    FrontendRelease,
    FrontendRevisionChanged,
)
from site_package_sdk.results import FrontendActionResult, RenderResult

_ORIGIN = "https://console.example"
_REVISION = "a" * 40
_ROOT = f"/frontend/console/_rev/{_REVISION}"


@pytest.fixture
def frontend_client():
    package_runtime = MagicMock()
    frontend_runtime = SimpleNamespace(
        resolve_action=MagicMock(return_value=FrontendRelease(7, _REVISION)),
    )
    app = create_app(settings=Settings(_env_file=None, app_origin=_ORIGIN))
    app.state.resources = SimpleNamespace(
        frontend_runtime=frontend_runtime, package_runtime=package_runtime,
    )
    db = MagicMock(spec=Session)
    app.dependency_overrides[db_session] = lambda: db
    with TestClient(app, headers={"Origin": _ORIGIN}) as client:
        yield client, package_runtime


def test_action_uses_factory_origin_and_retains_success_headers(frontend_client):
    client, runtime = frontend_client
    runtime.call.return_value = FrontendActionResult({"ok": True}, status_code=202)

    response = client.post(_ROOT + "/_action", json={"action": "refresh", "payload": None})

    assert response.status_code == 202
    assert response.json() == {"ok": True}
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    runtime.call.assert_called_once_with(
        7, "frontend", "refresh", {"payload": None}, expected_revision=_REVISION,
    )


@pytest.mark.parametrize("read", [False, True], ids=["action", "read"])
def test_resolution_and_rollback_share_a_worker_before_runtime_dispatch(frontend_client, read):
    client, runtime = frontend_client
    db = client.app.dependency_overrides[db_session]()
    resolver = client.app.state.resources.frontend_runtime.resolve_action
    events = []

    def resolve(*args):
        events.append(("resolve", get_ident()))
        return FrontendRelease(7, _REVISION)

    def rollback():
        events.append(("rollback", get_ident()))

    def call(*args, **kwargs):
        assert [event for event, _ in events] == ["resolve", "rollback"]
        assert events[0][1] == events[1][1]
        return RenderResult.html("local") if read else FrontendActionResult({"ok": True})

    resolver.side_effect = resolve
    db.rollback.side_effect = rollback
    runtime.call.side_effect = call
    response = (
        client.get(_ROOT + "/_read/items") if read else
        client.post(_ROOT + "/_action", json={"action": "refresh", "payload": None})
    )
    assert response.status_code == 200
    runtime.call.assert_called_once()
    db.rollback.assert_called_once_with()


@pytest.mark.parametrize("failure,status,detail", [
    (FrontendRevisionChanged("changed"), 409, "frontend_revision_changed"),
    (FrontendCurrentUnavailable("updating"), 503, "frontend_unavailable"),
])
def test_failed_resolution_releases_the_request_transaction(frontend_client, failure, status, detail):
    client, runtime = frontend_client
    db = client.app.dependency_overrides[db_session]()
    client.app.state.resources.frontend_runtime.resolve_action.side_effect = failure

    response = client.post(_ROOT + "/_action", json={"action": "refresh", "payload": None})

    assert response.status_code == status
    assert response.json() == {"detail": detail}
    db.rollback.assert_called_once_with()
    runtime.call.assert_not_called()


@pytest.mark.parametrize("read", [False, True], ids=["action", "read"])
@pytest.mark.parametrize("failure,status,action_detail,read_detail", [
    (PackageCallFailed("ValueError", "script failed"), 502, "frontend_action_failed", "frontend_read_failed"),
    (PackageContractError("invalid result"), 502, "frontend_action_failed", "frontend_read_failed"),
    (PackageCallTimedOut("deadline"), 504, "action_outcome_indeterminate", "frontend_unavailable"),
    (PackageCellCrashed("cell lost"), 503, "action_outcome_indeterminate", "frontend_unavailable"),
    (HostProcessingError("host processing failed"), 503, "action_outcome_indeterminate", "frontend_unavailable"),
    (PackageSettlementFailed("settlement failed"), 503, "action_outcome_indeterminate", "frontend_unavailable"),
    (PackageDraining("draining"), 503, "frontend_unavailable", "frontend_unavailable"),
    (PackageUnavailable("unavailable"), 503, "frontend_unavailable", "frontend_unavailable"),
    (PackageRevisionChanged("changed"), 409, "frontend_revision_changed", "frontend_revision_changed"),
])
def test_runtime_failures_keep_details_and_are_not_retried(
    frontend_client, read, failure, status, action_detail, read_detail,
):
    client, runtime = frontend_client
    runtime.call.side_effect = failure

    response = (
        client.get(_ROOT + "/_read/items") if read else
        client.post(_ROOT + "/_action", json={"action": "refresh", "payload": None})
    )

    assert response.status_code == status
    assert response.json() == {"detail": read_detail if read else action_detail}
    assert runtime.call.call_count == 1


@pytest.mark.parametrize("read", [False, True], ids=["action", "read"])
def test_invalid_results_are_contract_failures_not_bare_500(frontend_client, read):
    client, runtime = frontend_client
    runtime.call.return_value = object()

    response = (
        client.get(_ROOT + "/_read/items") if read else
        client.post(_ROOT + "/_action", json={"action": "refresh", "payload": None})
    )

    assert response.status_code == 502
    assert response.json() == {"detail": "frontend_read_failed" if read else "frontend_action_failed"}
    assert runtime.call.call_count == 1


def test_json_type_and_body_limits_are_enforced_before_dispatch(frontend_client, monkeypatch):
    client, runtime = frontend_client
    monkeypatch.setattr("aichiver.api.frontend._ACTION_BODY_MAX_BYTES", 32)

    media_type = client.post(_ROOT + "/_action", content=b"{}", headers={"Content-Type": "text/plain"})
    assert media_type.status_code == 415
    assert media_type.json() == {"detail": "application_json_required"}
    charset = client.post(
        _ROOT + "/_action", content=b"{}", headers={"Content-Type": "application/json; charset=latin-1"},
    )
    assert charset.status_code == 415
    assert charset.json() == {"detail": "application_json_required"}
    oversized = client.post(_ROOT + "/_action", json={"action": "refresh", "payload": "x" * 40})
    assert oversized.status_code == 413
    assert oversized.json() == {"detail": "frontend_action_body_too_large"}
    runtime.call.assert_not_called()
