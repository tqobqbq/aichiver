from __future__ import annotations

from collections import deque
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
import time

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from aichiver.crawl.periodic.runner import PeriodicTaskRunner
from aichiver.db.models import ApexDomain, CrawlPlan, SiteAiPackage
from aichiver.packages.contracts import PackageCallFailed, PackageCallTimedOut
from tests.helpers.crawl import HeldLeadership

_NOW = datetime.now(UTC).replace(microsecond=0)


@pytest.fixture()
def db(postgres_database_engine: Engine) -> Iterable[Session]:
    with Session(postgres_database_engine, expire_on_commit=False) as session:
        session.add_all(
            [
                SiteAiPackage(id=0),
                SiteAiPackage(
                    id=7,
                    current_commit_oid="package-7-commit",
                ),
                SiteAiPackage(id=8),
            ]
        )
        session.commit()
        yield session


def _apex(db: Session, *, identifier: int = 11, package_id: int = 7) -> ApexDomain:
    apex = ApexDomain(
        id=identifier,
        apex_hostname=f"site-{identifier}.example",
        site_ai_package_id=package_id,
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


class _Runtime:
    def __init__(self, actions: Iterable[object]) -> None:
        self.actions = deque(actions)
        self.calls = []

    def call(self, package_id, entry, function_name, kwargs, *, timeout=None, deadline_monotonic=None, observations=None):
        self.calls.append((package_id, entry, function_name, kwargs, timeout))
        action = self.actions.popleft()
        if isinstance(action, BaseException):
            raise action
        return action() if callable(action) else action


def test_runner_selects_due_plans_of_active_owners_by_id(db: Session) -> None:
    apex = _apex(db)
    _plan(db, identifier=30, package_id=8, task_name="inactive_owner")
    _plan(db, identifier=20, apex_id=apex.id, task_name="apex_refresh")
    _plan(db, identifier=10, task_name="package_refresh")
    _plan(db, identifier=40, task_name="disabled", enabled=False)
    _plan(db, identifier=50, task_name="future", next_run_at=_NOW + timedelta(hours=1))
    runtime = _Runtime([None, None])
    runner = PeriodicTaskRunner(leadership=HeldLeadership(), package_runtime=runtime)

    first = runner.run_next_due(db)
    second = runner.run_next_due(db)

    assert (first.plan_id, first.apex_domain_id, first.task_name) == (10, None, "package_refresh")
    assert (second.plan_id, second.apex_domain_id) == (20, apex.id)
    assert runner.run_next_due(db) is None
    assert [call[2:4] for call in runtime.calls] == [("package_refresh", {}), ("apex_refresh", {"apex_id": apex.id})]


def test_a_plan_whose_apex_is_routed_elsewhere_neither_runs_nor_blocks_later_plans(db: Session) -> None:
    # Routing calls such a plan "unavailable": selected first by id, it would stall every later plan.
    moved = _apex(db, identifier=12, package_id=0)
    _plan(db, identifier=10, apex_id=moved.id, task_name="moved_refresh")
    _plan(db, identifier=20, task_name="package_refresh")
    runtime = _Runtime([None])
    runner = PeriodicTaskRunner(leadership=HeldLeadership(), package_runtime=runtime)

    assert runner.run_next_due(db).plan_id == 20
    assert runner.run_next_due(db) is None
    assert [call[2] for call in runtime.calls] == ["package_refresh"]


@pytest.mark.parametrize(
    "failure",
    [RuntimeError("lost Cell connection"), PackageCallFailed("RuntimeError", "package failed")],
)
def test_failed_package_call_advances_the_plan_once(db: Session, failure: Exception) -> None:
    _plan(db, identifier=10)
    runtime = _Runtime([failure])
    runner = PeriodicTaskRunner(leadership=HeldLeadership(), package_runtime=runtime)

    assert runner.run_next_due(db).status == "failed"

    db.expire_all()
    row = db.get(CrawlPlan, 10)
    assert (row.schedule_version, row.consecutive_failures) == (1, 1)
    assert str(failure) in row.last_error
    assert len(runtime.calls) == 1


@pytest.mark.parametrize("started", [False, True])
def test_deadline_advances_plan_only_if_execution_started(db: Session, started: bool) -> None:
    plan = _plan(db, identifier=10)
    original_due = plan.next_run_at
    deadline = time.monotonic() + 10

    def expire(*args, deadline_monotonic, observations):
        assert deadline_monotonic == deadline
        observations.started = started
        raise PackageCallTimedOut("deadline expired")

    runner = PeriodicTaskRunner(leadership=HeldLeadership(), package_runtime=SimpleNamespace(call=expire))
    result = runner.run_next_due(db, deadline_monotonic=deadline)
    assert result.status == ("failed" if started else "stale")
    db.refresh(plan)
    assert plan.schedule_version == plan.consecutive_failures == int(started)
    assert (plan.last_run_at is not None) is started
    if started:
        assert "deadline expired" in plan.last_error
        assert plan.next_run_at > original_due
    else:
        assert plan.last_error is None
        assert plan.next_run_at == original_due


def test_concurrent_plan_edit_is_not_overwritten_after_the_package_returns(db: Session) -> None:
    plan = _plan(db, identifier=10)

    def change_plan():
        plan.enabled = False
        plan.schedule_version = 1
        db.commit()

    runner = PeriodicTaskRunner(leadership=HeldLeadership(), package_runtime=_Runtime([change_plan]))

    assert runner.run_next_due(db).status == "stale"

    db.expire_all()
    row = db.get(CrawlPlan, 10)
    assert (row.enabled, row.schedule_version) == (False, 1)
