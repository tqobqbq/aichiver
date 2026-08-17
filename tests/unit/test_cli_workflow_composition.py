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

    def commit(self) -> None:
        self.events.append("db.commit")

    def rollback(self) -> None:
        self.events.append("db.rollback")

    def close(self) -> None:
        self.events.append("db.close")


class _Frontier:
    def __init__(self) -> None:
        self.flush_call: tuple[object, object] | None = None

    def flush(self, db: object, *, global_scope: object) -> None:
        self.flush_call = (db, global_scope)


class _Archive:
    def __init__(self, events: list[object]) -> None:
        self.events = events
        self.frontier_runner = _Frontier()

    def bootstrap(self, db: object) -> dict[str, int]:
        self.events.append(("archive.bootstrap", db))
        return {"default_package_id": 0}


def _runtime(
    events: list[object],
    *,
    scope: _Scope | None = None,
    archive_service: object | None = None,
    plan_runner: object | None = None,
):
    active_scope = scope or _Scope(events)
    return SimpleNamespace(
        execution=_Execution(active_scope, events),
        archive_service=archive_service or _Archive(events),
        plan_runner=plan_runner or object(),
    )


def _session_factory(events: list[object], scope: _Scope):
    from webarchiver.route_packages.execution_context import current_execution_scope

    def create():
        assert current_execution_scope() is scope
        events.append("db.create")
        return _Db(events)

    return create


def test_workflow_commands_have_no_hidden_session_or_plan_runner_fallback() -> None:
    from webarchiver.cli import workflow_commands

    assert "SessionLocal" not in vars(workflow_commands)
    assert "_active_plan_runner" not in vars(workflow_commands)

    for name in (
        "run_bootstrap",
        "run_archive_url",
        "run_replay_capture",
        "run_seed_topic",
        "run_frontier_loop",
        "run_plan_run",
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
    from webarchiver.cli.workflow_commands import (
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
    archive = _Archive(events)

    def forbidden_session():
        raise AssertionError("a denied gate must not create a project Session")

    with pytest.raises(WorkflowExecutionUnavailable, match=decision):
        run_bootstrap(
            runtime=_runtime(events, scope=scope, archive_service=archive),
            session_factory=forbidden_session,
        )

    assert events == ["scope.enter", "scope.exit"]


def test_project_session_is_bound_inside_an_active_global_scope(capsys) -> None:
    from webarchiver.cli.workflow_commands import run_bootstrap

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
        ("archive.bootstrap", ANY),
        "scope.assert_active",
        "db.close",
        "scope.exit",
    ]
    assert '"default_package_id": 0' in capsys.readouterr().out


def test_bootstrap_uses_an_already_acquired_maintenance_scope(capsys) -> None:
    from webarchiver.cli.workflow_commands import run_bootstrap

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
        ("archive.bootstrap", ANY),
        "scope.assert_active",
        "db.close",
    ]
    assert '"default_package_id": 0' in capsys.readouterr().out


def test_cli_owned_commit_revalidates_the_global_scope(
    monkeypatch: pytest.MonkeyPatch,
    capsys,
) -> None:
    from webarchiver.cli.workflow_commands import run_seed_topic

    events: list[object] = []
    scope = _Scope(events)
    runtime = _runtime(events, scope=scope)
    profile = SimpleNamespace(canonical_name="test", seed_urls=[])
    monkeypatch.setattr(
        "webarchiver.scoring.topic_profile.load_topic_profile",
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


@dataclass(frozen=True)
class _PlanOutcome:
    plan_id: int
    status: str


def test_plan_run_uses_the_injected_runner_and_borrowed_global_scope(capsys) -> None:
    from webarchiver.cli.workflow_commands import run_plan_run

    events: list[object] = []
    scope = _Scope(events)
    observed: dict[str, object] = {}

    class PlanRunner:
        def run_plan_id(self, db: object, plan_id: int, *, global_scope: object):
            observed.update(db=db, plan_id=plan_id, global_scope=global_scope)
            return _PlanOutcome(plan_id=plan_id, status="completed")

    runner = PlanRunner()
    runtime = _runtime(events, scope=scope, plan_runner=runner)
    run_plan_run(
        SimpleNamespace(plan_id=7, max_plans=1),
        runtime=runtime,
        session_factory=_session_factory(events, scope),
    )

    assert observed["plan_id"] == 7
    assert observed["global_scope"] is scope
    assert '"status": "completed"' in capsys.readouterr().out


def test_frontier_flush_borrows_the_session_global_scope() -> None:
    from webarchiver.cli.workflow_commands import _flush_frontier

    events: list[object] = []
    scope = _Scope(events)
    archive = _Archive(events)
    runtime = _runtime(events, scope=scope, archive_service=archive)

    _flush_frontier(
        runtime,
        session_factory=_session_factory(events, scope),
    )

    assert archive.frontier_runner.flush_call is not None
    _db, borrowed_scope = archive.frontier_runner.flush_call
    assert borrowed_scope is scope


def test_frontier_pool_receives_injected_runner_and_session_factory(
    monkeypatch: pytest.MonkeyPatch,
    capsys,
) -> None:
    from webarchiver.application import crawl_pool as crawl_pool_module
    from webarchiver.cli import workflow_commands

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
    plan_runner = object()
    archive = _Archive(events)
    runtime = _runtime(
        events,
        scope=scope,
        archive_service=archive,
        plan_runner=plan_runner,
    )
    session_factory = _session_factory(events, scope)
    monkeypatch.setattr(crawl_pool_module, "CrawlPool", Pool)
    monkeypatch.setattr(
        workflow_commands,
        "get_settings",
        lambda: SimpleNamespace(plan_workers=3),
    )
    monkeypatch.setattr("webarchiver.ai.online_model.save_model", lambda: None)

    workflow_commands._run_frontier_pool(
        SimpleNamespace(max_iterations=7),
        runtime=runtime,
        session_factory=session_factory,
        workers=4,
    )

    assert observed["runner"] is archive.frontier_runner
    assert observed["kwargs"] == {
        "workers": 4,
        "session_factory": session_factory,
        "plan_runner": plan_runner,
        "plan_workers": 3,
    }
    assert observed["crawl"] == {"max_iterations": 7}
    assert '"profile": "test"' in capsys.readouterr().out
