from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import inspect
from types import SimpleNamespace
from unittest.mock import ANY

import pytest


class _Scope:
    def __init__(
        self,
        events: list[object],
        *,
        can_execute: bool = True,
        decision: str | None = None,
        reason: str | None = None,
    ) -> None:
        self.events = events
        self.can_execute = can_execute
        self.decision = None if decision is None else SimpleNamespace(value=decision)
        self.reason = None if reason is None else SimpleNamespace(value=reason)

    def assert_active(self) -> None:
        self.events.append("scope.assert_active")

    def quarantine(self, cause: BaseException | None = None) -> None:
        self.events.append(("scope.quarantine", cause))


class _Execution:
    def __init__(self, scope: _Scope, events: list[object]) -> None:
        self.scope = scope
        self.events = events

    @contextmanager
    def execution_scope(self):
        self.events.append("scope.enter")
        try:
            yield self.scope
        finally:
            self.events.append("scope.exit")


class _Db:
    def __init__(self, events: list[object]) -> None:
        self.events = events

    def execute(self, statement: object):
        self.events.append(("db.execute", statement))
        return SimpleNamespace()

    def scalar(self, statement: object, parameters: object = None):
        self.events.append(("db.scalar", statement, parameters))
        return None

    def commit(self) -> None:
        self.events.append("db.commit")

    def rollback(self) -> None:
        self.events.append("db.rollback")

    def close(self) -> None:
        self.events.append("db.close")


class _Frontier:
    def __init__(self) -> None:
        self.flush_call: object | None = None

    def flush(self, db: object) -> None:
        self.flush_call = db


class _DatabaseBootstrap:
    def __init__(self, events: list[object]) -> None:
        self.events = events

    def bootstrap(self, db: object) -> dict[str, int]:
        self.events.append(("bootstrap.bootstrap", db))
        return {"default_package_id": 0}


def _runtime(
    events: list[object],
    *,
    scope: _Scope | None = None,
    database_bootstrap_service: object | None = None,
    frontier_runner: object | None = None,
    periodic_runner: object | None = None,
):
    active_scope = scope or _Scope(events)
    execution = _Execution(active_scope, events)
    return SimpleNamespace(
        execution_scope=execution.execution_scope,
        archive_service=object(),
        archive_replay_service=object(),
        database_bootstrap_service=(
            database_bootstrap_service or _DatabaseBootstrap(events)
        ),
        frontier_runner=frontier_runner or _Frontier(),
        periodic_runner=periodic_runner or object(),
    )


def _session_factory(events: list[object], scope: _Scope):
    from aichiver.execution_gates.context import current_execution_scope

    def create():
        assert current_execution_scope() is scope
        events.append("db.create")
        return _Db(events)

    return create


def test_workflow_commands_have_no_hidden_session_or_periodic_runner_fallback() -> None:
    from aichiver.cli import workflow_commands

    assert "SessionLocal" not in vars(workflow_commands)
    assert "_active_periodic_runner" not in vars(workflow_commands)

    for name in (
        "run_bootstrap",
        "run_archive_url",
        "run_replay_capture",
        "run_seed_topic",
        "run_frontier_loop",
        "run_periodic_run",
        "run_topic_summary",
        "run_mine_topic_terms_content",
        "run_topic",
    ):
        parameters = inspect.signature(getattr(workflow_commands, name)).parameters
        assert parameters["runtime"].default is inspect.Parameter.empty
        assert parameters["session_factory"].default is inspect.Parameter.empty


@pytest.mark.parametrize(
    ("decision", "reason"),
    [
        ("maintenance", "global_gate_busy"),
        ("indeterminate", "global_gate_failed"),
    ],
)
def test_unavailable_global_gate_prevents_session_and_service_calls(
    decision: str,
    reason: str,
) -> None:
    from aichiver.cli.workflow_commands import (
        WorkflowExecutionUnavailable,
        run_bootstrap,
    )

    events: list[object] = []
    scope = _Scope(
        events,
        can_execute=False,
        decision=decision,
        reason=reason,
    )
    bootstrap = _DatabaseBootstrap(events)

    def forbidden_session():
        raise AssertionError("a denied gate must not create a project Session")

    with pytest.raises(WorkflowExecutionUnavailable, match=decision):
        run_bootstrap(
            runtime=_runtime(
                events,
                scope=scope,
                database_bootstrap_service=bootstrap,
            ),
            session_factory=forbidden_session,
        )

    assert events == ["scope.enter", "scope.exit"]


def test_project_session_is_bound_inside_an_active_global_scope(capsys) -> None:
    from aichiver.cli.workflow_commands import run_bootstrap

    events: list[object] = []
    scope = _Scope(events)
    runtime = _runtime(events, scope=scope)

    run_bootstrap(
        runtime=runtime,
        session_factory=_session_factory(events, scope),
    )

    assert events == [
        "scope.enter",
        "scope.assert_active",
        "db.create",
        ("bootstrap.bootstrap", ANY),
        "scope.assert_active",
        "db.close",
        "scope.exit",
    ]
    assert '"default_package_id": 0' in capsys.readouterr().out


def test_bootstrap_uses_an_already_acquired_maintenance_scope(capsys) -> None:
    from aichiver.cli.workflow_commands import run_bootstrap

    events: list[object] = []
    scope = _Scope(events)
    runtime = _runtime(events, scope=scope)

    run_bootstrap(
        runtime=runtime,
        session_factory=_session_factory(events, scope),
        execution_scope=scope,
    )

    assert events == [
        "scope.assert_active",
        "db.create",
        ("bootstrap.bootstrap", ANY),
        "scope.assert_active",
        "db.close",
    ]
    assert '"default_package_id": 0' in capsys.readouterr().out


def test_cli_owned_commit_revalidates_the_global_scope(
    monkeypatch: pytest.MonkeyPatch,
    capsys,
) -> None:
    from aichiver.cli.workflow_commands import run_seed_topic

    events: list[object] = []
    scope = _Scope(events)
    runtime = _runtime(events, scope=scope)
    profile = SimpleNamespace(canonical_name="test", seed_urls=[])
    monkeypatch.setattr(
        "aichiver.learning.topic.profile.load_topic_profile",
        lambda _settings: profile,
    )

    run_seed_topic(
        SimpleNamespace(reset=True),
        runtime=runtime,
        session_factory=_session_factory(events, scope),
    )

    commit_index = events.index("db.commit")
    assert events[commit_index - 1] == "scope.assert_active"
    assert events[:3] == ["scope.enter", "scope.assert_active", "db.create"]
    assert events[-3:] == ["scope.assert_active", "db.close", "scope.exit"]
    assert '"seed_count": 0' in capsys.readouterr().out


def test_topic_reset_fails_before_mutation_when_score_version_is_exhausted() -> None:
    from site_package_sdk import UrlStateAccessError
    from aichiver.cli.workflow_commands import _reset_url_states

    statements: list[str] = []

    class ExhaustedDb:
        def execute(self, statement: object) -> None:
            statements.append(str(statement))

        @staticmethod
        def scalar(statement: object, parameters: object = None) -> int:
            assert "score_version" in str(statement)
            assert parameters is not None
            return 1

    with pytest.raises(UrlStateAccessError, match="made no changes"):
        _reset_url_states(ExhaustedDb())  # type: ignore[arg-type]

    assert statements == ["LOCK TABLE get_url_states IN SHARE ROW EXCLUSIVE MODE"]


@dataclass(frozen=True)
class _PeriodicOutcome:
    plan_id: int
    status: str


def test_periodic_run_uses_the_injected_runner(capsys) -> None:
    from aichiver.cli.workflow_commands import run_periodic_run

    events: list[object] = []
    scope = _Scope(events)
    observed: dict[str, object] = {}

    class PeriodicRunner:
        def run_next_due(self, db: object, *, exclude_ids: object):
            observed.update(db=db, exclude_ids=frozenset(exclude_ids))
            return _PeriodicOutcome(plan_id=7, status="committed")

    runner = PeriodicRunner()
    runtime = _runtime(events, scope=scope, periodic_runner=runner)
    run_periodic_run(
        SimpleNamespace(max_tasks=1),
        runtime=runtime,
        session_factory=_session_factory(events, scope),
    )

    assert observed["exclude_ids"] == frozenset()
    assert '"status": "committed"' in capsys.readouterr().out


def test_frontier_flush_uses_the_bound_project_session() -> None:
    from aichiver.cli.workflow_commands import _flush_frontier

    events: list[object] = []
    scope = _Scope(events)
    frontier_runner = _Frontier()
    runtime = _runtime(events, scope=scope, frontier_runner=frontier_runner)

    _flush_frontier(
        runtime,
        session_factory=_session_factory(events, scope),
    )

    assert frontier_runner.flush_call is not None
    assert frontier_runner.flush_call.events is events


def test_frontier_pool_receives_injected_runner_and_session_factory(
    monkeypatch: pytest.MonkeyPatch,
    capsys,
) -> None:
    from aichiver.application.execution.frontier import pool as crawl_pool_module
    from aichiver.cli import workflow_commands

    observed: dict[str, object] = {}

    class Pool:
        def __init__(self, runner: object, **kwargs: object) -> None:
            observed["runner"] = runner
            observed["kwargs"] = kwargs

        def crawl(self, **kwargs: object) -> dict[str, str]:
            observed["crawl"] = kwargs
            return {"profile": "test"}

    events: list[object] = []
    scope = _Scope(events)
    periodic_runner = object()
    frontier_runner = _Frontier()
    runtime = _runtime(
        events,
        scope=scope,
        frontier_runner=frontier_runner,
        periodic_runner=periodic_runner,
    )
    session_factory = _session_factory(events, scope)
    monkeypatch.setattr(crawl_pool_module, "CrawlPool", Pool)
    monkeypatch.setattr(
        workflow_commands,
        "get_settings",
        lambda: SimpleNamespace(periodic_workers=3),
    )
    monkeypatch.setattr("aichiver.learning.model.ftrl.save_model", lambda: None)

    workflow_commands._run_frontier_pool(
        SimpleNamespace(max_iterations=7),
        runtime=runtime,
        session_factory=session_factory,
        workers=4,
    )

    assert observed["runner"] is frontier_runner
    assert observed["kwargs"] == {
        "workers": 4,
        "session_factory": session_factory,
        "periodic_runner": periodic_runner,
        "periodic_workers": 3,
    }
    assert observed["crawl"] == {"max_iterations": 7}
    assert '"profile": "test"' in capsys.readouterr().out
