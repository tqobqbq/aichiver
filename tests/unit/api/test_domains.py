from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from aichiver.api.app import create_app
from aichiver.api.deps import db_session
from aichiver.api.domains import DomainStatusUpdate, list_apex_domains, router, update_domain_status
from aichiver.api.pagination import CursorError, encode_cursor
from aichiver.db.enums import ApexDomainStatus


def _domain_item(*, apex_id: int, hostname: str) -> dict[str, object]:
    return {
        "id": apex_id, "apex_hostname": hostname, "status": "paused",
        "site_ai_package_id": 0, "pending_site_ai_package_id": None,
        "site_ai_package_waiting": False, "site_ai_package_has_writer": True,
        "blacklisted": False, "route_state": "ready", "success_count": 40,
        "failure_count": 5, "automatic_authoring_count": 1, "score": 205,
        "next_threshold": 200,
    }


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[db_session] = lambda: MagicMock()
    with TestClient(app) as client:
        yield client


def test_update_domain_status_passes_typed_status_without_loading_list_details() -> None:
    db = MagicMock()
    receipt = {"id": 7, "apex_hostname": "example.com", "status": "paused"}
    with patch("aichiver.api.domains.set_domain_status", return_value=receipt) as set_status:
        result = update_domain_status(7, DomainStatusUpdate(status="paused"), db=db)
    assert result == receipt
    set_status.assert_called_once_with(db, 7, ApexDomainStatus.PAUSED)


@pytest.mark.parametrize("status", ["active", "paused", "banned"])
def test_domain_status_accepts_exact_enum_json_values(client: TestClient, status: str) -> None:
    receipt = {"id": 7, "apex_hostname": "example.com", "status": status}
    with patch("aichiver.api.domains.set_domain_status", return_value=receipt) as set_status:
        response = client.post("/api/domains/7/status", json={"status": status})
    assert response.status_code == 200
    assert response.json() == receipt
    assert set_status.call_args.args[2] is ApexDomainStatus(status)


@pytest.mark.parametrize("payload", [
    {}, {"status": "archived"}, {"status": " paused "}, {"status": "PAUSED"},
    {"status": ""}, {"status": None}, {"status": 0}, {"status": True},
    {"status": []}, {"status": {}}, {"status": "paused", "extra": 1}, [], "paused",
])
def test_domain_status_rejects_malformed_json_with_422(client: TestClient, payload: object) -> None:
    with patch("aichiver.api.domains.set_domain_status") as set_status:
        response = client.post("/api/domains/7/status", json=payload)
    assert response.status_code == 422
    assert isinstance(response.json()["detail"], list)
    set_status.assert_not_called()


def test_domain_status_preserves_unknown_apex_404(client: TestClient) -> None:
    with patch("aichiver.api.domains.set_domain_status", return_value=None):
        response = client.post("/api/domains/404/status", json={"status": "paused"})
    assert response.status_code == 404
    assert response.json() == {"detail": "apex domain not found"}


def test_list_apex_domains_binds_search_and_passes_through_wire_items() -> None:
    first = _domain_item(apex_id=7, hostname="a.example")
    db = MagicMock()
    with (
        patch("aichiver.api.domains.list_domains", return_value=([first], True)) as list_use_case,
        patch("aichiver.api.domains.encode_cursor", return_value="next") as encode,
    ):
        result = list_apex_domains(q=" example ", cursor=None, limit=1, offset=0, db=db)
    list_use_case.assert_called_once_with(db, query_text="example", before=None, limit=1, offset=0, match="exact")
    assert result == {"items": [first], "has_more": True, "next_cursor": "next"}
    assert result["items"][0] is first
    encode.assert_called_once_with(
        "apex-domains", {"id": 7}, filters={"q": "example", "match": "exact"},
    )


def test_list_apex_domains_rejects_a_cursor_from_another_search() -> None:
    cursor = encode_cursor(
        "apex-domains", {"id": 7}, filters={"q": "example", "match": "exact"},
    )
    db = MagicMock()
    with pytest.raises(CursorError):
        list_apex_domains(q="other", cursor=cursor, limit=50, offset=0, db=db)
    db.query.assert_not_called()


def test_apex_domain_cursor_accepts_the_full_signed_int32_identity() -> None:
    cursor = encode_cursor(
        "apex-domains", {"hostname": "a.example", "id": -(1 << 31)}, filters={"q": "", "match": "exact"},
    )
    db = MagicMock()
    with patch("aichiver.api.domains.list_domains", return_value=([], False)) as list_use_case:
        result = list_apex_domains(q="", cursor=cursor, limit=50, offset=0, db=db)
    list_use_case.assert_called_once_with(db, query_text="", before=-(1 << 31), limit=50, offset=0, match="exact")
    assert result == {"items": [], "next_cursor": None, "has_more": False}


def test_apex_domain_cursor_rejects_an_id_outside_signed_int32() -> None:
    cursor = encode_cursor(
        "apex-domains", {"hostname": "a.example", "id": -(1 << 31) - 1}, filters={"q": "", "match": "exact"},
    )
    with pytest.raises(CursorError):
        list_apex_domains(q="", cursor=cursor, limit=50, db=MagicMock())


@pytest.mark.parametrize("failure", ["decode", "encode"])
def test_domain_cursor_errors_use_the_app_structured_400_handler(failure: str) -> None:
    app = create_app()
    app.dependency_overrides[db_session] = lambda: MagicMock()
    with (
        TestClient(app) as client,
        patch("aichiver.api.domains.list_domains", return_value=([
            _domain_item(apex_id=7, hostname="example.com"),
        ], True)),
        patch("aichiver.api.domains.encode_cursor", side_effect=CursorError("cannot encode")),
    ):
        response = client.get("/api/domains", params={"cursor": "invalid"} if failure == "decode" else {})
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail["error_kind"] == "validation_error"
    assert detail["reason"] == "invalid_cursor"
    assert detail["next_action"] == "fix_request"


def test_blacklist_membership_uses_domain_list_not_a_duplicate_get_route(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    assert "/api/domains/blacklist" not in paths
    assert {"post", "delete"} <= paths["/api/domains/{apex_domain_id}/blacklist"].keys()


def test_domain_search_still_rejects_blank_after_strip(client: TestClient) -> None:
    response = client.get("/api/domains/search", params={"q": "   "})
    assert response.status_code == 422
    assert response.json() == {"detail": "query must not be blank"}
