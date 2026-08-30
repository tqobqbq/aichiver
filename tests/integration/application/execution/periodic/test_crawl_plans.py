from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import Engine, update
from sqlalchemy.orm import Session

from aichiver.application.execution.periodic.runner import (
    PeriodicTaskRunner,
)
from aichiver.application.execution.periodic.scheduler import PeriodicScheduler
from aichiver.db.models import ApexDomain, CrawlPlan, SiteAiPackage
from aichiver.site_ai.runtime.protocol.codec import encode_operation_result
from aichiver.site_ai.runtime.protocol.results import PeriodicResult
from aichiver.time import encode_project_second

_NOW = datetime(2026, 8, 17, 12, tzinfo=UTC)
_NOW_SECOND = encode_project_second(_NOW)


@pytest.fixture()
def db(postgres_database_engine: Engine) -> Iterable[Session]:
    with Session(postgres_database_engine, expire_on_commit=False) as session:
        session.add_all(
            [
                SiteAiPackage(id=0, is_active=True),
                SiteAiPackage(
                    id=7,
                    is_active=True,
                    current_commit_oid="package-7-commit",
                ),
                SiteAiPackage(id=8, is_active=False),
            ]
        )
        session.commit()
        yield session


def _apex(db: Session, *, identifier: int = 11) -> ApexDomain:
    apex = ApexDomain(
        id=identifier,
        apex_hostname=f"site-{identifier}.example",
        site_ai_package_id=0,
    )
    db.add(apex)
    db.commit()
    return apex


def _plan(
    db: Session,
    *,
    identifier: int,
    package_id: int = 7,
    task_name: str = "refresh",
    apex_id: int | None = None,
    enabled: bool = True,
    next_run_at: datetime | None = None,
    schedule_version: int = 0,
) -> CrawlPlan:
    plan = CrawlPlan(
        id=identifier,
        site_ai_package_id=package_id,
        apex_domain_id=apex_id,
        task_name=task_name,
        interval_seconds=60,
        enabled=enabled,
        next_run_at=next_run_at or (_NOW - timedelta(seconds=1)),
        schedule_version=schedule_version,
        consecutive_failures=0,
    )
    db.add(plan)
    db.commit()
    return plan


class _Worker:
    def __init__(
        self,
        actions: Iterable[
            object | BaseException | Callable[[Mapping[str, object]], object]
        ],
    ) -> None:
        self.actions = deque(actions)
        self.calls: list[dict[str, object]] = []

    def execute(self, envelope: Mapping[str, object]) -> object:
        copied = dict(envelope)
        copied["payload"] = dict(envelope["payload"])  # type: ignore[arg-type]
        self.calls.append(copied)
        action = self.actions.popleft()
        if isinstance(action, BaseException):
            raise action
        if callable(action):
            return action(envelope)
        return action


class _RemoteFailure(RuntimeError):
    def __init__(self, error_kind: str, message: str) -> None:
        self.error_kind = error_kind
        self.worker_message = message
        super().__init__(f"{error_kind}: {message}")


def _result(outcome: str = "committed") -> dict[str, object]:
    return encode_operation_result(PeriodicResult(outcome))  # type: ignore[arg-type]


def test_scheduler_selects_active_package_plans_by_id_and_reserves_them(
    db: Session,
) -> None:
    apex = _apex(db)
    _plan(db, identifier=30, package_id=8, task_name="inactive-owner")
    _plan(db, identifier=20, apex_id=apex.id, task_name="apex-refresh")
    _plan(db, identifier=10, task_name="package-refresh")
    _plan(db, identifier=40, task_name="disabled", enabled=False)
    _plan(
        db,
        identifier=50,
        task_name="future",
        next_run_at=_NOW + timedelta(hours=1),
    )

    scheduler = PeriodicScheduler()
    first = scheduler.reserve_next(db, database_now=_NOW_SECOND)
    second = scheduler.reserve_next(db, database_now=_NOW_SECOND)
    exhausted = scheduler.reserve_next(db, database_now=_NOW_SECOND)

    assert first is not None
    assert first.plan_id == 10
    assert first.site_ai_package_id == 7
    assert first.apex_domain_id is None
    assert first.task_name == "package-refresh"
    assert second is not None
    assert second.plan_id == 20
    assert second.apex_domain_id == apex.id
    assert exhausted is None
    assert scheduler.reserved_plan_ids == (10, 20)
    assert first.settlement_token != second.settlement_token
    assert first.settlement_token != first.last_settlement_token


def test_scheduler_readback_uses_only_the_authoritative_plan_row(db: Session) -> None:
    plan = _plan(db, identifier=10)
    scheduler = PeriodicScheduler()
    selection = scheduler.reserve_next(db, database_now=_NOW_SECOND)
    assert selection is not None

    baseline = scheduler.readback(db, selection)
    assert baseline == selection.baseline()

    plan.schedule_version = 1
    plan.last_settlement_token = selection.settlement_token
    db.commit()
    committed = scheduler.readback(db, selection)
    assert committed is not None
    assert committed.schedule_version == 1
    assert committed.last_settlement_token == selection.settlement_token

    db.delete(plan)
    db.commit()
    assert scheduler.readback(db, selection) is None


def test_runner_dispatches_periodic_operation_without_router(db: Session) -> None:
    apex = _apex(db)
    _plan(db, identifier=10, apex_id=apex.id, task_name="discover-new")
    worker = _Worker([_result()])
    runner = PeriodicTaskRunner(operation_executor=worker)

    outcome = runner.run_next_due(db, database_now=_NOW_SECOND)

    assert outcome is not None
    assert outcome.status == "committed"
    assert outcome.worker_dispatched is True
    assert runner.scheduler.reserved_plan_ids == ()
    assert len(worker.calls) == 1
    envelope = worker.calls[0]
    assert envelope["operation"] == "periodic"
    payload = envelope["payload"]
    assert payload["plan_id"] == 10
    assert payload["site_ai_package_id"] == 7
    assert payload["apex_domain_id"] == apex.id
    assert payload["task_name"] == "discover-new"
    assert "entrypoint" not in payload


def test_worker_crash_retries_the_same_selection_and_token(db: Session) -> None:
    _plan(db, identifier=10)
    worker = _Worker([RuntimeError("lost result"), _result()])
    runner = PeriodicTaskRunner(operation_executor=worker)

    first = runner.run_next_due(db, database_now=_NOW_SECOND)
    assert first is not None
    assert first.status == "retry_pending"
    assert runner.pending_recovery_count == 1
    assert runner.scheduler.reserved_plan_ids == (10,)

    retried = runner.run_next_due(db, database_now=_NOW_SECOND)
    assert retried is not None
    assert retried.status == "committed"
    assert retried.worker_dispatched is True
    assert runner.pending_recovery_count == 0
    assert runner.scheduler.reserved_plan_ids == ()
    assert worker.calls[0]["trace_id"] == worker.calls[1]["trace_id"]
    assert (
        worker.calls[0]["payload"]["settlement_token"]
        == worker.calls[1]["payload"]["settlement_token"]
    )


def test_package_failure_is_proved_by_settlement_token_readback(db: Session) -> None:
    _plan(db, identifier=10)

    def settle_failure(envelope: Mapping[str, object]) -> object:
        payload = envelope["payload"]
        token = UUID(payload["settlement_token"])
        db.execute(
            update(CrawlPlan)
            .where(CrawlPlan.id == payload["plan_id"])
            .values(
                schedule_version=payload["schedule_version"] + 1,
                last_settlement_token=token,
                last_run_at=_NOW,
                next_run_at=_NOW + timedelta(seconds=60),
                consecutive_failures=1,
                last_error="RuntimeError: package failed",
            )
        )
        db.commit()
        raise _RemoteFailure("RuntimeError", "package failed")

    worker = _Worker([settle_failure])
    runner = PeriodicTaskRunner(operation_executor=worker)

    outcome = runner.run_next_due(db, database_now=_NOW_SECOND)

    assert outcome is not None
    assert outcome.status == "failed"
    assert outcome.worker_dispatched is True
    assert "package failed" in str(outcome.error)
    assert runner.scheduler.reserved_plan_ids == ()
    row = db.get(CrawlPlan, 10)
    assert row is not None
    assert row.schedule_version == 1
    assert row.last_settlement_token is not None


def test_changed_or_deleted_row_invalidates_a_lost_worker_selection(
    db: Session,
) -> None:
    plan = _plan(db, identifier=10)

    def invalidate(_envelope: Mapping[str, object]) -> object:
        plan.enabled = False
        plan.schedule_version = 1
        db.commit()
        raise RuntimeError("worker ended after an external edit")

    runner = PeriodicTaskRunner(operation_executor=_Worker([invalidate]))
    outcome = runner.run_next_due(db, database_now=_NOW_SECOND)

    assert outcome is not None
    assert outcome.status == "stale"
    assert runner.pending_recovery_count == 0
    assert runner.scheduler.reserved_plan_ids == ()


def test_scheduler_status_reports_project_second_wakeup(db: Session) -> None:
    _plan(
        db,
        identifier=10,
        next_run_at=_NOW + timedelta(seconds=30),
    )
    scheduler = PeriodicScheduler()

    assert scheduler.reserve_next(db, database_now=_NOW_SECOND) is None
    status = scheduler.status()
    assert status["has_enabled_plans"] is True
    assert status["next_run_at"] == _NOW_SECOND + 30
    assert scheduler.seconds_until_wakeup(now=_NOW) == 30
