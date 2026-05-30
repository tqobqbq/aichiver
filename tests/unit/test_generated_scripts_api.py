from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from webarchiver.api import routes_generated_scripts


def test_due_site_crawlers_route_delegates_to_direct_due_scan() -> None:
    db = object()
    expected = {"profile": "generated-site-crawler-due-crawler-preview-v1"}

    with patch.object(routes_generated_scripts.site_crawler_service, "list_due_schedule_crawlers", return_value=expected) as method:
        result = routes_generated_scripts.list_due_generated_site_crawlers(limit=25, db=db)

    assert result is expected
    method.assert_called_once_with(db, limit=25)


def test_schedule_worker_tick_route_accepts_optional_now_without_worker_identity() -> None:
    db = object()
    expected = {"profile": "generated-site-crawler-schedule-worker-tick-v1", "tick_result": "selected"}

    with patch.object(routes_generated_scripts.site_crawler_service, "schedule_worker_tick", return_value=expected) as method:
        result = routes_generated_scripts.tick_generated_site_crawler_schedule_worker(
            {"now": "2026-05-30T12:00:00+00:00"},
            db=db,
        )

    assert result is expected
    method.assert_called_once()
    assert method.call_args.kwargs == {"now": datetime(2026, 5, 30, 12, tzinfo=timezone.utc)}


def test_advance_schedule_cursor_route_delegates_by_crawler_id() -> None:
    db = object()
    expected = {"profile": "generated-site-crawler-schedule-cursor-advancement-v1"}

    with patch.object(routes_generated_scripts.site_crawler_service, "advance_schedule_cursor", return_value=expected) as method:
        result = routes_generated_scripts.advance_generated_site_crawler_schedule_cursor(
            7,
            {"completion_status": "completed", "completed_at": "2026-05-30T12:05:00+00:00"},
            db=db,
        )

    assert result is expected
    method.assert_called_once()
    assert method.call_args.args == (db,)
    assert method.call_args.kwargs["crawler_id"] == 7
    assert method.call_args.kwargs["completion_status"] == "completed"


def test_record_useful_payload_route_decodes_text_payload() -> None:
    db = object()
    expected = {"profile": "generated-site-crawler-useful-payload-writer-v1"}

    with patch.object(routes_generated_scripts.site_crawler_service, "record_useful_payload", return_value=expected) as method:
        result = routes_generated_scripts.record_generated_site_crawler_useful_payload(
            8,
            {"generated_run_id": 9, "payload": "hello", "content_type": "text/plain"},
            db=db,
        )

    assert result is expected
    method.assert_called_once()
    assert method.call_args.kwargs["crawler_id"] == 8
    assert method.call_args.kwargs["generated_run_id"] == 9
    assert method.call_args.kwargs["payload"] == b"hello"
    assert method.call_args.kwargs["content_type"] == "text/plain"


def test_create_generated_script_rejects_non_list_samples() -> None:
    with pytest.raises(Exception) as exc_info:
        routes_generated_scripts.create_generated_script({"samples": "bad"}, db=object())

    assert getattr(exc_info.value, "status_code", None) == 400
    assert getattr(exc_info.value, "detail", None) == "samples must be a list"


def test_site_crawler_routes_map_service_value_error_to_400() -> None:
    service = MagicMock()
    service.create_site_crawler.side_effect = ValueError("bad crawler")

    with patch.object(routes_generated_scripts, "site_crawler_service", service):
        with pytest.raises(Exception) as exc_info:
            routes_generated_scripts.create_generated_site_crawler({}, db=object())

    assert getattr(exc_info.value, "status_code", None) == 400
    assert getattr(exc_info.value, "detail", None) == "bad crawler"
