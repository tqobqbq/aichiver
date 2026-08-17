from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from webarchiver.api.keyset import encode_cursor
from webarchiver.api.routes_domains import list_apex_domains, update_domain_status
from webarchiver.db.enums import ApexDomainStatus
from webarchiver.db.models import ApexDomain


def test_domains_route_exists() -> None:
    assert callable(list_apex_domains)
    assert callable(update_domain_status)


def test_update_domain_status_pauses_domain() -> None:
    apex = ApexDomain(
        id=7,
        apex_hostname="example.com",
        status=ApexDomainStatus.ACTIVE,
    )
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.return_value = apex

    result = update_domain_status(7, {"status": " paused "}, db=db)

    assert apex.status is ApexDomainStatus.PAUSED
    assert result == {"id": 7, "apex_hostname": "example.com", "status": "paused"}
    db.commit.assert_called_once_with()


def test_update_domain_status_rejects_invalid_status() -> None:
    db = MagicMock()

    with pytest.raises(HTTPException) as exc_info:
        update_domain_status(7, {"status": "archived"}, db=db)

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "invalid status"
    db.query.assert_not_called()
    db.commit.assert_not_called()


def test_list_apex_domains_binds_typed_status_and_uses_wire_filter() -> None:
    first = SimpleNamespace(
        id=7,
        apex_hostname="a.example",
        status=ApexDomainStatus.PAUSED,
        seen_http=True,
        seen_https=True,
        crawl_count=1,
        success_count=1,
        failure_count=0,
        site_ai_package_id=0,
        pending_site_ai_package_id=None,
        site_ai_package_waiting=False,
    )
    extra = SimpleNamespace(**{**vars(first), "id": 8, "apex_hostname": "b.example"})
    query = MagicMock()
    query.filter.return_value = query
    query.order_by.return_value = query
    query.limit.return_value = query
    query.all.return_value = [first, extra]
    db = MagicMock()
    db.query.return_value = query

    with patch(
        "webarchiver.api.routes_domains.encode_cursor",
        return_value="next",
    ) as encode:
        result = list_apex_domains(
            q="",
            status=" PAUSED ",
            cursor=None,
            limit=1,
            db=db,
        )

    status_condition = query.filter.call_args_list[0].args[0]
    assert status_condition.right.value is ApexDomainStatus.PAUSED
    assert result["items"][0]["status"] == "paused"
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
