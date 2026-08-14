from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from webarchiver.api.routes_domains import list_domain_captures
from webarchiver.db.enums import ApexDomainStatus
from webarchiver.time import unix_seconds


def test_domain_capture_view_route_exists() -> None:
    assert callable(list_domain_captures)


def test_domain_capture_items_do_not_repeat_constant_completion_status() -> None:
    finished_at = datetime(2026, 8, 9, 12, tzinfo=UTC)
    apex = SimpleNamespace(
        id=3,
        apex_hostname="example.com",
        status=ApexDomainStatus.ACTIVE,
        crawl_count=1,
        success_count=1,
        failure_count=0,
        site_ai_package_id=0,
        pending_site_ai_package_id=None,
        site_ai_package_waiting=False,
    )
    capture = SimpleNamespace(
        id=11,
        final_url_override=None,
        http_status=200,
        finished_at=finished_at,
    )
    url = SimpleNamespace(original_url="https://example.com/")
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.return_value = apex

    with patch(
        "webarchiver.api.routes_domains._domain_capture_rows",
        side_effect=[[(capture, url)], []],
    ):
        result = list_domain_captures(
            apex_domain_id=3,
            cursor=None,
            limit=30,
            db=db,
        )

    assert result["items"] == [
        {
            "kind": "get",
            "id": 11,
            "final_url": "https://example.com/",
            "http_status": 200,
            "occurred_at": unix_seconds(finished_at),
            "captured_at": unix_seconds(finished_at),
        }
    ]
