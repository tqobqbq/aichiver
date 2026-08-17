from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from webarchiver.capture_identity import pack_capture_id
from webarchiver.replay import capture_lookup, memento_formats, memento_service
from webarchiver.replay.memento import memento_descriptor_for_capture
from webarchiver.replay.memento_service import timegate_memento, timemap_page_records
from webarchiver.time import PROJECT_EPOCH_UTC, encode_project_second, unix_seconds


def _selection(
    capture_id: int,
    timestamp: int,
    *,
    original_url: str = "https://example.com/page",
):
    return SimpleNamespace(
        kind="get",
        capture=SimpleNamespace(id=capture_id),
        capture_second=timestamp,
        response_content_type="application/octet-stream",
        original_url=original_url,
    )


def test_timemap_reads_get_captures_only_and_uses_unix_cursor() -> None:
    records = [_selection(2, 200), _selection(3, 300)]
    with patch(
        "webarchiver.replay.memento_service.capture_lookup.get_capture_record_page",
        return_value=records,
    ) as page_lookup, patch(
        "webarchiver.replay.memento_service._timemap_after_capture_id",
        return_value=1,
    ):
        page = timemap_page_records(
            SimpleNamespace(),
            "https://example.com/page",
            page_limit=1,
            after=(100, 1),
        )

    page_lookup.assert_called_once_with(
        SimpleNamespace(),
        "https://example.com/page",
        after_capture_id=1,
        limit=2,
    )
    assert page["source"] == "get_captures"
    assert page["has_more"] is True
    assert page["mementos"][0]["capture_kind"] == "get"
    assert page["mementos"][0]["capture_id"] == "2"
    assert page["mementos"][0]["timestamp"] == 200
    assert "/render/200/https://example.com/page" in page["mementos"][0]["memento_url"]


def test_timemap_cdxj_records_resolve_capture_content_type_codes() -> None:
    record = _selection(3, 300)
    record.capture.content_type_code = 17
    record.capture.http_status = 206
    record.response_content_type = "text/html; charset=UTF-8"
    db = MagicMock()

    with patch(
        "webarchiver.replay.memento_service.capture_lookup.get_capture_record_page",
        return_value=[record],
    ):
        page = timemap_page_records(db, "https://example.com/page", page_limit=10, after=None)

    entry, capture = page["cdxj_mementos"][0]
    db.query.assert_not_called()
    assert entry["capture_id"] == "3"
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
    assert selected["capture_id"] == "8"
    assert selected["timestamp"] == 500


def test_timegate_returns_none_without_get_capture() -> None:
    with patch(
        "webarchiver.replay.memento_service.capture_lookup.nearest_get_capture",
        return_value=None,
    ):
        assert (
            timegate_memento(
                SimpleNamespace(),
                "https://example.com/missing",
                target_second=10,
            )
            is None
        )


def test_capture_id_time_is_serialized_as_utc() -> None:
    capture_id = pack_capture_id(encode_project_second(PROJECT_EPOCH_UTC) + 1, 0, 1)
    descriptor = memento_descriptor_for_capture(
        SimpleNamespace(
            id=capture_id,
            final_url_override=None,
        ),
        capture_kind="get",
        original_url="https://example.com/",
    )

    assert descriptor["timestamp"] == unix_seconds(PROJECT_EPOCH_UTC) + 1


def test_timemap_cursor_must_match_capture_id_second_and_slot() -> None:
    project_second = encode_project_second(PROJECT_EPOCH_UTC) + 7
    timestamp = unix_seconds(PROJECT_EPOCH_UTC) + 7
    capture_id = pack_capture_id(project_second, 0, 1)

    assert memento_service._timemap_after_capture_id(
        (timestamp, capture_id)
    ) == capture_id
    with pytest.raises(ValueError, match="invalid timemap cursor"):
        memento_service._timemap_after_capture_id((timestamp + 1, capture_id))
    with pytest.raises(ValueError, match="invalid timemap cursor"):
        memento_service._timemap_after_capture_id(
            (timestamp, pack_capture_id(project_second, 1, 1))
        )
