from __future__ import annotations

from collections import deque
from threading import Lock, Thread
import time

import pytest
from sqlalchemy.orm import Session

from aichiver.infra import postgres_locks
from aichiver.infra.postgres_locks import CoordinatorLeadership, CoordinatorLeadershipUnavailable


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


@pytest.fixture
def unthrottled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(postgres_locks, "_CHECK_INTERVAL_SECONDS", 0.0)


def test_leadership_holds_an_autocommit_lock_until_released(unthrottled) -> None:
    session = _Session([True, True, True])
    leadership = CoordinatorLeadership(session)

    leadership.assert_held()
    leadership.close()
    leadership.close()

    assert session.connection_options == {"isolation_level": "AUTOCOMMIT"}
    assert (session.closes, list(session.answers)) == (1, [])
    with pytest.raises(CoordinatorLeadershipUnavailable, match="closed"):
        leadership.assert_held()


def test_leadership_contention_fails_closed_and_closes_the_session() -> None:
    session = _Session([False])

    with pytest.raises(CoordinatorLeadershipUnavailable, match="another"):
        CoordinatorLeadership(session)

    assert session.closes == 1


def test_hold_checks_are_throttled() -> None:
    session = _Session([True])
    leadership = CoordinatorLeadership(session)

    for _ in range(3):
        leadership.assert_held()

    assert session.closes == 0


def test_parallel_hold_checks_serialize_the_dedicated_session(unthrottled) -> None:
    session = _Session([True, True, True, True])
    leadership = CoordinatorLeadership(session)
    session.delay_seconds = 0.02

    threads = [Thread(target=leadership.assert_held) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert (session.max_active_calls, list(session.answers)) == (1, [])


@pytest.mark.parametrize(
    ("answer", "message"), [(False, "lost"), (ConnectionError("connection lost"), "verified")]
)
def test_failed_hold_check_permanently_blocks_that_leadership(unthrottled, answer, message) -> None:
    session = _Session([True, answer])
    leadership = CoordinatorLeadership(session)

    with pytest.raises(CoordinatorLeadershipUnavailable, match=message):
        leadership.assert_held()
    with pytest.raises(CoordinatorLeadershipUnavailable, match="closed"):
        leadership.assert_held()

    assert session.closes == 1
