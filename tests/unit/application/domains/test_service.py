from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from aichiver.archive.replay.capture_lookup import ReplayGraphError

from aichiver.application.domains.models import (
    DomainCapturePage,
    DomainCaptureView,
    DomainStatus,
    DomainView,
)
from aichiver.application.domains.service import (
    domain_capture_page,
    list_domains,
    update_domain_status,
)
from aichiver.capture_identity import pack_capture_id
from aichiver.db.enums import ApexDomainStatus
from aichiver.db.models import SiteAiAuthoringPolicy
from aichiver.time import encode_project_second, unix_seconds


def _apex(*, apex_id: int, hostname: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=apex_id,
        apex_hostname=hostname,
        status=ApexDomainStatus.ACTIVE,
        site_ai_package_id=0,
        pending_site_ai_package_id=None,
        site_ai_package_waiting=False,
        route_state="ready",
        success_count=9,
        failure_count=5,
        automatic_authoring_count=0,
    )


def _policy() -> SiteAiAuthoringPolicy:
    return SiteAiAuthoringPolicy(
        id=1, success_weight=5, failure_weight=1,
        thresholds="50,200,500", global_notes_auto=True,
    )


def test_list_domains_returns_page_and_has_more_from_limit_plus_one_query() -> None:
    first = _apex(apex_id=7, hostname="a.example")
    extra = _apex(apex_id=8, hostname="b.example")
    query = MagicMock()
    query.filter.return_value = query
    query.order_by.return_value = query
    query.limit.return_value = query
    query.all.return_value = [first, extra]
    db = MagicMock()
    db.query.return_value = query
    db.get.return_value = _policy()

    page, has_more = list_domains(
        db,
        query_text="example",
        status=DomainStatus.ACTIVE,
        after=("before.example", 6),
        limit=1,
    )

    assert page == [
        DomainView(
            id=7,
            apex_hostname="a.example",
            status=DomainStatus.ACTIVE,
            site_ai_package_id=0,
            pending_site_ai_package_id=None,
            site_ai_package_waiting=False,
        route_state="ready",
            success_count=9,
            failure_count=5,
            automatic_authoring_count=0,
            score=45,
            next_threshold=50,
        )
    ]
    assert has_more is True
    query.limit.assert_called_once_with(2)
    query.order_by.assert_called_once()
    assert query.filter.call_count == 3


@pytest.mark.parametrize(("package_id", "expected_score"), [(0, 45), (1, 50)])
def test_update_domain_status_commits_and_returns_domain(package_id, expected_score) -> None:
    apex = _apex(apex_id=7, hostname="a.example")
    apex.site_ai_package_id = package_id
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.return_value = apex
    db.get.return_value = _policy()

    result = update_domain_status(db, 7, DomainStatus.PAUSED)

    assert result == DomainView(
        id=7,
        apex_hostname="a.example",
        status=DomainStatus.PAUSED,
        site_ai_package_id=package_id,
        pending_site_ai_package_id=None,
        site_ai_package_waiting=False,
        route_state="ready",
        success_count=9,
        failure_count=5,
        automatic_authoring_count=0,
        score=expected_score,
        next_threshold=50,
    )
    assert apex.status is ApexDomainStatus.PAUSED
    db.commit.assert_called_once_with()


def test_update_domain_status_does_not_commit_when_domain_is_missing() -> None:
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.return_value = None

    assert update_domain_status(db, 404, DomainStatus.PAUSED) is None
    db.commit.assert_not_called()


def test_domain_capture_page_merges_persisted_streams_into_dtos() -> None:
    finished_at = datetime(2026, 8, 9, 12, tzinfo=UTC)
    capture_id = pack_capture_id(encode_project_second(finished_at), 0, 11)
    apex = _apex(apex_id=3, hostname="example.com")
    selection = SimpleNamespace(
        capture=SimpleNamespace(
            id=capture_id,
            final_url_override=None,
            http_status=200,
        ),
        original_url="https://example.com/",
        capture_second=unix_seconds(finished_at),
    )
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.return_value = apex
    db.get.return_value = _policy()

    with (
        patch("aichiver.application.domains.service.domain_capture_ids", side_effect=[[capture_id], []]),
        patch("aichiver.application.domains.service.capture_selections", side_effect=[[selection], []]),
    ):
        page = domain_capture_page(
            db,
            apex_domain_id=3,
            positions={},
            limit=30,
        )

    assert page == DomainCapturePage(
        domain=DomainView(
            id=3,
            apex_hostname="example.com",
            status=DomainStatus.ACTIVE,
            site_ai_package_id=0,
            pending_site_ai_package_id=None,
            site_ai_package_waiting=False,
        route_state="ready",
            success_count=9,
            failure_count=5,
            automatic_authoring_count=0,
            score=45,
            next_threshold=50,
        ),
        entries=(
            DomainCaptureView(
                source="get",
                capture_id=capture_id,
                final_url="https://example.com/",
                http_status=200,
                capture_second=unix_seconds(finished_at),
            ),
        ),
        next_positions={"get": capture_id - 1, "post": 0},
        has_more=False,
    )


@pytest.mark.parametrize("bad_kind,bad_second", [("get", 19), ("post", 19), ("post", 20)])
def test_domain_capture_page_verifies_only_visible_items(bad_kind: str, bad_second: int) -> None:
    newest = pack_capture_id(20, 0, 0)
    older = pack_capture_id(bad_second, 0, 1)
    apex = _apex(apex_id=3, hostname="example.com")
    db = MagicMock()
    db.get.return_value = _policy()
    rows = {"get": [newest], "post": []}
    rows[bad_kind].append(older)
    verified = []

    def candidates(_db, *, capture_kind, max_capture_id, **kwargs):
        return [value for value in rows[capture_kind] if max_capture_id is None or value <= max_capture_id]

    def selections(_db, *, capture_kind, capture_ids):
        verified.extend((capture_kind, value) for value in capture_ids)
        if older in capture_ids:
            raise ReplayGraphError("corrupt old capture")
        return [SimpleNamespace(
            capture=SimpleNamespace(id=value, final_url_override=None, http_status=200),
            original_url="https://example.com/", capture_second=unix_seconds(datetime(2026, 8, 1, tzinfo=UTC)) + 20,
        ) for value in capture_ids]

    with (
        patch("aichiver.application.domains.service._get_domain", return_value=apex),
        patch("aichiver.application.domains.service.domain_capture_ids", side_effect=candidates),
        patch("aichiver.application.domains.service.capture_selections", side_effect=selections),
    ):
        page = domain_capture_page(db, apex_domain_id=3, positions={}, limit=1)
        assert [entry.capture_id for entry in page.entries] == [newest]
        assert page.has_more is True
        assert verified == [("get", newest)]
        with pytest.raises(ReplayGraphError, match="corrupt old capture"):
            domain_capture_page(db, apex_domain_id=3, positions=page.next_positions, limit=1)


@pytest.fixture(autouse=True)
def routes(monkeypatch):
    from aichiver.packages.routing import ApexRoute
    monkeypatch.setattr("aichiver.application.domains.service.apex_routes",
                        lambda db, hosts: {host: ApexRoute(0, "ready") for host in hosts})
