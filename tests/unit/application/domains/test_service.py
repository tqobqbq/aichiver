from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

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
            success_count=9,
            failure_count=5,
            automatic_authoring_count=0,
            score=50,
            next_threshold=50,
        )
    ]
    assert has_more is True
    query.limit.assert_called_once_with(2)
    query.order_by.assert_called_once()
    assert query.filter.call_count == 3


def test_update_domain_status_commits_and_returns_domain() -> None:
    apex = _apex(apex_id=7, hostname="a.example")
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.return_value = apex
    db.get.return_value = _policy()

    result = update_domain_status(db, 7, DomainStatus.PAUSED)

    assert result == DomainView(
        id=7,
        apex_hostname="a.example",
        status=DomainStatus.PAUSED,
        site_ai_package_id=0,
        pending_site_ai_package_id=None,
        site_ai_package_waiting=False,
        success_count=9,
        failure_count=5,
        automatic_authoring_count=0,
        score=50,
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

    with patch(
        "aichiver.application.domains.service.domain_capture_selections",
        side_effect=[[selection], []],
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
            success_count=9,
            failure_count=5,
            automatic_authoring_count=0,
            score=50,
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
