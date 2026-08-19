from __future__ import annotations

from collections import deque

from collections.abc import Mapping

from datetime import UTC, datetime, timedelta

from uuid import UUID

from aichiver.application.execution.periodic.scheduler import PeriodicScheduler

from aichiver.site_ai.extensions.periodic import PeriodicSelection

from aichiver.time import encode_project_second

_NOW = datetime(2026, 8, 17, 12, tzinfo=UTC)

_NOW_SECOND = encode_project_second(_NOW)


class _Result:
    def __init__(self, *, rows=(), scalar=None) -> None:
        self._rows = tuple(rows)
        self._scalar = scalar

    def mappings(self):
        return self

    def all(self):
        return list(self._rows)

    def one_or_none(self):
        if len(self._rows) > 1:
            raise AssertionError("expected at most one row")
        return self._rows[0] if self._rows else None

    def scalar_one_or_none(self):
        return self._scalar


class _Session:
    def __init__(self, results) -> None:
        self.results = deque(results)
        self.statements: list[object] = []
        self.rollbacks = 0

    def execute(self, statement):
        self.statements.append(statement)
        return self.results.popleft()

    def rollback(self) -> None:
        self.rollbacks += 1


def _row(
    plan_id: int,
    *,
    package_id: int = 7,
    task_name: str = "refresh",
    apex_id: int | None = None,
    next_run_at: datetime | None = None,
    schedule_version: int = 2,
    token: UUID | None = None,
) -> Mapping[str, object]:
    return {
        "plan_id": plan_id,
        "schedule_version": schedule_version,
        "enabled": True,
        "next_run_at": next_run_at or (_NOW - timedelta(seconds=1)),
        "site_ai_package_id": package_id,
        "task_name": task_name,
        "interval_seconds": 60,
        "apex_domain_id": apex_id,
        "last_settlement_token": token,
        "consecutive_failures": 1,
    }


def test_due_scan_builds_complete_selection_and_reserves_by_id() -> None:
    db = _Session(
        [
            _Result(rows=[_row(3), _row(9, apex_id=12)]),
            _Result(scalar=_NOW - timedelta(seconds=1)),
        ]
    )
    scheduler = PeriodicScheduler()

    selected = scheduler.reserve_next(  # type: ignore[arg-type]
        db,
        database_now=_NOW_SECOND,
    )

    assert isinstance(selected, PeriodicSelection)
    assert selected.plan_id == 3
    assert selected.site_ai_package_id == 7
    assert selected.task_name == "refresh"
    assert selected.apex_domain_id is None
    assert selected.schedule_version == 2
    assert selected.next_run_at == _NOW_SECOND - 1
    assert scheduler.reserved_plan_ids == (3,)
    assert db.rollbacks == 1
    sql = str(db.statements[0])
    assert "site_ai_packages.is_active IS true" in sql
    assert "LEFT OUTER JOIN apex_domains" in sql
    assert "apex_domains.status" in sql
    assert "crawl_plans.enabled IS true" in sql
    assert "ORDER BY crawl_plans.id ASC" in sql


def test_reserved_and_explicitly_excluded_ids_are_filtered_from_next_scan() -> None:
    first_db = _Session(
        [
            _Result(rows=[_row(3)]),
            _Result(scalar=_NOW),
        ]
    )
    scheduler = PeriodicScheduler()
    first = scheduler.reserve_next(  # type: ignore[arg-type]
        first_db,
        database_now=_NOW_SECOND,
    )
    assert first is not None

    second_db = _Session([_Result(), _Result()])
    assert (
        scheduler.reserve_next(  # type: ignore[arg-type]
            second_db,
            database_now=_NOW_SECOND,
            exclude_ids={8},
        )
        is None
    )
    sql = str(second_db.statements[0])
    assert "crawl_plans.id NOT IN" in sql
    assert scheduler.reserved_plan_ids == (3,)


def test_readback_returns_exact_row_or_absence_without_releasing() -> None:
    scheduler = PeriodicScheduler()
    selection = PeriodicSelection(
        plan_id=3,
        schedule_version=2,
        enabled=True,
        next_run_at=_NOW_SECOND - 1,
        site_ai_package_id=7,
        task_name="refresh",
        interval_seconds=60,
        apex_domain_id=None,
        last_settlement_token=None,
        consecutive_failures=1,
        settlement_token=UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),
    )
    db = _Session([_Result(rows=[_row(3)])])

    snapshot = scheduler.readback(db, selection)  # type: ignore[arg-type]
    assert snapshot == selection.baseline()
    assert db.rollbacks == 1

    missing = _Session([_Result()])
    assert scheduler.readback(missing, selection) is None  # type: ignore[arg-type]
    assert missing.rollbacks == 1


def test_status_tracks_future_wakeup_in_project_seconds() -> None:
    future = _NOW + timedelta(seconds=25)
    db = _Session([_Result(), _Result(scalar=future)])
    scheduler = PeriodicScheduler()

    assert (
        scheduler.reserve_next(db, database_now=_NOW_SECOND)  # type: ignore[arg-type]
        is None
    )
    assert scheduler.seconds_until_wakeup(now=_NOW) == 25
    assert scheduler.status() == {
        "profile": "periodic-scheduler-status-v1",
        "source": "process_local_reservations",
        "reserved_count": 0,
        "reserved_plan_ids": [],
        "has_enabled_plans": True,
        "next_run_at": _NOW_SECOND + 25,
        "last_database_now": _NOW_SECOND,
    }
