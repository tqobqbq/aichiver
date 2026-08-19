from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient

import aichiver.api.deps as deps
from aichiver.db.session import build_session_factory
from aichiver.execution_gates.context import current_execution_scope
from aichiver.execution_gates.admission import RouteDecision, RouteReason


class _Scope:
    def __init__(
        self,
        events: list[str],
        *,
        decision: RouteDecision | None = None,
        fail_assertion: int | None = None,
    ) -> None:
        self.events = events
        self.decision = decision
        self.reason = (
            RouteReason.GLOBAL_GATE_BUSY
            if decision is RouteDecision.MAINTENANCE
            else (
                RouteReason.GLOBAL_GATE_FAILED
                if decision is RouteDecision.INDETERMINATE
                else None
            )
        )
        self.can_execute = decision is None
        self.fail_assertion = fail_assertion
        self.assertions = 0
        self.quarantined_by: BaseException | None = None

    def __enter__(self):
        self.events.append("gate:acquire")
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.events.append("gate:release")

    def assert_active(self) -> None:
        self.assertions += 1
        self.events.append("gate:assert")
        if self.fail_assertion == self.assertions:
            raise ConnectionError("gate lease lost")

    def quarantine(self, cause: BaseException | None = None) -> None:
        self.events.append("gate:quarantine")
        self.can_execute = False
        self.quarantined_by = cause


class _Runtime:
    def __init__(self, scope: _Scope) -> None:
        self.scope = scope

    def require_execution(self):
        return SimpleNamespace(execution_scope=lambda: self.scope)


def _request(scope: _Scope):
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(runtime_manager=_Runtime(scope))),
        state=SimpleNamespace(),
    )


def test_request_session_lifetime_is_nested_inside_the_global_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    scope = _Scope(events)
    engine, factory = build_session_factory(
        "postgresql+psycopg://session-test:secret@db.invalid/archive",
        require_execution_gate=True,
    )

    def session_factory(**kwargs):
        events.append("session:create")
        session = factory(**kwargs)
        original_close = session.close

        def close() -> None:
            events.append("session:close")
            original_close()

        session.close = close  # type: ignore[method-assign]
        return session

    monkeypatch.setattr(deps, "SessionLocal", session_factory)

    async def exercise_request() -> None:
        gate_dependency = deps.global_execution_scope(_request(scope))
        acquired = await anext(gate_dependency)
        session_dependency = deps.db_session(acquired)
        session = next(session_dependency)
        events.append("endpoint")
        session.commit()

        with pytest.raises(StopIteration):
            next(session_dependency)
        with pytest.raises(StopAsyncIteration):
            await anext(gate_dependency)

    asyncio.run(exercise_request())
    engine.dispose()

    assert events == [
        "gate:acquire",
        "session:create",
        "gate:assert",
        "endpoint",
        "gate:assert",
        "gate:assert",
        "session:close",
        "gate:release",
    ]


@pytest.mark.parametrize(
    ("decision", "detail"),
    (
        (RouteDecision.MAINTENANCE, "database maintenance"),
        (RouteDecision.INDETERMINATE, "database gate indeterminate"),
    ),
)
def test_unavailable_gate_never_constructs_a_session(
    monkeypatch: pytest.MonkeyPatch,
    decision: RouteDecision,
    detail: str,
) -> None:
    events: list[str] = []
    scope = _Scope(events, decision=decision)
    calls = 0

    def session_factory(**_kwargs):
        nonlocal calls
        calls += 1
        raise AssertionError("Session must not be constructed")

    monkeypatch.setattr(deps, "SessionLocal", session_factory)

    async def acquire_scope() -> None:
        dependency = deps.global_execution_scope(_request(scope))
        await anext(dependency)

    with pytest.raises(HTTPException) as captured:
        asyncio.run(acquire_scope())

    assert captured.value.status_code == 503
    assert captured.value.detail == detail
    assert calls == 0
    assert events == ["gate:acquire", "gate:release"]


def test_fastapi_request_keeps_execution_scope_bound_across_threadpool_boundary() -> (
    None
):
    events: list[str] = []
    scope = _Scope(events)
    app = FastAPI()
    app.state.runtime_manager = _Runtime(scope)

    @app.get("/scope")
    def read_scope(
        acquired: object = Depends(deps.global_execution_scope),
    ) -> dict[str, bool]:
        return {"bound": current_execution_scope() is acquired}

    with TestClient(app) as client:
        response = client.get("/scope")

    assert response.status_code == 200
    assert response.json() == {"bound": True}
    assert events == ["gate:acquire", "gate:release"]


def test_session_construction_failure_is_a_maintenance_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scope = _Scope([])

    def unavailable(**_kwargs):
        raise ConnectionError("database unavailable")

    monkeypatch.setattr(deps, "SessionLocal", unavailable)
    dependency = deps.db_session(scope)

    with pytest.raises(HTTPException) as captured:
        next(dependency)

    assert captured.value.status_code == 503
    assert captured.value.detail == "database unavailable"


def test_endpoint_return_recheck_quarantines_a_lost_lease(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    scope = _Scope(events, fail_assertion=1)
    session = SimpleNamespace(close=lambda: events.append("session:close"))
    monkeypatch.setattr(deps, "SessionLocal", lambda **_kwargs: session)
    dependency = deps.db_session(scope)

    assert next(dependency) is session
    with pytest.raises(HTTPException) as captured:
        next(dependency)

    assert captured.value.status_code == 503
    assert captured.value.detail == "database gate became indeterminate"
    assert isinstance(scope.quarantined_by, ConnectionError)
    assert events == [
        "gate:assert",
        "gate:quarantine",
        "session:close",
    ]
