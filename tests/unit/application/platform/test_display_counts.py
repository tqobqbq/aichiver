from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import patch

import pytest

from aichiver.application.platform.display_counts import (
    DISPLAY_COUNTS_TTL_SECONDS,
    DisplayCounts,
    DisplayCountsCache,
    compute_display_counts,
)


class _Row:
    def __init__(self, values: tuple[int | None, ...]) -> None:
        self.values = values

    def one(self) -> tuple[int | None, ...]:
        return self.values


class _CountingDb:
    """Record every statement so a single round trip stays observable."""

    def __init__(self, values: tuple[int | None, ...] = (5, 8, 2, 1, 3, 2, 4, 6)) -> None:
        self.values = values
        self.statements: list[str] = []

    def execute(self, statement: object) -> _Row:
        self.statements.append(str(statement))
        return _Row(self.values)

    def query(self, *_models: object) -> object:
        raise AssertionError("display counts issued a second aggregate query")


def _counts(**overrides: object) -> DisplayCounts:
    fields = {
        "computed_at": datetime(2026, 9, 19, 12, tzinfo=UTC),
        "frontier_estimated_total": 5,
        "package_total": 8,
        "ready_package_count": 2,
        "waiting_package_count": 1,
        "modifying_package_count": 3,
        "unavailable_package_count": 2,
        "waiting_apex_count": 4,
        "unfinished_job_count": 6,
    }
    fields.update(overrides)
    return DisplayCounts(**fields)  # type: ignore[arg-type]


def test_every_display_count_arrives_in_one_round_trip() -> None:
    db = _CountingDb()

    counts = compute_display_counts(db)  # type: ignore[arg-type]

    assert len(db.statements) == 1
    assert counts.frontier_estimated_total == 5
    assert counts.package_total == 8
    assert counts.ready_package_count == 2
    assert counts.waiting_package_count == 1
    assert counts.modifying_package_count == 3
    assert counts.unavailable_package_count == 2
    assert counts.waiting_apex_count == 4
    assert counts.unfinished_job_count == 6
    assert counts.computed_at.tzinfo is not None


def test_the_aggregate_reads_only_display_tables_and_never_queue_state() -> None:
    db = _CountingDb()

    compute_display_counts(db)  # type: ignore[arg-type]

    statement = db.statements[0]
    assert "get_urls" in statement
    assert "get_url_states" not in statement
    assert "pg_catalog.pg_class" in statement
    assert "FROM get_urls" not in statement
    assert "site_ai_packages" in statement
    assert "apex_domains" in statement
    assert "authoring_workflows" in statement
    assert "FOR UPDATE" not in statement
    assert "crawl_plans" not in statement
    assert "sweep_state" not in statement


def test_the_payload_reports_the_measurement_instant_not_the_request() -> None:
    payload = _counts().to_payload()

    assert payload == {
        "computed_at": 1_789_819_200,
        "frontier": {"estimated_total": 5},
        "site_ai_packages": {
            "total": 8,
            "ready": 2,
            "waiting": 1,
            "modifying": 3,
            "unavailable": 2,
            "waiting_apex": 4,
        },
        "authoring_workflows": {"unfinished": 6},
    }


def test_missing_statistics_remain_unknown_instead_of_zero() -> None:
    db = _CountingDb((None, 8, 2, 1, 3, 2, 4, 6))

    counts = compute_display_counts(db)  # type: ignore[arg-type]

    assert counts.frontier_estimated_total is None
    assert counts.to_payload()["frontier"] == {"estimated_total": None}


def test_a_repeat_read_inside_the_window_does_not_aggregate_again() -> None:
    cache = DisplayCountsCache(ttl_seconds=60.0)
    first = _counts()
    db = _CountingDb()

    with patch(
        "aichiver.application.platform.display_counts.compute_display_counts",
        side_effect=[first, _counts(frontier_estimated_total=99)],
    ) as aggregate:
        assert cache.read(db) is first  # type: ignore[arg-type]
        assert cache.read(db) is first  # type: ignore[arg-type]

    aggregate.assert_called_once_with(db)


def test_an_explicit_refresh_aggregates_again_and_restarts_the_window() -> None:
    cache = DisplayCountsCache(ttl_seconds=60.0)
    first = _counts()
    second = _counts(frontier_estimated_total=99)
    db = _CountingDb()

    with patch(
        "aichiver.application.platform.display_counts.compute_display_counts",
        side_effect=[first, second],
    ) as aggregate:
        assert cache.read(db) is first  # type: ignore[arg-type]
        assert cache.read(db, refresh=True) is second  # type: ignore[arg-type]
        assert cache.read(db) is second  # type: ignore[arg-type]

    assert aggregate.call_count == 2


def test_an_expired_window_aggregates_again() -> None:
    cache = DisplayCountsCache(ttl_seconds=60.0)
    first = _counts()
    second = _counts(frontier_estimated_total=99)
    db = _CountingDb()
    clock = iter([0.0, 61.0, 61.0])

    with (
        patch(
            "aichiver.application.platform.display_counts.compute_display_counts",
            side_effect=[first, second],
        ),
        patch(
            "aichiver.application.platform.display_counts.monotonic",
            side_effect=lambda: next(clock),
        ),
    ):
        assert cache.read(db) is first  # type: ignore[arg-type]
        assert cache.read(db) is second  # type: ignore[arg-type]




def test_the_default_window_is_one_short_minute() -> None:
    assert DISPLAY_COUNTS_TTL_SECONDS == pytest.approx(60.0)
