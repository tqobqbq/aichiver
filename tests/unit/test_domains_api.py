from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from webarchiver.api.routes_domains import list_apex_domains, update_domain_status
from webarchiver.db.models import ApexDomain


def test_domains_route_exists() -> None:
    assert callable(list_apex_domains)
    assert callable(update_domain_status)


def test_update_domain_status_pauses_domain() -> None:
    apex = ApexDomain(id=7, apex_hostname="example.com", status="active")
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.return_value = apex

    result = update_domain_status(7, {"status": " paused "}, db=db)

    assert apex.status == "paused"
    assert result == {"id": 7, "apex_hostname": "example.com", "status": "paused"}
    db.commit.assert_called_once_with()


def test_update_domain_status_rejects_invalid_status() -> None:
    apex = ApexDomain(id=7, apex_hostname="example.com", status="active")
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.return_value = apex

    with pytest.raises(HTTPException) as exc_info:
        update_domain_status(7, {"status": "archived"}, db=db)

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "invalid status"
    db.commit.assert_not_called()
