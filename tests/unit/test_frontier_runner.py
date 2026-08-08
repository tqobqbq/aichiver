from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from webarchiver.application.frontier import FrontierRunner
from webarchiver.application.sweep_frontier import SweepFrontier
from webarchiver.db.models import (
    ApexDomain,
    Base,
    FullDomain,
    GetUrl,
    SchemeCode,
    SiteAiPackage,
    SweepCompletion,
    SweepState,
)
from webarchiver.db.session import ProjectSession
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
from webarchiver.site_ai.package_execution import RuntimeSnapshotResolutionUnknown
from webarchiver.site_ai.router_runtime import RouterExecutionResult


@pytest.fixture()
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session = Session(engine)
    session.add(SiteAiPackage(id=0, status="active"))
    session.commit()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _add_graph(db: Session, *, count: int = 1) -> tuple[ApexDomain, list[GetUrl]]:
    apex = ApexDomain(
        apex_hostname="frontier.example",
        site_ai_package_id=0,
    )
    scheme = SchemeCode(name="https")
    db.add_all((apex, scheme))
    db.flush()
    domain = FullDomain(apex_domain_id=apex.id, subdomain=None)
    db.add(domain)
    db.flush()
    urls = [
        GetUrl(
            full_domain_id=domain.id,
            scheme_code=scheme.id,
            path=f"/{index}",
            original_url=f"https://frontier.example/{index}",
            topic_score=50,
        )
        for index in range(1, count + 1)
    ]
    db.add_all(urls)
    db.commit()
    return apex, urls


def _state(
    apex_id: int,
    *,
    waiting: bool = False,
    package_status: str = "active",
    snapshot_available: bool = True,
) -> RouteState[object]:
    runnable = (
        not waiting
        and package_status == "active"
        and snapshot_available
    )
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
    def __init__(self, db: Session, *, marker_conflict: bool = False) -> None:
        self.db = db
        self.marker_conflict = marker_conflict

    def platform_execute(self, statement, parameters):
        sql = str(statement)
        if "UPDATE ONLY public.get_urls" in sql:
            row = self.db.get(GetUrl, int(parameters["url_id"]))
            matches = (
                row is not None
                and not row.is_deleted
                and row.suppression_reason is None
                and row.last_attempted_at
                == parameters["expected_last_attempted_at"]
            )
            if matches:
                row.last_attempted_at = parameters["finished_at"]
                row.last_success_at = parameters["finished_at"]
                row.last_error_kind = None
                row.consecutive_failures = 0
                self.db.flush()
            return SimpleNamespace(
                rowcount=1 if matches else 0,
                close=lambda: None,
            )
        if "INSERT INTO public.sweep_completions" in sql:
            if self.marker_conflict:
                return SimpleNamespace(rowcount=0, close=lambda: None)
            key = (int(parameters["round_number"]), int(parameters["url_id"]))
            marker = self.db.get(SweepCompletion, key)
            if marker is None:
                self.db.add(
                    SweepCompletion(
                        round_number=key[0],
                        url_id=key[1],
                        kind="success",
                    )
                )
                self.db.flush()
            return SimpleNamespace(
                rowcount=1 if marker is None else 0,
                close=lambda: None,
            )
        raise AssertionError(f"unexpected platform SQL: {sql}")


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
        transaction = _Transaction(
            self.db,
            marker_conflict=self.behavior == "marker_conflict",
        )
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
def test_route_cancellation_records_only_a_marker_then_advances_cursor(
    db: Session,
    state_kwargs: dict[str, object],
) -> None:
    apex, (url,) = _add_graph(db)
    runner, execution, _reader = _runner(db, _state(apex.id, **state_kwargs))

    result = runner.run_next(db)

    assert result is not None and result["status"] == "cancelled"
    assert execution.calls == []
    db.refresh(url)
    assert url.last_attempted_at is None
    assert url.last_success_at is None
    assert url.last_error_kind is None
    assert url.last_http_status is None
    assert url.last_capture_id is None
    assert url.consecutive_failures == 0
    marker = db.get(SweepCompletion, (1, url.id))
    assert marker is not None and marker.kind == "cancelled"
    assert db.get(SweepState, 1).cursor == 0

    assert runner.flush(db) == 1
    assert db.get(SweepState, 1).cursor == url.id
    assert db.get(SweepCompletion, (1, url.id)) is None


def test_indeterminate_route_requeues_without_marker_or_cursor(db: Session) -> None:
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
    assert db.get(SweepCompletion, (1, url.id)) is None
    assert db.get(SweepState, 1).cursor == 0
    db.refresh(url)
    assert url.last_attempted_at is None
    assert runner.sweep.status()["queue_size"] == 1
    assert runner.sweep.status()["selected_count"] == 0


def test_run_commits_authored_effect_url_success_and_marker_together(db: Session) -> None:
    apex, (url,) = _add_graph(db)
    runner, execution, _reader = _runner(db, _state(apex.id))

    result = runner.run_next(db)

    assert result is not None and result["status"] == "completed"
    assert result["result"] is None
    assert len(execution.calls) == 1
    db.refresh(apex)
    db.refresh(url)
    assert apex.notes_json == {"authored": True}
    assert url.last_attempted_at is not None
    assert url.last_success_at == url.last_attempted_at
    marker = db.get(SweepCompletion, (1, url.id))
    assert marker is not None and marker.kind == "success"
    assert db.get(SweepState, 1).cursor == 0

    assert runner.flush(db) == 1
    assert db.get(SweepState, 1).cursor == url.id
    assert db.get(SweepCompletion, (1, url.id)) is None


def test_package_failure_and_failed_marker_commit_atomically(db: Session) -> None:
    apex, (url,) = _add_graph(db)
    runner, execution, _reader = _runner(
        db,
        _state(apex.id),
        behavior="package_failure",
    )

    result = runner.run_next(db)

    assert result is not None and result["status"] == "failed"
    db.refresh(url)
    assert url.last_attempted_at is not None
    assert url.last_success_at is None
    assert url.last_error_kind == "validation_error"
    assert url.consecutive_failures == 1
    marker = db.get(SweepCompletion, (1, url.id))
    assert marker is not None and marker.kind == "failed"
    assert runner.flush(db) == 1
    assert db.get(SweepState, 1).cursor == url.id


def test_marker_cas_failure_rolls_back_authored_effect_and_advances(db: Session) -> None:
    apex, (url,) = _add_graph(db)
    runner, _execution, _reader = _runner(
        db,
        _state(apex.id),
        behavior="marker_conflict",
    )

    result = runner.run_next(db)

    assert result is not None and result["status"] == "cancelled"
    assert result["reason"] == "sweep_selection_changed"
    db.expire_all()
    assert db.get(ApexDomain, apex.id).notes_json is None
    assert db.get(GetUrl, url.id).last_attempted_at is None
    marker = db.get(SweepCompletion, (1, url.id))
    assert marker is not None and marker.kind == "cancelled"
    assert db.get(SweepState, 1).cursor == 0
    assert runner.flush(db) == 1
    assert db.get(SweepState, 1).cursor == url.id


def test_committed_unknown_is_recovered_from_marker_without_rerun(db: Session) -> None:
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
    assert db.get(SweepCompletion, (1, url.id)) is not None

    assert runner.run_next(db) is None
    assert len(execution.calls) == 1
    assert db.get(SweepState, 1).cursor == url.id
    assert db.get(SweepCompletion, (1, url.id)) is None


def test_restart_recovers_committed_marker_for_row_no_longer_due(db: Session) -> None:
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
    assert db.get(SweepCompletion, (1, url.id)) is None


def test_watermark_waits_for_an_out_of_order_completion_prefix(db: Session) -> None:
    _apex, urls = _add_graph(db, count=2)
    sweep = SweepFrontier(
        flush_every=1,
        min_round_interval_seconds=999.0,
    )
    first = sweep.poll_next(db, before_commit=lambda: None).item
    second = sweep.poll_next(db, before_commit=lambda: None).item
    assert first is not None and second is not None
    db.add_all(
        [
            SweepCompletion(round_number=1, url_id=first.url_id, kind="success"),
            SweepCompletion(round_number=1, url_id=second.url_id, kind="success"),
        ]
    )
    db.commit()

    sweep.record_completion(db, second.url_id, before_commit=lambda: None)
    assert db.get(SweepState, 1).cursor == 0
    assert db.get(SweepCompletion, (1, second.url_id)) is not None

    sweep.record_completion(db, first.url_id, before_commit=lambda: None)
    assert db.get(SweepState, 1).cursor == urls[-1].id
    assert db.get(SweepCompletion, (1, first.url_id)) is None
    assert db.get(SweepCompletion, (1, second.url_id)) is None
