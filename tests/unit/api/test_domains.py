from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from aichiver.api.pagination import encode_cursor
from aichiver.api.domains import list_apex_domains, update_domain_status
from aichiver.application.domains.models import DomainStatus, DomainView


def _domain_view(*, apex_id: int, hostname: str) -> DomainView:
    return DomainView(
        id=apex_id,
        apex_hostname=hostname,
        status=DomainStatus.PAUSED,
        site_ai_package_id=0,
        pending_site_ai_package_id=None,
        site_ai_package_waiting=False,
        route_state="ready",
        success_count=40,
        failure_count=5,
        automatic_authoring_count=1,
        score=205,
        next_threshold=200,
    )


def test_domains_route_exists() -> None:
    assert callable(list_apex_domains)
    assert callable(update_domain_status)


def test_update_domain_status_pauses_domain() -> None:
    db = MagicMock()
    domain = _domain_view(apex_id=7, hostname="example.com")

    with patch(
        "aichiver.api.domains.set_domain_status",
        return_value=domain,
    ) as set_status:
        result = update_domain_status(7, {"status": " paused "}, db=db)

    assert result == {"id": 7, "apex_hostname": "example.com", "status": "paused"}
    set_status.assert_called_once_with(db, 7, DomainStatus.PAUSED)


def test_update_domain_status_rejects_invalid_status() -> None:
    db = MagicMock()

    with pytest.raises(HTTPException) as exc_info:
        update_domain_status(7, {"status": "archived"}, db=db)

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "invalid status"
    db.query.assert_not_called()
    db.commit.assert_not_called()


def test_list_apex_domains_binds_typed_status_and_uses_wire_filter() -> None:
    first = _domain_view(apex_id=7, hostname="a.example")
    db = MagicMock()

    with (
        patch(
            "aichiver.api.domains.list_domains",
            return_value=([first], True),
        ) as list_use_case,
        patch(
            "aichiver.api.domains.encode_cursor",
            return_value="next",
        ) as encode,
    ):
        result = list_apex_domains(
            q="",
            status=" PAUSED ",
            cursor=None,
            limit=1,
            db=db,
        )

    list_use_case.assert_called_once_with(
        db,
        query_text="",
        status=DomainStatus.PAUSED,
        after=None,
        limit=1,
    )
    assert result["items"][0]["status"] == "paused"
    assert result["items"][0]["success_count"] == 40
    assert result["items"][0]["failure_count"] == 5
    assert result["items"][0]["automatic_authoring_count"] == 1
    assert result["items"][0]["score"] == 205
    assert result["items"][0]["next_threshold"] == 200
    assert result["next_cursor"] == "next"
    assert encode.call_args.kwargs["filters"] == {"q": "", "status": "paused"}


def test_list_apex_domains_rejects_invalid_status_before_query() -> None:
    db = MagicMock()

    with pytest.raises(HTTPException) as exc_info:
        list_apex_domains(
            q="",
            status="archived",
            cursor=None,
            limit=50,
            db=db,
        )

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "invalid status"
    db.query.assert_not_called()


def test_apex_domain_cursor_accepts_the_full_signed_int32_identity() -> None:
    query = MagicMock()
    query.filter.return_value = query
    query.order_by.return_value = query
    query.limit.return_value = query
    query.all.return_value = []
    db = MagicMock()
    db.query.return_value = query
    cursor = encode_cursor(
        "apex-domains",
        {"hostname": "a.example", "id": -(1 << 31)},
        filters={"q": "", "status": None},
    )

    result = list_apex_domains(
        q="",
        status=None,
        cursor=cursor,
        limit=50,
        db=db,
    )

    assert result == {"items": [], "next_cursor": None, "has_more": False}


def test_apex_domain_cursor_rejects_an_id_outside_signed_int32() -> None:
    cursor = encode_cursor(
        "apex-domains",
        {"hostname": "a.example", "id": -(1 << 31) - 1},
        filters={"q": "", "status": None},
    )

    with pytest.raises(HTTPException) as exc_info:
        list_apex_domains(
            q="",
            status=None,
            cursor=cursor,
            limit=50,
            db=MagicMock(),
        )

    assert exc_info.value.status_code == 400
