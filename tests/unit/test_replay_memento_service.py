from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from webarchiver.replay import memento_formats
from webarchiver.replay.memento import memento_descriptor_for_capture
from webarchiver.replay.memento_service import timegate_memento, timemap_page_records


def _selection(capture_id: int, timestamp: int):
    return SimpleNamespace(
        kind="get",
        capture=SimpleNamespace(id=capture_id),
        capture_second=timestamp,
    )


def test_timemap_reads_get_captures_only_and_uses_unix_cursor() -> None:
    records = [_selection(3, 300), _selection(1, 100), _selection(2, 200)]
    with patch("webarchiver.replay.memento_service.capture_lookup.get_capture_records", return_value=records):
        page = timemap_page_records(
            SimpleNamespace(),
            "https://example.com/page",
            page_limit=1,
            after=(100, 1),
        )

    assert page["source"] == "get_captures"
    assert page["has_more"] is True
    assert page["mementos"][0]["capture_kind"] == "get"
    assert page["mementos"][0]["capture_id"] == 2
    assert page["mementos"][0]["timestamp"] == 200
    assert "/render/200/https://example.com/page" in page["mementos"][0]["memento_url"]


def test_timemap_cdxj_records_resolve_capture_content_type_codes() -> None:
    record = _selection(3, 300)
    record.capture.content_type_code = 17
    record.capture.http_status = 206
    db = MagicMock()
    db.query.return_value.filter.return_value.all.return_value = [
        SimpleNamespace(id=17, name="text/html; charset=UTF-8")
    ]

    with patch("webarchiver.replay.memento_service.capture_lookup.get_capture_records", return_value=[record]):
        page = timemap_page_records(db, "https://example.com/page", page_limit=10, after=None)

    entry, capture = page["cdxj_mementos"][0]
    assert entry["capture_id"] == 3
    assert capture.replay_mime == "text/html; charset=UTF-8"
    assert capture.http_status == 206
    cdxj = memento_formats.timemap_cdxj_format(
        "https://example.com/page",
        page["cdxj_mementos"],
    )
    assert '"mime":"text/html"' in cdxj
    assert '"status":"206"' in cdxj


def test_timegate_delegates_to_direct_nearest_get_lookup() -> None:
    selection = _selection(8, 500)
    db = SimpleNamespace()
    with patch(
        "webarchiver.replay.memento_service.capture_lookup.nearest_get_capture",
        return_value=selection,
    ) as nearest:
        selected = timegate_memento(
            db,
            "https://example.com/page",
            target_second=450,
        )

    nearest.assert_called_once_with(db, "https://example.com/page", 450)
    assert selected is not None
    assert selected["capture_id"] == 8
    assert selected["timestamp"] == 500


def test_timegate_returns_none_without_get_capture() -> None:
    with patch("webarchiver.replay.memento_service.capture_lookup.nearest_get_capture", return_value=None):
        assert timegate_memento(SimpleNamespace(), "https://example.com/missing", target_second=10) is None


def test_naive_capture_time_is_serialized_as_utc() -> None:
    descriptor = memento_descriptor_for_capture(
        SimpleNamespace(
            final_url_override=None,
            finished_at=datetime(1970, 1, 1, 0, 0, 1),
        ),
        capture_kind="get",
        original_url="https://example.com/",
    )

    assert descriptor["timestamp"] == 1
