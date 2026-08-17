from __future__ import annotations

from collections import deque
from collections.abc import Iterator
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from webarchiver.application.frontier import FrontierRunner
from webarchiver.application.sweep_frontier import SweepFrontier
from webarchiver.candidate_discovery.fast_feedback import FAST_LANE
from webarchiver.db.enums import GetUrlErrorKind
from webarchiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    GetUrlState,
    SiteAiPackage,
    SweepState,
)
from webarchiver.db.session import ProjectSession
from webarchiver.integer_limits import SIGNED_INT16_MAX
from webarchiver.route_packages.execution_context import current_execution_scope
from webarchiver.route_packages.gates import (
    GLOBAL_EXECUTION_GATE,
    ExecutionGateQuarantine,
    InProcessGateBackend,
)
from webarchiver.route_packages.routing import (
    ExecutionGateController,
    RouteAdmissionController,
    RouteState,
)
from webarchiver.site_ai.errors import SiteAiPlatformExecutionError
from webarchiver.site_ai.db_broker import PlatformResult
from webarchiver.site_ai.db_broker_transaction import BrokeredTransaction
from webarchiver.site_ai.package_execution import RuntimeSnapshotResolutionUnknown
from webarchiver.site_ai.router_runtime import RouterExecutionResult
from webarchiver.time import PROJECT_EPOCH_UTC, decode_project_second
from webarchiver.url_identity import path_digest


@pytest.fixture()
def db(postgres_database_engine: Engine) -> Iterator[Session]:
    with Session(postgres_database_engine) as session:
        session.add(SiteAiPackage(id=0, is_active=True))
        session.commit()
        yield session


def _add_graph(db: Session, *, count: int = 1) -> tuple[ApexDomain, list[GetUrl]]:
    apex = ApexDomain(
        apex_hostname="frontier.example",
        site_ai_package_id=0,
    )
    db.add(apex)
    db.flush()
    domain = FullDomain(apex_domain_id=apex.id, subdomain=None)
    db.add(domain)
    db.flush()
    urls = [
        GetUrl(
            full_domain_id=domain.id,
            is_https=True,
            path_digest=path_digest(f"/{index}"),
            path=f"/{index}",
        )
        for index in range(1, count + 1)
    ]
    db.add_all(urls)
    db.flush()
    db.add_all(GetUrlState(url_id=url.id, topic_score=50) for url in urls)
    db.commit()
    return apex, urls


def _url_state(db: Session, url: GetUrl) -> GetUrlState:
    state = db.get(GetUrlState, url.id)
    assert state is not None
    return state


@pytest.mark.parametrize(
    ("invalid_cursor", "sweep_started_at"),
    (
        (-1, PROJECT_EPOCH_UTC),
        (True, PROJECT_EPOCH_UTC),
        ("1", PROJECT_EPOCH_UTC),
        (-1, None),
    ),
)
def test_sweep_load_fails_closed_for_an_invalid_durable_cursor(
    invalid_cursor: object,
    sweep_started_at: object,
) -> None:
    state = SimpleNamespace(
        cursor=invalid_cursor,
        sweep_started_at=sweep_started_at,
    )

    class Query:
        def filter(self, *_criteria: object) -> Query:
            return self

        def populate_existing(self) -> Query:
            return self

        def one_or_none(self) -> object:
            return state

    class Database:
        rollback_calls = 0

        def query(self, _model: object) -> Query:
            return Query()

        def rollback(self) -> None:
            self.rollback_calls += 1

    db = Database()
    sweep = SweepFrontier()

    with pytest.raises(RuntimeError, match="^durable sweep cursor is invalid$"):
        sweep._ensure_loaded(db, before_commit=None)  # type: ignore[arg-type]

    assert db.rollback_calls == 1
    assert sweep._loaded is False
    assert sweep.status()["persisted_cursor"] == 0
    assert sweep.status()["scan_id"] == 0


def _state(
    apex_id: int,
    *,
    waiting: bool = False,
    package_status: str = "active",
    snapshot_available: bool = True,
) -> RouteState[object]:
    runnable = not waiting and package_status == "active" and snapshot_available
    return RouteState(
        apex_id=apex_id,
        current_package_id=0,
        pending_package_id=9 if waiting else None,
        waiting=waiting,
        package_status=package_status,
        runtime_revision="release-a" if runnable else None,
        runtime_snapshot=object() if runnable else None,
    )


class _Reader:
    def __init__(
        self,
        state: RouteState[object] | None = None,
        *,
        failure: Exception | None = None,
    ) -> None:
        self.state = state
        self.failure = failure
        self.calls = 0

    def read(self, apex_id: int) -> RouteState[object]:
        self.calls += 1
        if self.failure is not None:
            raise self.failure
        assert self.state is not None and self.state.apex_id == apex_id
        return self.state


class _Transaction:
    def __init__(self, db: Session) -> None:
        self.db = db

    def control_execute(self, statement, parameters, *, max_rows=1):
        assert max_rows == 1
        sql = str(statement)
        if "UPDATE ONLY public.get_url_states" in sql:
            row = self.db.get(GetUrlState, int(parameters["url_id"]))
            expected = parameters["expected_last_attempted_at"]
            assert type(parameters["finished_at"]) is int
            assert expected is None or type(expected) is int
            expected_at = None if expected is None else decode_project_second(expected)
            matches = (
                row is not None
                and row.suppression_reason is None
                and row.last_attempted_at == expected_at
            )
            if matches:
                finished_at = decode_project_second(parameters["finished_at"])
                row.last_attempted_at = finished_at
                row.last_success_at = finished_at
                row.last_error_kind = None
                row.consecutive_failures = 0
                self.db.flush()
            return PlatformResult(rowcount=1 if matches else 0)
        raise AssertionError(f"unexpected platform SQL: {sql}")


def test_frontier_settlement_lane_matches_production_broker_contract() -> None:
    assert callable(getattr(BrokeredTransaction, "control_execute", None))
    assert not hasattr(BrokeredTransaction, "platform_execute")


class _Execution:
    def __init__(
        self,
        db: Session,
        reader: _Reader,
        *,
        behavior: str = "success",
        backend: InProcessGateBackend | None = None,
    ) -> None:
        self.db = db
        self.behavior = behavior
        self.backend = backend or InProcessGateBackend()
        self.quarantine = ExecutionGateQuarantine()
        self.admissions = RouteAdmissionController(
            backend=self.backend,
            reader=reader,
            quarantine=self.quarantine,
        )
        self.execution = ExecutionGateController(
            self.backend,
            quarantine=self.quarantine,
        )
        self.calls: list[dict[str, object]] = []

    def execution_scope(self):
        return self.execution.execution_scope()

    def execute_admitted(self, admission, request, *, before_commit=None):
        self.calls.append(dict(request))
        if self.behavior == "package_failure":
            raise ValueError("package failed")
        apex = self.db.get(ApexDomain, int(request["apex_domain_id"]))
        assert apex is not None
        apex.notes_json = {"authored": True}
        self.db.flush()
        transaction = _Transaction(self.db)
        try:
            assert before_commit is not None
            before_commit(transaction, None)
        except BaseException:
            self.db.rollback()
            raise
        if self.behavior == "committed_unknown":
            self.db.commit()
            raise SiteAiPlatformExecutionError("commit acknowledgement was lost")
        self.db.commit()
        return RouterExecutionResult(int(admission.package_id), None)


def _runner(
    db: Session,
    state: RouteState[object] | None,
    *,
    failure: Exception | None = None,
    behavior: str = "success",
    backend: InProcessGateBackend | None = None,
    flush_every: int = 100,
) -> tuple[FrontierRunner, _Execution, _Reader]:
    reader = _Reader(state, failure=failure)
    execution = _Execution(db, reader, behavior=behavior, backend=backend)
    runner = FrontierRunner(
        package_execution=execution,
        flush_every=flush_every,
        min_round_interval_seconds=999.0,
    )
    return runner, execution, reader


def test_fast_feedback_selects_an_unscanned_url_before_the_fifo(db: Session) -> None:
    apex, urls = _add_graph(db, count=2)
    runner, execution, _reader = _runner(db, _state(apex.id))
    FAST_LANE.clear()
    assert FAST_LANE.push(urls[1].id)

    try:
        result = runner.run_next(db)
    finally:
        FAST_LANE.clear()

    assert result is not None and result["url_id"] == urls[1].id
    assert execution.calls[0]["url_id"] == urls[1].id


def test_sweep_never_selects_an_identity_with_missing_state(db: Session) -> None:
    _apex, (url,) = _add_graph(db)
    state = _url_state(db, url)
    db.delete(state)
    db.commit()

    poll = SweepFrontier(min_round_interval_seconds=999.0).poll_next(
        db,
        before_commit=lambda: None,
    )

    assert poll.kind == "round_wait"
    assert poll.item is None


def test_global_maintenance_prevents_even_the_sweep_read(db: Session) -> None:
    apex, _urls = _add_graph(db)
    backend = InProcessGateBackend()
    runner, execution, reader = _runner(db, _state(apex.id), backend=backend)
    exclusive = backend.acquire_exclusive(GLOBAL_EXECUTION_GATE, timeout=0)
    assert exclusive is not None
    try:
        assert runner.run_next(db) is None
    finally:
        exclusive.release()

    assert reader.calls == 0
    assert execution.calls == []
    assert db.get(SweepState, 1) is None


def test_route_next_session_binds_scope_before_opening_project_session(
    db: Session,
) -> None:
    apex, (url,) = _add_graph(db)
    runner, _execution, _reader = _runner(db, _state(apex.id))
    opened_under = []

    class StrictProjectSession(ProjectSession):
        def __init__(self) -> None:
            self.opened_under = current_execution_scope()
            opened_under.append(self.opened_under)
            super().__init__(bind=db.get_bind())

        def close(self) -> None:
            assert current_execution_scope() is self.opened_under
            self.opened_under.assert_active()
            super().close()

    def session_factory() -> ProjectSession:
        return StrictProjectSession()

    with runner.route_next_session(session_factory) as routed:
        assert routed.item is not None and routed.item.url_id == url.id
        assert routed.execution_scope is opened_under[0]
        routed.assert_active()

    assert not opened_under[0].can_execute


def test_borrowed_route_exposes_the_actual_global_execution_scope(
    db: Session,
) -> None:
    apex, (url,) = _add_graph(db)
    runner, execution, _reader = _runner(db, _state(apex.id, waiting=True))

    with execution.execution_scope() as global_scope:
        with runner.route_next(db, global_scope=global_scope) as routed:
            assert routed.item is not None and routed.item.url_id == url.id
            assert routed.execution_scope is global_scope
            routed.assert_active()
        assert global_scope.can_execute
        with pytest.raises(RuntimeError, match="route selection scope"):
            routed.assert_active()


@pytest.mark.parametrize(
    "state_kwargs",
    (
        {"waiting": True},
        {"package_status": "updating"},
        {"snapshot_available": False},
    ),
    ids=("waiting", "updating", "snapshot-unavailable"),
)
def test_route_cancellation_advances_only_the_in_memory_safe_cursor(
    db: Session,
    state_kwargs: dict[str, object],
) -> None:
    apex, (url,) = _add_graph(db)
    runner, execution, _reader = _runner(db, _state(apex.id, **state_kwargs))

    result = runner.run_next(db)

    assert result is not None and result["status"] == "cancelled"
    assert execution.calls == []
    state = _url_state(db, url)
    db.refresh(state)
    assert state.last_attempted_at is None
    assert state.last_success_at is None
    assert state.last_error_kind is None
    assert state.last_http_status is None
    assert state.last_capture_id is None
    assert state.consecutive_failures == 0
    assert db.get(SweepState, 1).cursor == 0

    assert runner.flush(db) == 1
    assert db.get(SweepState, 1).cursor == url.id


def test_indeterminate_route_requeues_without_advancing_cursor(db: Session) -> None:
    apex, (url,) = _add_graph(db)
    runner, execution, _reader = _runner(
        db,
        None,
        failure=RuntimeSnapshotResolutionUnknown(
            "runtime snapshot read outcome is unknown"
        ),
    )

    result = runner.run_next(db)

    assert result is not None and result["status"] == "routing_indeterminate"
    assert execution.calls == []
    assert db.get(SweepState, 1).cursor == 0
    state = _url_state(db, url)
    db.refresh(state)
    assert state.last_attempted_at is None
    assert runner.sweep.status()["queue_size"] == 1
    assert runner.sweep.status()["in_flight_count"] == 0


def test_run_commits_authored_effect_and_url_success_before_cursor_advance(
    db: Session,
) -> None:
    apex, (url,) = _add_graph(db)
    identity_before = (
        url.full_domain_id,
        url.is_https,
        url.path_digest,
        url.path,
    )
    runner, execution, _reader = _runner(db, _state(apex.id))

    result = runner.run_next(db)

    assert result is not None and result["status"] == "completed"
    assert result["result"] is None
    assert len(execution.calls) == 1
    db.refresh(apex)
    state = _url_state(db, url)
    db.refresh(state)
    assert apex.notes_json == {"authored": True}
    assert state.last_attempted_at is not None
    assert state.last_success_at == state.last_attempted_at
    assert (
        url.full_domain_id,
        url.is_https,
        url.path_digest,
        url.path,
    ) == identity_before
    assert db.get(SweepState, 1).cursor == 0

    assert runner.flush(db) == 1
    assert db.get(SweepState, 1).cursor == url.id


def test_package_failure_fact_commits_before_cursor_advance(db: Session) -> None:
    apex, (url,) = _add_graph(db)
    runner, execution, _reader = _runner(
        db,
        _state(apex.id),
        behavior="package_failure",
    )

    result = runner.run_next(db)

    assert result is not None and result["status"] == "failed"
    state = _url_state(db, url)
    db.refresh(state)
    assert state.last_attempted_at is not None
    assert state.last_success_at is None
    assert state.last_error_kind is GetUrlErrorKind.VALIDATION_ERROR
    assert state.consecutive_failures == 1
    assert runner.flush(db) == 1
    assert db.get(SweepState, 1).cursor == url.id


def test_committed_unknown_is_revalidated_without_rerunning_package(
    db: Session,
) -> None:
    apex, (url,) = _add_graph(db)
    runner, execution, _reader = _runner(
        db,
        _state(apex.id),
        behavior="committed_unknown",
    )

    first = runner.run_next(db)

    assert first is not None and first["status"] == "platform_persistence_failed"
    assert len(execution.calls) == 1
    assert db.get(SweepState, 1).cursor == 0

    second = runner.run_next(db)
    assert second is not None and second["status"] == "cancelled"
    assert second["reason"] == "selection_schedule_changed"
    assert len(execution.calls) == 1
    assert runner.flush(db) == 1
    assert db.get(SweepState, 1).cursor == url.id


def test_package_failure_count_saturates_at_signed_int16(db: Session) -> None:
    apex, (url,) = _add_graph(db)
    state = _url_state(db, url)
    state.consecutive_failures = SIGNED_INT16_MAX
    db.commit()
    runner, _execution, _reader = _runner(
        db,
        _state(apex.id),
        behavior="package_failure",
    )

    result = runner.run_next(db)

    assert result is not None and result["status"] == "failed"
    db.refresh(state)
    assert state.consecutive_failures == SIGNED_INT16_MAX


def test_restart_skips_committed_attempt_that_is_no_longer_due(db: Session) -> None:
    apex, (url,) = _add_graph(db)
    first, execution, _reader = _runner(
        db,
        _state(apex.id),
        behavior="committed_unknown",
    )
    assert first.run_next(db)["status"] == "platform_persistence_failed"
    assert len(execution.calls) == 1

    restarted, restarted_execution, _reader = _runner(
        db,
        _state(apex.id),
        flush_every=1,
    )
    assert restarted.run_next(db) is None

    assert restarted_execution.calls == []
    assert db.get(SweepState, 1).cursor == url.id


def test_cursor_waits_for_an_out_of_order_completion_prefix(db: Session) -> None:
    _apex, urls = _add_graph(db, count=2)
    sweep = SweepFrontier(
        flush_every=1,
        min_round_interval_seconds=999.0,
    )
    first = sweep.poll_next(db, before_commit=lambda: None).item
    second = sweep.poll_next(db, before_commit=lambda: None).item
    assert first is not None and second is not None

    sweep.record_completion(db, second.url_id, before_commit=lambda: None)
    assert db.get(SweepState, 1).cursor == 0
    assert sweep.status()["volatile_cursor"] == 0

    sweep.record_completion(db, first.url_id, before_commit=lambda: None)
    assert db.get(SweepState, 1).cursor == urls[-1].id


def test_unflushed_completion_prefix_repeats_safely_after_restart(db: Session) -> None:
    _apex, (url,) = _add_graph(db)
    sweep = SweepFrontier(
        flush_every=1_024,
        flush_interval_seconds=30.0,
        min_round_interval_seconds=999.0,
    )
    item = sweep.poll_next(db, before_commit=lambda: None).item
    assert item is not None and item.url_id == url.id

    # This models a cancellation: it settled in this process but deliberately
    # has no attempt timestamp from which a restarted process could recover.
    sweep.record_completion(db, item.url_id, before_commit=lambda: None)
    assert db.get(SweepState, 1).cursor == 0
    assert sweep.status()["volatile_cursor"] == url.id
    assert sweep.status()["persisted_cursor"] == 0

    restarted = SweepFrontier(min_round_interval_seconds=999.0)
    repeated = restarted.poll_next(db, before_commit=lambda: None).item
    assert repeated is not None and repeated.url_id == url.id


def test_elapsed_flush_interval_persists_the_safe_prefix(db: Session) -> None:
    _apex, (url,) = _add_graph(db)
    sweep = SweepFrontier(
        flush_every=1_024,
        flush_interval_seconds=30.0,
        min_round_interval_seconds=999.0,
    )
    item = sweep.poll_next(db, before_commit=lambda: None).item
    assert item is not None
    sweep.record_completion(db, item.url_id, before_commit=lambda: None)
    assert db.get(SweepState, 1).cursor == 0

    sweep._last_flush_monotonic -= 31.0
    poll = sweep.poll_next(db, before_commit=lambda: None)

    assert poll.kind == "round_wait"
    assert not db.in_transaction()
    assert db.get(SweepState, 1).cursor == url.id
    assert sweep.status()["settled_since_flush"] == 0


def test_failed_cursor_flush_stays_behind_and_can_be_retried(db: Session) -> None:
    _apex, (url,) = _add_graph(db)
    sweep = SweepFrontier(
        flush_every=1_024,
        min_round_interval_seconds=999.0,
    )
    item = sweep.poll_next(db, before_commit=lambda: None).item
    assert item is not None
    sweep.record_completion(db, item.url_id, before_commit=lambda: None)

    def reject_commit() -> None:
        raise RuntimeError("execution gate changed")

    with pytest.raises(RuntimeError, match="execution gate changed"):
        sweep.flush(db, before_commit=reject_commit)

    assert db.get(SweepState, 1).cursor == 0
    assert sweep.status()["persisted_cursor"] == 0
    assert sweep.status()["volatile_cursor"] == url.id
    assert sweep.flush(db, before_commit=lambda: None) == 1
    assert db.get(SweepState, 1).cursor == url.id


def test_same_second_rollover_waits_then_uses_a_fresh_short_transaction(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import webarchiver.application.sweep_frontier as sweep_module

    started = PROJECT_EPOCH_UTC + timedelta(seconds=123)
    db.add(SweepState(id=1, cursor=0, sweep_started_at=started))
    db.commit()
    sweep = SweepFrontier(min_round_interval_seconds=0.0)
    observations = deque(
        (
            (started, started + timedelta(milliseconds=500)),
            (started + timedelta(seconds=1), started + timedelta(seconds=1)),
        )
    )
    clock_transactions = []

    def database_clock(session: Session):
        session.execute(select(1))
        transaction = session.get_transaction()
        assert transaction is not None
        clock_transactions.append(transaction)
        return observations.popleft()

    monkeypatch.setattr(sweep_module, "_database_project_second", database_clock)

    waiting = sweep.poll_next(db, before_commit=lambda: None)
    assert waiting.kind == "round_wait"
    assert waiting.wait_seconds is not None and waiting.wait_seconds > 0
    assert not db.in_transaction()
    assert not clock_transactions[0].is_active

    rollover = sweep.poll_next(db, before_commit=lambda: None)
    assert rollover.kind == "rollover"
    assert clock_transactions[1] is not clock_transactions[0]
    assert not db.in_transaction()
    state = db.get(SweepState, 1)
    assert state is not None
    assert state.cursor == 0
    assert state.sweep_started_at == started + timedelta(seconds=1)
