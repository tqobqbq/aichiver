from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

from aichiver.api.routes.domains import list_domain_captures
from aichiver.application.domains.models import (
    DomainCapturePage,
    DomainCaptureView,
    DomainStatus,
    DomainView,
)
from aichiver.capture_identity import pack_capture_id
from aichiver.time import encode_project_second, unix_seconds


def test_domain_capture_view_route_exists() -> None:
    assert callable(list_domain_captures)


def test_domain_capture_items_do_not_repeat_constant_completion_status() -> None:
    finished_at = datetime(2026, 8, 9, 12, tzinfo=UTC)
    capture_id = pack_capture_id(encode_project_second(finished_at), 0, 11)
    domain = DomainView(
        id=3,
        apex_hostname="example.com",
        status=DomainStatus.ACTIVE,
        seen_http=True,
        seen_https=False,
        crawl_count=1,
        success_count=1,
        failure_count=0,
        site_ai_package_id=0,
        pending_site_ai_package_id=None,
        site_ai_package_waiting=False,
    )
    page = DomainCapturePage(
        domain=domain,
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
    db = MagicMock()

    with patch(
        "aichiver.api.routes.domains.domain_capture_page",
        return_value=page,
    ) as read_page:
        result = list_domain_captures(
            apex_domain_id=3,
            cursor=None,
            limit=30,
            db=db,
        )

    read_page.assert_called_once_with(
        db,
        apex_domain_id=3,
        positions={},
        limit=30,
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
