from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from webarchiver.application.crawl_plans import (
    PlanEntrypointError,
    PlanRoutingUnavailable,
    PlanRunner,
    PlanSettlementIndeterminate,
    normalize_entrypoint,
    pause_plans,
    register_plan,
)
from webarchiver.application.plan_scheduler import ActivePlanScheduler
from webarchiver.db.models import ApexDomain, Base, CrawlPlan, SiteAiPackage
from webarchiver.route_packages.gates import (
    GLOBAL_EXECUTION_GATE,
    ExecutionGateQuarantine,
    InProcessGateBackend,
)
from webarchiver.route_packages.routing import (
    RouteAdmissionController,
    RouteDecision,
    RouteState,
)
from webarchiver.site_ai.db_broker import CommitOutcomeUnknown
from webarchiver.site_ai.package_execution import RuntimeSnapshotResolutionUnknown
from webarchiver.site_ai.router_runtime import RouterExecutionResult


@pytest.fixture()
def db() -> Iterable[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session = Session(engine)
    session.add_all(
        [
            SiteAiPackage(id=0, status="active"),
            SiteAiPackage(id=7, status="active"),
            SiteAiPackage(id=8, status="updating"),
        ]
    )
    session.commit()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _apex(db: Session, *, package_id: int = 7) -> ApexDomain:
    row = ApexDomain(
        apex_hostname=f"site-{db.query(ApexDomain).count()}.example",
        site_ai_package_id=package_id,
    )
    db.add(row)
    db.commit()
    return row


def _plan(
    db: Session,
    apex: ApexDomain,
    *,
    entrypoint: str = "nightly.refresh",
    interval_seconds: int | None = None,
    now: datetime | None = None,
) -> CrawlPlan:
    row = register_plan(
        db,
        apex_domain_id=int(apex.id),
        entrypoint=entrypoint,
        interval_seconds=interval_seconds,
        now=now or datetime.now(UTC) - timedelta(seconds=1),
        rng=SimpleNamespace(random=lambda: 0.0),
    )
    db.commit()
    return row


def _state(
    apex_id: int,
    *,
    current: int = 7,
    pending: int | None = None,
    waiting: bool = False,
    status: str = "active",
    revision: str | None = "snapshot-a",
) -> RouteState[object]:
    return RouteState(
        apex_id=apex_id,
        current_package_id=current,
        pending_package_id=pending,
        waiting=waiting,
        package_status=status,
        runtime_revision=revision,
        runtime_snapshot=(object() if revision is not None else None),
    )


class _Reader:
    def __init__(self, values: Iterable[RouteState[object] | BaseException]) -> None:
        self._values = iter(values)
        self.calls = 0

    def read(self, apex_id: int) -> RouteState[object]:
        self.calls += 1
        value = next(self._values)
        if isinstance(value, BaseException):
            raise value
        assert value.apex_id == apex_id
        return value


class _Execution:
    def __init__(self, db: Session | None = None, failure: Exception | None = None) -> None:
        self.db = db
        self.calls: list[tuple[int, dict[str, object]]] = []
        self.admitted = []
        self.failure = failure
        self.admissions = None

    def execute_admitted(self, admission, request, *, before_commit=None):
        package_id = int(admission.package_id)
        self.admitted.append(admission)
        self.calls.append((package_id, dict(request)))
        if self.failure is not None:
            raise self.failure
        if before_commit is not None:
            if self.db is None:
                raise RuntimeError("test router has no transaction")
            before_commit(_FakeTransaction(self.db), None)
        if self.db is not None:
            self.db.commit()
        return RouterExecutionResult(package_id=package_id, value=None)


class _FakeTransaction:
    def __init__(self, db: Session) -> None:
        self.db = db

    def platform_execute(self, statement, parameters):
        assert "UPDATE ONLY public.crawl_plans" in str(statement)
        row = self.db.get(CrawlPlan, int(parameters["plan_id"]))
        matches = row is not None and (
            row.apex_domain_id == parameters["apex_domain_id"]
            and row.entrypoint == parameters["entrypoint"]
            and row.status == parameters["expected_status"]
            and _utc(row.next_run_at) == _utc(parameters["expected_next_run_at"])
            and row.interval_seconds == parameters["interval_seconds"]
            and row.consecutive_failures == parameters["consecutive_failures"]
        )
        if matches:
            row.status = parameters["new_status"]
            row.next_run_at = parameters["new_next_run_at"]
            row.last_run_at = parameters["last_run_at"]
            row.consecutive_failures = 0
            row.last_error = None
            self.db.flush()
        return SimpleNamespace(rowcount=1 if matches else 0, close=lambda: None)


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _runner(
    reader: _Reader,
    execution: _Execution,
    *,
    backend: InProcessGateBackend | None = None,
    scheduler: ActivePlanScheduler | None = None,
    plan_budget=None,
) -> PlanRunner:
    execution.admissions = RouteAdmissionController(
        backend=backend or InProcessGateBackend(),
        reader=reader,
        quarantine=ExecutionGateQuarantine(),
    )
    return PlanRunner(
        package_execution=execution,
        scheduler=scheduler,
        settings_provider=lambda: SimpleNamespace(
            plan_degraded_after=2,
            plan_failure_retry_seconds=60,
        ),
        plan_budget=plan_budget,
    )


def test_entrypoint_is_a_bounded_logical_name_not_a_file_function() -> None:
    assert normalize_entrypoint("nightly.refresh") == "nightly.refresh"
    assert normalize_entrypoint("feed.py:still-just-data") == "feed.py:still-just-data"
    for value in ("", " padded", "line\nbreak", "x" * 201, None):
        with pytest.raises(PlanEntrypointError):
            normalize_entrypoint(value)


def test_registration_identity_is_apex_plus_entrypoint(db: Session) -> None:
    first_apex = _apex(db)
    second_apex = _apex(db)
    first = _plan(db, first_apex, entrypoint="refresh")
    same = register_plan(
        db,
        apex_domain_id=first_apex.id,
        entrypoint="refresh",
    )
    second = _plan(db, second_apex, entrypoint="refresh")

    assert same.id == first.id
    assert second.id != first.id
    assert pause_plans(db, apex_domain_id=first_apex.id) == 1
    assert db.get(CrawlPlan, first.id).status == "paused"
    assert db.get(CrawlPlan, second.id).status == "active"


def test_global_maintenance_happens_before_plan_selection(db: Session) -> None:
    apex = _apex(db)
    plan = _plan(db, apex)
    backend = InProcessGateBackend()
    exclusive = backend.acquire_exclusive(GLOBAL_EXECUTION_GATE, timeout=0)
    assert exclusive is not None
    reader = _Reader([])
    scheduler = ActivePlanScheduler()
    runner = _runner(reader, _Execution(), backend=backend, scheduler=scheduler)
    try:
        assert runner.run_next_due(db) is None
    finally:
        exclusive.release()

    assert reader.calls == 0
    assert scheduler.status()["scan_id"] == 0
    assert db.get(CrawlPlan, plan.id).last_run_at is None


@pytest.mark.parametrize(
    "route_state",
    [
        {"waiting": True, "status": "active", "revision": None},
        {"waiting": False, "status": "updating", "revision": None},
        {"waiting": False, "status": "active", "revision": None},
    ],
    ids=("waiting", "updating", "snapshot-unavailable"),
)
def test_waiting_or_updating_cancels_without_attempt_and_advances_round_cursor(
    db: Session,
    route_state: dict[str, object],
) -> None:
    apex = _apex(db)
    plan = _plan(db, apex)
    state = _state(apex.id, **route_state)
    router = _Execution(db)
    scheduler = ActivePlanScheduler()
    runner = _runner(_Reader([state]), router, scheduler=scheduler)

    outcome = runner.run_next_due(db)

    assert outcome is not None and outcome.status == "cancelled"
    assert router.calls == []
    row = db.get(CrawlPlan, plan.id)
    assert row.status == "active"
    assert row.last_run_at is None
    assert row.consecutive_failures == 0
    assert scheduler.status()["completion_cursor"] == plan.id

    # The same plan is not selected again in the same fixed-tail round.
    assert runner.run_next_due(db) is None
    assert scheduler.status()["last_completed_cursor"] == plan.id


def test_lost_global_lease_makes_cancellation_indeterminate(
    db: Session,
) -> None:
    apex = _apex(db)
    plan = _plan(db, apex)
    scheduler = ActivePlanScheduler()
    execution = _Execution(db)
    runner = _runner(_Reader([]), execution, scheduler=scheduler)

    class LostCancellationScope:
        can_select = True

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return None

        def admit(self, apex_id):
            assert apex_id == apex.id
            return SimpleNamespace(
                decision=RouteDecision.CANCELLED,
                package_id=7,
                reason=SimpleNamespace(value="waiting"),
            )

        @staticmethod
        def assert_active() -> None:
            raise OSError("global gate control connection was lost")

    class LostCancellationController:
        @staticmethod
        def selection_scope(*, global_scope=None):
            assert global_scope is None
            return LostCancellationScope()

    execution.admissions = LostCancellationController()

    with pytest.raises(
        PlanRoutingUnavailable,
        match="lost its global execution authorization",
    ):
        runner.run_next_due(db)

    db.expire_all()
    row = db.get(CrawlPlan, plan.id)
    assert row.last_run_at is None
    assert row.consecutive_failures == 0
    assert scheduler.status()["completion_cursor"] == 0
    assert scheduler.status()["retry_count"] == 1


def test_runnable_plan_uses_current_package_and_logical_request(db: Session) -> None:
    apex = _apex(db)
    plan = _plan(db, apex, entrypoint="catalog.incremental")
    state = _state(apex.id, current=7)
    router = _Execution(db)
    runner = _runner(_Reader([state, state]), router)

    outcome = runner.run_next_due(db)

    assert outcome is not None
    assert outcome.status == "completed"
    assert outcome.package_id == 7
    assert router.calls == [
        (
            7,
            {
                "kind": "plan",
                "entrypoint": "catalog.incremental",
                "plan_id": plan.id,
                "apex_domain_id": apex.id,
                "apex_hostname": apex.apex_hostname,
                "budget": {"max_fetches": 200, "max_seconds": 300.0},
            },
        )
    ]
    assert router.admitted[0].state is state
    assert db.get(CrawlPlan, plan.id).status == "done"


@pytest.mark.parametrize(
    "budget",
    (
        {},
        {"max_fetches": 0, "max_seconds": 1.0},
        {"max_fetches": True, "max_seconds": 1.0},
        {"max_fetches": 1, "max_seconds": 0},
        {"max_fetches": 1, "max_seconds": float("nan")},
        {"max_fetches": 10001, "max_seconds": 1.0},
        {"max_fetches": 1, "max_seconds": 86401.0},
        {"max_fetches": 1, "max_seconds": 1.0, "extra": 1},
    ),
)
def test_plan_budget_is_bounded_and_exact(budget) -> None:
    with pytest.raises(ValueError, match="plan_budget"):
        _runner(_Reader([]), _Execution(), plan_budget=budget)


def test_plan_budget_is_host_owned_and_copied_per_request(db: Session) -> None:
    apex = _apex(db)
    plan = _plan(db, apex, entrypoint="catalog.incremental")
    state = _state(apex.id, current=7)
    source = {"max_fetches": 3, "max_seconds": 4}
    router = _Execution(db)
    runner = _runner(_Reader([state, state]), router, plan_budget=source)
    source["max_fetches"] = 9999

    outcome = runner.run_next_due(db)

    assert outcome is not None
    assert router.calls[0][1]["budget"] == {
        "max_fetches": 3,
        "max_seconds": 4.0,
    }
    # The request contains a fresh nested mapping, not the constructor input.
    assert router.calls[0][1]["budget"] is not source


def test_indeterminate_route_retries_same_selection_without_advancing(db: Session) -> None:
    apex = _apex(db)
    plan = _plan(db, apex)
    state = _state(apex.id)
    reader = _Reader(
        [
            RuntimeSnapshotResolutionUnknown(
                "runtime snapshot read outcome is unknown"
            ),
            state,
            state,
        ]
    )
    router = _Execution(db)
    scheduler = ActivePlanScheduler()
    runner = _runner(reader, router, scheduler=scheduler)

    assert runner.run_next_due(db) is None
    assert scheduler.status()["completion_cursor"] == 0
    assert scheduler.status()["retry_count"] == 1
    assert db.get(CrawlPlan, plan.id).last_run_at is None

    outcome = runner.run_next_due(db)
    assert outcome is not None and outcome.status == "completed"
    assert scheduler.status()["completion_cursor"] == plan.id
    assert len(router.calls) == 1


def test_commit_outcome_unknown_retries_selection_without_advancing(db: Session) -> None:
    apex = _apex(db)
    plan = _plan(db, apex)
    state = _state(apex.id)

    class UnknownCommit(_Execution):
        def execute_admitted(self, admission, request, *, before_commit=None):
            assert before_commit is not None
            before_commit(_FakeTransaction(self.db), None)
            self.db.rollback()
            raise CommitOutcomeUnknown("commit acknowledgement was lost")

    router = UnknownCommit(db)
    scheduler = ActivePlanScheduler()
    runner = _runner(
        _Reader([state, state]),
        router,
        scheduler=scheduler,
    )

    with pytest.raises(PlanSettlementIndeterminate):
        runner.run_next_due(db)

    assert scheduler.status()["completion_cursor"] == 0
    assert scheduler.status()["retry_count"] == 1
    assert db.get(CrawlPlan, plan.id).status == "active"
    assert db.get(CrawlPlan, plan.id).last_run_at is None


def test_schedule_cas_conflict_rolls_back_authored_effects_and_completes_selection(
    db: Session,
) -> None:
    apex = _apex(db)
    plan = _plan(db, apex)
    original_next_run_at = _utc(plan.next_run_at)
    state = _state(apex.id)

    class ConflictingExecution(_Execution):
        def execute_admitted(self, admission, request, *, before_commit=None):
            self.admitted.append(admission)
            package = self.db.get(SiteAiPackage, int(admission.package_id))
            selected = self.db.get(CrawlPlan, int(request["plan_id"]))
            package.status = "updating"
            selected.next_run_at = original_next_run_at + timedelta(days=1)
            self.db.flush()
            try:
                assert before_commit is not None
                before_commit(_FakeTransaction(self.db), None)
            except BaseException:
                self.db.rollback()
                raise
            raise AssertionError("schedule conflict unexpectedly committed")

    scheduler = ActivePlanScheduler()
    runner = _runner(
        _Reader([state, state]),
        ConflictingExecution(db),
        scheduler=scheduler,
    )

    outcome = runner.run_next_due(db)

    assert outcome is not None
    assert outcome.status == "cancelled"
    assert outcome.error == "plan_changed_during_run"
    db.expire_all()
    assert db.get(SiteAiPackage, 7).status == "active"
    assert _utc(db.get(CrawlPlan, plan.id).next_run_at) == original_next_run_at
    assert scheduler.status()["completion_cursor"] == plan.id


def test_package_failure_settles_plan_failure(
    db: Session,
) -> None:
    apex = _apex(db)
    plan = _plan(db, apex)
    state = _state(apex.id)

    class FailingExecution(_Execution):
        def execute_admitted(self, admission, request, *, before_commit=None):
            raise ValueError("package failed")

    runner = _runner(_Reader([state, state]), FailingExecution())
    outcome = runner.run_next_due(db)

    assert outcome is not None and outcome.status == "failed"
    db.expire_all()
    row = db.get(CrawlPlan, plan.id)
    assert row.status == "active"
    assert row.consecutive_failures == 1
    assert row.last_error == "ValueError: package failed"


def test_package_lease_loss_prevents_failure_settlement_and_cursor_advance(
    db: Session,
) -> None:
    apex = _apex(db)
    plan = _plan(db, apex)
    state = _state(apex.id)
    scheduler = ActivePlanScheduler()

    class LeaseLosingExecution(_Execution):
        def execute_admitted(self, admission, request, *, before_commit=None):
            lease = admission._package_lease
            assert lease is not None
            lease.release()
            raise ValueError("package failed after its gate connection was lost")

    runner = _runner(
        _Reader([state, state]),
        LeaseLosingExecution(),
        scheduler=scheduler,
    )

    with pytest.raises(
        PlanSettlementIndeterminate,
        match="package authorization was lost",
    ):
        runner.run_next_due(db)

    db.expire_all()
    row = db.get(CrawlPlan, plan.id)
    assert row.status == "active"
    assert row.last_run_at is None
    assert row.consecutive_failures == 0
    assert row.last_error is None
    assert scheduler.status()["completion_cursor"] == 0
    assert scheduler.status()["retry_count"] == 1


def test_scheduler_advances_only_a_contiguous_completed_prefix(db: Session) -> None:
    apex = _apex(db)
    first = _plan(db, apex, entrypoint="first")
    second = _plan(db, apex, entrypoint="second")
    scheduler = ActivePlanScheduler()
    selected_first = scheduler.select(db)
    selected_second = scheduler.select(db)
    assert selected_first is not None and selected_first.plan_id == first.id
    assert selected_second is not None and selected_second.plan_id == second.id

    scheduler.complete(selected_second)
    assert scheduler.status()["completion_cursor"] == 0
    scheduler.complete(selected_first)
    assert scheduler.status()["completion_cursor"] == second.id


def test_fixed_round_tail_defers_new_plan_to_the_next_round(db: Session) -> None:
    apex = _apex(db)
    first = _plan(db, apex, entrypoint="first")
    scheduler = ActivePlanScheduler()
    selected = scheduler.select(db)
    assert selected is not None and selected.plan_id == first.id

    second = _plan(db, apex, entrypoint="second")
    db.get(CrawlPlan, first.id).status = "done"
    db.commit()
    scheduler.complete(selected)
    assert scheduler.select(db) is None
    next_round = scheduler.select(db)
    assert next_round is not None and next_round.plan_id == second.id
