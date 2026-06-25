from datetime import UTC, datetime

from webarchiver.replay.memento_profiles import (
    lookup_profile_from_entries,
    select_timegate_memento,
    temporal_coverage_profile_from_entries,
    timegate_preview_from_entries,
)


def _entry(capture_kind: str, capture_id: int, memento_datetime: str) -> dict[str, object]:
    return {
        "capture_kind": capture_kind,
        "capture_id": capture_id,
        "datetime": memento_datetime,
        "memento_url": f"/api/replay/{capture_kind}/{capture_id}/render",
    }


def test_select_timegate_memento_chooses_nearest_datetime() -> None:
    earlier = _entry("get", 7, "Mon, 11 May 2026 09:00:00 GMT")
    later = _entry("post", 8, "Mon, 11 May 2026 11:00:00 GMT")

    selected = select_timegate_memento(
        [earlier, later],
        requested_datetime=datetime(2026, 5, 11, 10, 45, tzinfo=UTC),
    )

    assert selected == later


def test_lookup_profile_shapes_memento_lookup_keys_without_payload_details() -> None:
    entries = [
        _entry("get", 7, "Mon, 11 May 2026 09:00:00 GMT"),
        _entry("post", 8, "Mon, 11 May 2026 11:00:00 GMT"),
    ]

    profile = lookup_profile_from_entries(
        "https://www.example.com/path/page?a=1&b=2",
        requested_datetime=datetime(2026, 5, 11, 9, 15, tzinfo=UTC),
        entries=entries,
        source="unit",
        index_source="memory",
        limitations=["metadata_only"],
    )

    assert profile["urlkey"] == "com,example,www)/path/page?a=1&b=2"
    assert profile["requested_timestamp"] == "20260511091500"
    assert profile["capture_kind_counts"] == {"get": 1, "post": 1}
    assert profile["nearest_memento"] == {
        "capture_kind": "get",
        "capture_id": 7,
        "datetime": "Mon, 11 May 2026 09:00:00 GMT",
        "memento_url": "/api/replay/get/7/render",
        "lookup_key": "com,example,www)/path/page?a=1&b=2 20260511090000",
    }
    assert profile["latest_memento"]["lookup_key"] == "com,example,www)/path/page?a=1&b=2 20260511110000"
    assert profile["raw_url_persisted"] is False
    assert profile["payload_bytes_returned"] is False


def test_timegate_preview_returns_none_without_dated_mementos() -> None:
    assert (
        timegate_preview_from_entries(
            "https://example.com",
            requested_datetime=None,
            entries=[{"capture_kind": "get", "capture_id": 1}],
            source="unit",
            index_source="memory",
            limitations=[],
        )
        is None
    )


def test_temporal_coverage_profile_summarizes_gap_buckets() -> None:
    entries = [
        _entry("get", 7, "Mon, 11 May 2026 09:00:00 GMT"),
        _entry("post", 8, "Mon, 12 May 2026 09:00:00 GMT"),
        _entry("get", 9, "Mon, 25 May 2026 09:00:00 GMT"),
    ]

    profile = temporal_coverage_profile_from_entries(
        "https://example.com/page?token=secret",
        stale_gap_days=7,
        entries=entries,
        source="unit",
        index_source="memory",
        limitations=["metadata_only"],
    )

    assert profile["urlkey"] == "com,example)/page"
    assert profile["capture_count"] == 3
    assert profile["dated_capture_count"] == 3
    assert profile["gap_summary"]["gap_bucket_counts"] == {"0_1_days": 1, "over_threshold": 1}
    assert profile["gap_summary"]["stale_gap_count"] == 1
    assert profile["coverage_status"] == "stale_gaps_present"
