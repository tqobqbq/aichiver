from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from sqlalchemy.exc import SQLAlchemyError

from webarchiver.db.models import ReplayUrlkeyCaptureIndex
from webarchiver.replay.memento_service import indexed_timemap_records_for_url, timegate_memento, timemap_page_records


def _indexed_entry(capture_kind: str, capture_id: int, memento_datetime: str) -> SimpleNamespace:
    return SimpleNamespace(
        timemap_entry={
            "capture_kind": capture_kind,
            "capture_id": capture_id,
            "datetime": memento_datetime,
            "memento_url": f"/api/replay/{capture_kind}/{capture_id}/render",
        },
        index_row=ReplayUrlkeyCaptureIndex(
            urlkey_hash_prefix="unused",
            urlkey="com,example)/page",
            timestamp="20260511090000",
            capture_datetime=datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
            capture_kind=capture_kind,
            capture_id=capture_id,
        ),
    )


def test_indexed_timemap_records_rolls_back_failed_persisted_index_lookup() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.replay.memento_service.replay_urlkey_index_timemap_entries",
        side_effect=SQLAlchemyError("missing replay index"),
    ):
        assert indexed_timemap_records_for_url(db, "https://example.com/page") == []

    db.rollback.assert_called_once_with()


def test_timemap_page_records_prefers_persisted_index_when_available() -> None:
    db = MagicMock()
    indexed_entries = [
        _indexed_entry("get", 7, "Mon, 11 May 2026 09:00:00 GMT"),
        _indexed_entry("post", 8, "Mon, 11 May 2026 10:00:00 GMT"),
    ]

    with (
        patch("webarchiver.replay.memento_service.replay_urlkey_index_timemap_entries", return_value=indexed_entries),
        patch("webarchiver.replay.memento_service.capture_lookup.fallback_timemap_records_for_url") as fallback_scan,
    ):
        page = timemap_page_records(db, "https://example.com/page", page_limit=1, after=None)

    assert page["mementos"] == [indexed_entries[0].timemap_entry]
    assert page["cdxj_mementos"] == [(indexed_entries[0].timemap_entry, indexed_entries[0].index_row)]
    assert page["has_more"] is True
    assert page["index_source"] == "replay_urlkey_capture_index"
    fallback_scan.assert_not_called()


def test_timegate_memento_uses_nearest_persisted_lookup_before_full_timemap() -> None:
    db = MagicMock()
    nearest = _indexed_entry("post", 8, "Mon, 11 May 2026 10:00:00 GMT")

    with (
        patch("webarchiver.replay.memento_service.replay_urlkey_index_nearest_entry", return_value=nearest) as nearest_lookup,
        patch("webarchiver.replay.memento_service.replay_urlkey_index_timemap_entries") as timemap_lookup,
        patch("webarchiver.replay.memento_service.capture_lookup.memento_captures_for_url") as capture_scan,
    ):
        selected = timegate_memento(
            db,
            "https://example.com/page",
            requested_datetime=datetime(2026, 5, 11, 10, 20, tzinfo=UTC),
        )

    assert selected == nearest.timemap_entry
    nearest_lookup.assert_called_once()
    timemap_lookup.assert_not_called()
    capture_scan.assert_not_called()
