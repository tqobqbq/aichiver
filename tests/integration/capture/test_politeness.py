from __future__ import annotations

import threading

import time

import uuid

from datetime import timedelta

import pytest

import sqlalchemy as sa

from sqlalchemy.exc import IntegrityError

from aichiver.capture.politeness.postgres import (
    PostgresApexThrottle,
    RateLimitUnavailable,
)

from aichiver.execution_gates.gates import DataTransactionFence

from aichiver.capture.contracts import RateLimitDecision

from aichiver.time import (
    PROJECT_SECOND_HORIZON_UTC,
    PROJECT_SECOND_MAX,
)


class _ExecutionFence:
    def __init__(self, *, fail_on_assertion: int | None = None) -> None:
        self.assertions = 0
        self.fail_on_assertion = fail_on_assertion
        self.quarantined_by: BaseException | None = None

    def assert_active(self) -> None:
        self.assertions += 1
        if self.assertions == self.fail_on_assertion:
            raise ConnectionError("execution gate lease was lost")

    def quarantine(self, cause: BaseException | None = None) -> None:
        self.quarantined_by = cause


def test_postgres_limiter_fails_closed_when_transaction_cannot_start(
    postgres_database_engine: sa.Engine,
) -> None:
    engine = postgres_database_engine

    @sa.event.listens_for(engine, "checkout")
    def unavailable_connection(*_args) -> None:
        raise OSError("database unavailable")

    throttle = PostgresApexThrottle(
        engine=engine,
        windows=((60.0, 10),),
    )
    fence = _ExecutionFence()
    try:
        with pytest.raises(RateLimitUnavailable, match="could not be settled"):
            throttle.reserve(
                "example.com",
                cost=10,
                execution_scope=fence,
            )
        assert fence.assertions == 2
        assert fence.quarantined_by is None
        assert throttle.status()["observed_error_count"] == 1
    finally:
        sa.event.remove(engine, "checkout", unavailable_connection)


def test_postgres_limiter_writes_exact_horizon_but_rejects_overflow(
    monkeypatch: pytest.MonkeyPatch,
    postgres_database_engine: sa.Engine,
) -> None:
    from aichiver.db.models import ApexRateLimitWindow

    engine = postgres_database_engine
    exact_hostname = f"rate-limit-horizon-{uuid.uuid4().hex}.example"
    overflow_hostname = f"rate-limit-overflow-{uuid.uuid4().hex}.example"
    throttle = PostgresApexThrottle(engine=engine, windows=((1.0, 1),))
    monkeypatch.setattr(
        throttle,
        "_read_database_time",
        lambda _connection: (
            PROJECT_SECOND_HORIZON_UTC - timedelta(seconds=1),
            PROJECT_SECOND_MAX - 1,
        ),
    )

    decision = throttle.reserve(
        exact_hostname,
        execution_scope=_ExecutionFence(),
    )

    assert decision.allowed and decision.reserved
    with engine.connect() as connection:
        row = connection.execute(
            sa.text(
                "SELECT window_started_at, window_ends_at "
                "FROM apex_rate_limit_windows "
                "WHERE apex_hostname = :hostname"
            ),
            {"hostname": exact_hostname},
        ).one()
    assert tuple(row) == (PROJECT_SECOND_MAX - 1, PROJECT_SECOND_MAX)

    monkeypatch.setattr(
        throttle,
        "_read_database_time",
        lambda _connection: (
            PROJECT_SECOND_HORIZON_UTC,
            PROJECT_SECOND_MAX,
        ),
    )
    with pytest.raises(RateLimitUnavailable, match="could not be settled") as caught:
        throttle.reserve(
            overflow_hostname,
            execution_scope=_ExecutionFence(),
        )
    assert isinstance(caught.value.__cause__, ValueError)
    assert "ProjectSecond horizon" in str(caught.value.__cause__)

    with engine.begin() as connection:
        overflow_count = connection.scalar(
            sa.select(sa.func.count())
            .select_from(ApexRateLimitWindow)
            .where(ApexRateLimitWindow.apex_hostname == overflow_hostname)
        )
        connection.execute(
            sa.delete(ApexRateLimitWindow).where(
                ApexRateLimitWindow.apex_hostname == exact_hostname
            )
        )
    assert overflow_count == 0


def _boundary_test_throttle(
    monkeypatch: pytest.MonkeyPatch,
    engine: sa.Engine,
) -> PostgresApexThrottle:
    monkeypatch.setattr(
        "aichiver.db.session.acquire_sqlalchemy_data_transaction_fence",
        lambda *_args, **_kwargs: None,
    )
    throttle = PostgresApexThrottle(engine=engine, windows=((60.0, 10),))
    monkeypatch.setattr(throttle, "_read_windows", lambda *_args: {})
    monkeypatch.setattr(
        "aichiver.capture.politeness.postgres._database_decision",
        lambda *_args, **_kwargs: (
            RateLimitDecision(
                apex_id="example.com",
                allowed=True,
                reserved=True,
                retry_after_seconds=0.0,
            ),
            [],
        ),
    )
    return throttle


def test_postgres_limiter_quarantines_when_precommit_fence_is_lost(
    monkeypatch: pytest.MonkeyPatch,
    postgres_database_engine: sa.Engine,
) -> None:
    throttle = _boundary_test_throttle(monkeypatch, postgres_database_engine)
    fence = _ExecutionFence(fail_on_assertion=2)
    with pytest.raises(RateLimitUnavailable, match="could not be settled"):
        throttle.reserve("example.com", execution_scope=fence)
    assert fence.assertions == 2
    assert isinstance(fence.quarantined_by, ConnectionError)


def test_postgres_limiter_quarantines_unknown_commit_outcome(
    monkeypatch: pytest.MonkeyPatch,
    postgres_database_engine: sa.Engine,
) -> None:
    engine = postgres_database_engine
    throttle = _boundary_test_throttle(monkeypatch, engine)
    fence = _ExecutionFence()

    @sa.event.listens_for(engine, "commit")
    def lose_commit_reply(_connection) -> None:
        raise OSError("commit reply was lost")

    with pytest.raises(RateLimitUnavailable, match="could not be settled"):
        throttle.reserve("example.com", execution_scope=fence)
    assert fence.assertions >= 2
    assert isinstance(fence.quarantined_by, OSError)


def test_postgres_limiter_does_not_quarantine_known_commit_rejection(
    monkeypatch: pytest.MonkeyPatch,
    postgres_database_engine: sa.Engine,
) -> None:
    engine = postgres_database_engine
    throttle = _boundary_test_throttle(monkeypatch, engine)
    fence = _ExecutionFence()

    @sa.event.listens_for(engine, "commit")
    def reject_commit(_connection) -> None:
        raise IntegrityError("COMMIT", None, ValueError("known rejection"))

    with pytest.raises(RateLimitUnavailable, match="could not be settled"):
        throttle.reserve("example.com", execution_scope=fence)
    assert fence.assertions >= 2
    assert fence.quarantined_by is None


def test_postgres_limiter_borrows_parent_exclusive_data_fence(
    monkeypatch: pytest.MonkeyPatch,
    postgres_database_engine: sa.Engine,
) -> None:
    throttle = _boundary_test_throttle(monkeypatch, postgres_database_engine)
    fence = _ExecutionFence()
    monkeypatch.setattr(
        "aichiver.db.session.acquire_sqlalchemy_data_transaction_fence",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("borrowed exclusive fence must not be reacquired")
        ),
    )
    decision = throttle.reserve(
        "example.com",
        execution_scope=fence,
        parent_data_transaction_fence=DataTransactionFence.validation(),
        deadline_monotonic=time.monotonic() + 1.0,
    )
    assert decision.allowed is True
    assert fence.assertions >= 3
    assert fence.quarantined_by is None


def test_postgres_limiter_rejects_expired_helper_deadline(
    monkeypatch: pytest.MonkeyPatch,
    postgres_database_engine: sa.Engine,
) -> None:
    throttle = _boundary_test_throttle(monkeypatch, postgres_database_engine)
    with pytest.raises(RateLimitUnavailable, match="deadline exceeded"):
        throttle.reserve(
            "example.com",
            execution_scope=_ExecutionFence(),
            parent_data_transaction_fence=DataTransactionFence.validation(),
            deadline_monotonic=time.monotonic() - 1.0,
        )


def test_postgres_limiter_coordinates_concurrent_instances(
    postgres_database_engine: sa.Engine,
) -> None:
    from aichiver.db.models import ApexRateLimitWindow

    engine = postgres_database_engine
    hostname = f"rate-limit-{uuid.uuid4().hex}.example"
    first = PostgresApexThrottle(engine=engine, windows=((60.0, 10),))
    second = PostgresApexThrottle(engine=engine, windows=((60.0, 10),))
    barrier = threading.Barrier(21)
    outcomes: list[bool] = []
    errors: list[BaseException] = []
    result_lock = threading.Lock()

    def run(index: int) -> None:
        try:
            barrier.wait(timeout=10.0)
            decision = (first if index % 2 else second).reserve(
                hostname,
                execution_scope=_ExecutionFence(),
            )
            with result_lock:
                outcomes.append(decision.allowed)
        except BaseException as exc:
            with result_lock:
                errors.append(exc)

    threads = [threading.Thread(target=run, args=(index,)) for index in range(20)]
    try:
        for thread in threads:
            thread.start()
        barrier.wait(timeout=10.0)
        for thread in threads:
            thread.join(timeout=10.0)

        assert errors == []
        assert len(outcomes) == 20
        assert sum(outcomes) == 10
    finally:
        with engine.begin() as connection:
            connection.execute(
                sa.delete(ApexRateLimitWindow).where(
                    ApexRateLimitWindow.apex_hostname == hostname
                )
            )
