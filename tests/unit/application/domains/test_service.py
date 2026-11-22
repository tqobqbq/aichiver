from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from aichiver.application.domains.service import (
    list_domains,
    update_domain_status,
)
from aichiver.db.enums import ApexDomainStatus
from aichiver.db.models import ApexDomain, SiteAiAuthoringPolicy


def _apex(*, apex_id: int, hostname: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=apex_id,
        apex_hostname=hostname,
        status=ApexDomainStatus.ACTIVE,
        site_ai_package_id=0,
        success_count=9,
        failure_count=5,
        automatic_authoring_count=0,
    )


def _policy() -> SiteAiAuthoringPolicy:
    return SiteAiAuthoringPolicy(
        id=1, success_weight=5, failure_weight=1,
        thresholds=[50, 200, 500], global_notes_auto=True,
    )


def _list_db(rows):
    query = MagicMock()
    for method in ("join", "outerjoin", "filter", "order_by", "limit"):
        getattr(query, method).return_value = query
    query.all.return_value = rows
    db = MagicMock()
    db.query.return_value = query
    db.get.return_value = _policy()
    return db, query


def test_list_domains_returns_wire_page_and_has_more_from_lookahead() -> None:
    first = _apex(apex_id=7, hostname="a.example")
    extra = _apex(apex_id=8, hostname="b.example")
    db, query = _list_db([(first, "ready", None, False, True, False), (extra, "ready", None, False, False, False)])

    page, has_more = list_domains(
        db, query_text="example", before=6, limit=1,
    )

    assert page == [{
        "id": 7,
        "apex_hostname": "a.example",
        "status": "active",
        "site_ai_package_id": 0,
        "pending_site_ai_package_id": None,
        "site_ai_package_waiting": False,
        "site_ai_package_has_writer": True,
        "blacklisted": False,
        "route_state": "ready",
        "success_count": 9,
        "failure_count": 5,
        "automatic_authoring_count": 0,
        "score": 45,
        "next_threshold": 50,
    }]
    assert has_more is True
    query.limit.assert_called_once_with(2)
    query.order_by.assert_called_once()
    assert query.filter.call_count == 2
    query.join.assert_called_once()
    query.outerjoin.assert_called_once()


@pytest.mark.parametrize("blacklist_id", [0, -7, 7])
def test_list_domains_marks_blacklisted_route_unavailable(blacklist_id: int) -> None:
    db, _ = _list_db([(_apex(apex_id=blacklist_id, hostname="example.com"), "ready", None, False, False, True)])

    page, _ = list_domains(db, query_text="", before=None, limit=50)

    assert page[0]["blacklisted"] is True
    assert page[0]["route_state"] == "unavailable"


@pytest.mark.parametrize("query_text,escaped", [("%", "/%"), ("_", "/_"), ("a/b", "a//b")])
def test_list_domains_escapes_literal_search_characters(query_text: str, escaped: str) -> None:
    db, query = _list_db([])

    assert list_domains(db, query_text=query_text, before=None, limit=50, match="contains") == ([], False)

    expression = query.filter.call_args.args[0]
    assert list(expression.compile().params.values()) == [escaped]
    db.get.assert_not_called()


def test_update_domain_status_commits_without_loading_list_details() -> None:
    apex = _apex(apex_id=7, hostname="a.example")
    db = MagicMock()
    db.get.return_value = apex

    result = update_domain_status(db, 7, ApexDomainStatus.PAUSED)

    assert result == {"id": 7, "apex_hostname": "a.example", "status": "paused"}
    assert apex.status is ApexDomainStatus.PAUSED
    db.commit.assert_called_once_with()
    db.get.assert_called_once_with(ApexDomain, 7)
    db.query.assert_not_called()
    db.execute.assert_not_called()


def test_update_domain_status_does_not_commit_when_domain_is_missing() -> None:
    db = MagicMock()
    db.get.return_value = None

    assert update_domain_status(db, 404, ApexDomainStatus.PAUSED) is None
    db.get.assert_called_once_with(ApexDomain, 404)
    db.commit.assert_not_called()

