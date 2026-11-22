from __future__ import annotations

import asyncio
import time
from contextlib import contextmanager
from dataclasses import dataclass
from threading import Lock
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import anyio
import httpx
import pytest

from aichiver.api import operator
from aichiver.api.app import create_app
from aichiver.config import Settings
from aichiver.learning.topic.profile import TopicSeedUrl
from aichiver.packages.contracts import (
    HostProcessingError,
    PackageCallFailed,
    PackageCallTimedOut,
    PackageCellCrashed,
    PackageContractError,
    PackageSettlementFailed,
    PackageUnavailable,
)
from aichiver.authoring.state import STATE_AWAITING_REVIEW, STATE_DRAINING, STATE_PUBLISHING, STATE_QUEUED


class Db:
    def __init__(self):
        self.statements = []
        self.committed = False

    def execute(self, statement):
        self.statements.append(str(statement))
        return SimpleNamespace(one=lambda: (7, 5, 2))

    def commit(self):
        self.committed = True


@pytest.fixture
def setup_operator(monkeypatch: pytest.MonkeyPatch):
    db = Db()

    @contextmanager
    def sessions():
        yield db

    lock = Lock()
    resources = SimpleNamespace(
        session_factory=sessions,
        coordinator=SimpleNamespace(
            control_lock=lock,
            accepting=True,
            pool=SimpleNamespace(wait_idle=lambda **_kwargs: None),
        ),
    )
    app = create_app(settings=Settings(_env_file=None, app_origin="http://testserver"))
    app.state.resources = resources
    monkeypatch.setattr(operator, "get_settings", lambda: SimpleNamespace(app_origin="http://testserver"))
    monkeypatch.setattr(operator, "load_topic_profile", lambda _settings: SimpleNamespace(
        canonical_name="test-topic", seed_urls=(TopicSeedUrl("https://example.com/"),),
    ))
    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        yield resources, db, client


def test_seeding_calls_the_existing_package_runtime_inside_the_control_lock(
    setup_operator, monkeypatch: pytest.MonkeyPatch,
) -> None:
    resources, db, client = setup_operator
    calls = []

    def capture(*args, **kwargs):
        assert resources.coordinator.control_lock.locked()
        calls.append((args, kwargs))
        return {"status": "completed", "capture_id": "5"}

    resources.capture_requests = SimpleNamespace(submit=lambda db, **kwargs: kwargs, execute=capture)
    before = time.monotonic()
    response = client.post("/api/operator/topic/seed", json={"max_seconds": 10.0})

    assert response.status_code == 200
    assert response.json()["seeds"][0]["result"] == {"status": "completed", "capture_id": "5"}
    args, kwargs = calls[0]
    assert before + 10 <= kwargs["deadline_monotonic"] <= time.monotonic() + 10
    assert kwargs["propagate"] is False
    assert args[0] is db
    assert args[1]["url"] == "https://example.com/"
    assert 0 < args[1]["max_seconds"] <= 10.0
    assert not resources.coordinator.control_lock.locked()
    assert not db.committed


@dataclass
class PeriodicOutcome:
    plan_id: int
    status: str = "committed"


def test_periodic_run_uses_the_resident_runner_and_excludes_already_run_tasks(setup_operator) -> None:
    resources, _, client = setup_operator
    calls = []

    def run_next_due(_db, *, exclude_ids, deadline_monotonic):
        assert resources.coordinator.control_lock.locked()
        calls.append((set(exclude_ids), deadline_monotonic))
        return PeriodicOutcome(7) if len(calls) == 1 else None

    resources.periodic_runner = SimpleNamespace(run_next_due=run_next_due)
    response = client.post("/api/operator/periodic/run", json={"max_tasks": 3, "max_seconds": 10.0})

    assert response.status_code == 200
    assert response.json() == {
        "ran": 1, "stop_reason": "queue_exhausted",
        "outcomes": [{"plan_id": 7, "status": "committed"}],
    }
    assert [call[0] for call in calls] == [set(), {7}]
    assert calls[0][1] == calls[1][1]
    assert not resources.coordinator.control_lock.locked()


@pytest.mark.parametrize("initial_state", [STATE_QUEUED, STATE_DRAINING])
def test_run_topic_only_advances_jobs_created_by_this_slice_and_stops_at_review(
    setup_operator, monkeypatch: pytest.MonkeyPatch, initial_state,
) -> None:
    resources, _, client = setup_operator
    state = initial_state
    calls = []

    def run_next(_db, *, deadline_monotonic):
        assert resources.coordinator.control_lock.locked()
        calls.append(("crawl", deadline_monotonic))
        return {"status": "completed", "automatic_authoring_job_id": 42}

    def flush(_db):
        assert resources.coordinator.control_lock.locked()
        calls.append(("flush", None))

    def get_job(job_id):
        assert job_id == 42
        return SimpleNamespace(state=state)

    def run_once(job_id, *, deadline_monotonic):
        nonlocal state
        assert resources.coordinator.control_lock.locked()
        assert job_id == 42
        calls.append(("authoring", deadline_monotonic))
        state = STATE_AWAITING_REVIEW
        return True

    resources.frontier_runner = SimpleNamespace(run_next=run_next, flush=flush)
    resources.periodic_runner = SimpleNamespace(run_next_due=lambda *_args, **_kwargs: None)
    resources.workflow = SimpleNamespace(run_once=run_once)
    monkeypatch.setattr(operator, "AuthoringJobRepository", lambda _db: SimpleNamespace(get_job=get_job))

    response = client.post("/api/operator/topic/run", json={
        "seed": False, "max_iterations": 1, "max_seconds": 10.0,
    })

    assert response.status_code == 200
    result = response.json()
    assert result["phases"]["authoring"] == [{"job_id": 42, "state": "awaiting_review"}]
    assert [call[0] for call in calls] == ["crawl", "flush", "authoring"]
    assert calls[0][1] == calls[-1][1]
    assert "totals" not in result
    assert not resources.coordinator.control_lock.locked()


def test_operator_never_advances_a_job_into_publication(setup_operator, monkeypatch: pytest.MonkeyPatch) -> None:
    resources, _, _ = setup_operator
    monkeypatch.setattr(operator, "AuthoringJobRepository", lambda _db: SimpleNamespace(
        get_job=lambda _job_id: SimpleNamespace(state=STATE_PUBLISHING),
    ))
    resources.workflow = SimpleNamespace(run_once=lambda *_args, **_kwargs: pytest.fail("operator must not publish"))
    result = operator._authoring(resources, {42}, deadline=float("inf"))
    assert result == [{"job_id": 42, "state": "publishing"}]


def test_topic_run_collects_jobs_created_while_processing_seeds(setup_operator, monkeypatch):
    resources, _, client = setup_operator
    resources.capture_requests = SimpleNamespace(
        submit=lambda db, **kwargs: 1,
        execute=lambda db, identity, **kwargs: {"status": "completed", "automatic_authoring_job_id": 42},
    )
    monkeypatch.setattr(operator, "_crawl", lambda *args, **kwargs: {})
    seen = []
    monkeypatch.setattr(operator, "_authoring", lambda resources, jobs, **kwargs: seen.append(jobs) or [])
    response = client.post("/api/operator/topic/run", json={"seed": True, "max_iterations": 1})
    assert response.status_code == 200
    assert seen == [{42}]


def test_run_topic_preserves_frontier_and_periodic_failure_details(setup_operator) -> None:
    resources, _, client = setup_operator
    frontier_outcomes = [
        {"url_id": -7, "status": "settlement_failed", "error": "processing facts changed during the call"},
        {"url_id": -6, "status": "failed", "error": "PackageCallFailed: invalid source response"},
    ]
    pending = iter(frontier_outcomes)
    flushed = []

    @dataclass
    class FailedPeriodicOutcome:
        plan_id: int = -3
        status: str = "failed"
        error: str = "PackageCallFailed: RateLimitDeferred"

    periodic_outcome = FailedPeriodicOutcome()
    resources.frontier_runner = SimpleNamespace(
        run_next=lambda *_args, **_kwargs: next(pending),
        flush=lambda _db: flushed.append(True),
    )
    resources.periodic_runner = SimpleNamespace(
        run_next_due=lambda *_args, **_kwargs: periodic_outcome,
    )

    response = client.post("/api/operator/topic/run", json={
        "seed": False, "max_iterations": 3, "max_seconds": 10.0,
    })

    assert response.status_code == 200
    assert response.json()["phases"]["crawl"] == {
        "iterations": 3,
        "stop_reason": "max_iterations",
        "status_counts": {"settlement_failed": 1, "failed": 1},
        "periodic_status_counts": {"failed": 1},
        "outcomes": frontier_outcomes,
        "periodic_outcomes": [{
            "plan_id": -3,
            "status": "failed",
            "error": "PackageCallFailed: RateLimitDeferred",
        }],
    }
    assert flushed == [True]


def test_failed_package_call_releases_the_shared_coordinator_lock(
    setup_operator, monkeypatch: pytest.MonkeyPatch,
) -> None:
    resources, _, client = setup_operator

    def unavailable(*_args, **_kwargs):
        raise PackageUnavailable("package updating")

    resources.frontier_runner = SimpleNamespace(run_next=unavailable, flush=lambda db: None)
    response = client.post("/api/operator/topic/run", json={"seed": False})
    assert response.status_code == 503
    assert not resources.coordinator.control_lock.locked()


def test_waiting_for_the_coordinator_is_included_in_the_operation_deadline(setup_operator) -> None:
    resources, _, client = setup_operator
    lock = resources.coordinator.control_lock
    lock.acquire()
    try:
        response = client.post("/api/operator/topic/seed", json={"max_seconds": 0.01})
        assert response.status_code == 409
    finally:
        lock.release()


def test_resident_work_finishes_before_reset_or_capture_and_consumes_the_deadline(
    setup_operator, monkeypatch: pytest.MonkeyPatch,
) -> None:
    resources, db, client = setup_operator
    clock = [100.0]
    events = []
    monkeypatch.setattr(operator, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    def wait_idle(*, deadline_monotonic):
        assert resources.coordinator.control_lock.locked()
        assert deadline_monotonic == 110.0
        assert not db.statements
        clock[0] = 104.0
        events.append("idle")

    def reset_memory():
        assert events == ["idle"]
        assert db.committed
        events.append("reset")

    def capture(db, saved, *, propagate, deadline_monotonic):
        assert propagate is False
        assert events == ["idle", "reset"]
        assert saved["max_seconds"] == 6.0
        assert deadline_monotonic == 110.0
        events.append("capture")
        return {"status": "completed", "capture_kind": "get", "capture_id": "5"}

    resources.coordinator.pool.wait_idle = wait_idle
    resources.frontier_runner = SimpleNamespace(reset=reset_memory)
    resources.capture_requests = SimpleNamespace(submit=lambda db, **kwargs: kwargs, execute=capture)
    response = client.post("/api/operator/topic/seed", json={"reset": True, "max_seconds": 10.0})

    assert response.status_code == 200
    assert events == ["idle", "reset", "capture"]


def test_idle_wait_timeout_prevents_reset_and_releases_the_control_lock(setup_operator) -> None:
    resources, db, client = setup_operator

    def wait_idle(*, deadline_monotonic):
        assert resources.coordinator.control_lock.locked()
        raise TimeoutError("resident task is still running")

    resources.coordinator.pool.wait_idle = wait_idle
    response = client.post("/api/operator/topic/seed", json={"reset": True, "max_seconds": 0.01})

    assert response.status_code == 504
    assert db.statements == []
    assert not db.committed
    assert not resources.coordinator.control_lock.locked()


def test_shutdown_refuses_new_operator_actions(setup_operator) -> None:
    resources, _, client = setup_operator
    resources.coordinator.accepting = False
    assert client.post("/api/operator/topic/seed", json={}).status_code == 503


@pytest.mark.parametrize("payload", [{"max_seconds": 0}, {"max_tasks": 0}, {"function_name": "anything"}])
def test_operator_payloads_are_bounded_product_operations(setup_operator, payload) -> None:
    _, _, client = setup_operator
    assert client.post("/api/operator/periodic/run", json=payload).status_code == 422


@pytest.mark.parametrize("failure,status", [
    (PackageCallFailed("ValueError", "bad script result"), 502),
    (PackageContractError("invalid contract"), 502),
    (PackageCallTimedOut("deadline"), 504),
    (PackageCellCrashed("cell lost"), 503),
    (HostProcessingError("host processing failed"), 503),
    (PackageSettlementFailed("settlement failed"), 503),
    (PackageUnavailable("package unavailable"), 503),
])
def test_operator_maps_package_failures_without_losing_details(setup_operator, failure, status):
    resources, _, client = setup_operator

    def execute(*_args, **_kwargs):
        raise failure

    resources.frontier_runner = SimpleNamespace(run_next=execute, flush=lambda db: None)
    response = client.post("/api/operator/topic/run", json={"seed": False})
    assert response.status_code == status
    assert response.json() == {"detail": str(failure)}
    assert not resources.coordinator.control_lock.locked()


def test_operator_requires_same_origin_json(setup_operator) -> None:
    _, _, client = setup_operator
    assert client.post("/api/operator/topic/seed", json={}, headers={"Origin": "https://elsewhere.example"}).status_code == 403
    assert client.post("/api/operator/topic/seed", content="{}", headers={"Content-Type": "text/plain"}).status_code == 415


def test_script_cancel_does_not_wait_for_coordinator_control_lock(setup_operator):
    resources, _, client = setup_operator
    calls = []
    resources.package_runtime = SimpleNamespace(cancel=lambda run: calls.append(run) or True)
    with resources.coordinator.control_lock:
        response = client.post("/api/operator/scripts/run-1/cancel", json={})
    assert response.status_code == 200
    assert response.json() == {"run_id": "run-1", "stopped": True}
    assert calls == ["run-1"]


def test_script_cancel_does_not_need_a_free_sync_endpoint_worker(monkeypatch):
    calls = []
    app = FastAPI()
    app.state.resources = SimpleNamespace(
        package_runtime=SimpleNamespace(cancel=lambda run: calls.append(run) or True),
    )
    app.include_router(operator.router)
    monkeypatch.setattr(
        operator, "get_settings", lambda: SimpleNamespace(app_origin="http://testserver"),
    )

    async def saturated_server():
        limiter = anyio.to_thread.current_default_thread_limiter()
        original_tokens = limiter.total_tokens
        occupied_worker = object()
        limiter.total_tokens = 1
        limiter.acquire_on_behalf_of_nowait(occupied_worker)
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://testserver",
                headers={"Origin": "http://testserver"},
            ) as client:
                response = await asyncio.wait_for(
                    client.post("/api/operator/scripts/run-1/cancel", json={}),
                    timeout=2,
                )
                assert response.status_code == 200
                assert response.json() == {"run_id": "run-1", "stopped": True}
        finally:
            limiter.release_on_behalf_of(occupied_worker)
            limiter.total_tokens = original_tokens

    asyncio.run(saturated_server())
    assert calls == ["run-1"]


def test_reset_reloads_the_resident_queue_only_after_commit(setup_operator, monkeypatch: pytest.MonkeyPatch) -> None:
    resources, db, client = setup_operator
    resets = []

    def reset_memory():
        assert db.committed
        assert resources.coordinator.control_lock.locked()
        resets.append(True)

    resources.frontier_runner = SimpleNamespace(reset=reset_memory)
    monkeypatch.setattr(operator, "load_topic_profile", lambda _settings: SimpleNamespace(
        canonical_name="test-topic", seed_urls=(),
    ))
    response = client.post("/api/operator/topic/seed", json={"reset": True})

    assert response.status_code == 200
    assert resets == [True]
    assert any("UPDATE get_url_states" in statement for statement in db.statements)
    assert any("DELETE FROM sweep_state" in statement for statement in db.statements)
