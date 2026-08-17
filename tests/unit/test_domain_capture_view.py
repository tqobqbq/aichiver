from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from webarchiver.api.routes_domains import list_domain_captures
from webarchiver.capture_identity import pack_capture_id
from webarchiver.db.enums import ApexDomainStatus
from webarchiver.time import encode_project_second, unix_seconds


def test_domain_capture_view_route_exists() -> None:
    assert callable(list_domain_captures)


def test_domain_capture_items_do_not_repeat_constant_completion_status() -> None:
    finished_at = datetime(2026, 8, 9, 12, tzinfo=UTC)
    capture_id = pack_capture_id(encode_project_second(finished_at), 0, 11)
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
        id=capture_id,
        final_url_override=None,
        http_status=200,
    )
    url = SimpleNamespace(is_https=True, path="/")
    selection = SimpleNamespace(
        capture=capture,
        url=url,
        original_url="https://example.com/",
        capture_second=unix_seconds(finished_at),
    )
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.return_value = apex

    with patch(
        "webarchiver.api.routes_domains.domain_capture_selections",
        side_effect=[[selection], []],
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
                "id": str(capture_id),
            "final_url": "https://example.com/",
            "http_status": 200,
            "occurred_at": unix_seconds(finished_at),
            "captured_at": unix_seconds(finished_at),
        }
    ]
