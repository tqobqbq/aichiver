from __future__ import annotations

from collections import deque

from threading import Lock, Thread

import time

import pytest

from sqlalchemy.orm import Session

from aichiver.application.execution.coordination.leadership import (
    CoordinatorLeadershipUnavailable,
    PostgresCoordinatorLeadership,
)


class _Session(Session):
    def __init__(self, answers: list[object]) -> None:
        super().__init__()
        self.answers = deque(answers)
        self.closes = 0
        self.active_calls = 0
        self.max_active_calls = 0
        self._calls_lock = Lock()
        self.delay_seconds = 0.0
        self.connection_options: dict[str, object] | None = None

    def connection(self, *, execution_options=None, **_kwargs):
        self.connection_options = execution_options
        return self

    def scalar(self, *_args, **_kwargs):
        with self._calls_lock:
            self.active_calls += 1
            self.max_active_calls = max(self.max_active_calls, self.active_calls)
        try:
            if self.delay_seconds:
                time.sleep(self.delay_seconds)
            value = self.answers.popleft()
            if isinstance(value, BaseException):
                raise value
            return value
        finally:
            with self._calls_lock:
                self.active_calls -= 1

    def close(self) -> None:
        self.closes += 1


def test_leadership_acquire_probe_and_release_end_their_transactions() -> None:
    session = _Session([4321, True, True, True])
    leadership = PostgresCoordinatorLeadership(session)

    leadership.assert_held()
    leadership.close()
    leadership.close()

    assert session.connection_options == {"isolation_level": "AUTOCOMMIT"}
    assert session.closes == 1


def test_leadership_contention_fails_closed_and_closes_the_session() -> None:
    session = _Session([4321, False])

    with pytest.raises(CoordinatorLeadershipUnavailable, match="another"):
        PostgresCoordinatorLeadership(session)

    assert session.closes == 1


def test_parallel_hold_checks_serialize_the_dedicated_session() -> None:
    session = _Session([4321, True, True, True, True])
    leadership = PostgresCoordinatorLeadership(session)
    session.delay_seconds = 0.02
    failures: list[BaseException] = []

    def verify() -> None:
        try:
            leadership.assert_held()
        except BaseException as failure:
            failures.append(failure)

    threads = [Thread(target=verify) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert failures == []
    assert session.max_active_calls == 1


def test_failed_hold_check_permanently_blocks_that_leadership() -> None:
    session = _Session([4321, True, ConnectionError("connection lost")])
    leadership = PostgresCoordinatorLeadership(session)

    with pytest.raises(CoordinatorLeadershipUnavailable, match="verified"):
        leadership.assert_held()
    with pytest.raises(CoordinatorLeadershipUnavailable, match="closed"):
        leadership.assert_held()

    assert session.closes == 1


def test_hold_check_preserves_process_termination_signals() -> None:
    session = _Session([4321, True, KeyboardInterrupt()])
    leadership = PostgresCoordinatorLeadership(session)

    with pytest.raises(KeyboardInterrupt):
        leadership.assert_held()

    assert session.closes == 1
