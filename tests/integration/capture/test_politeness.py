from __future__ import annotations

import threading
import time
import uuid

import pytest
import sqlalchemy as sa

from aichiver.capture.politeness.postgres import PostgresApexThrottle, RateLimitUnavailable
from aichiver.db.models import ApexRateLimitWindow


def _used(engine: sa.Engine, hostname: str) -> dict[int, int]:
    with engine.connect() as connection:
        return dict(connection.execute(
            sa.select(ApexRateLimitWindow.duration_seconds, ApexRateLimitWindow.used_cost)
            .where(ApexRateLimitWindow.apex_hostname == hostname)
        ).all())


def test_admission_charges_every_window_and_denial_writes_nothing(postgres_database_engine: sa.Engine) -> None:
    throttle = PostgresApexThrottle(engine=postgres_database_engine, windows=((60, 20), (3600, 30)))

    assert throttle.reserve("example.com", cost=10) is None
    assert throttle.reserve("example.com", cost=10) is None
    retry_after = throttle.reserve("example.com", cost=10)

    assert retry_after is not None and 50 < retry_after <= 61  # window ends are whole seconds
    assert _used(postgres_database_engine, "example.com") == {60: 20, 3600: 20}
    assert throttle.reserve("other.example", cost=10) is None


@pytest.mark.parametrize("event", ["checkout", "commit"])
def test_unsettled_reservations_fail_closed(postgres_database_engine: sa.Engine, event: str) -> None:
    def fail(*_args: object) -> None:
        raise OSError("database unavailable")

    sa.event.listen(postgres_database_engine, event, fail)
    try:
        with pytest.raises(RateLimitUnavailable, match="could not be settled"):
            PostgresApexThrottle(engine=postgres_database_engine, windows=((60, 10),)).reserve("example.com", cost=1)
    finally:
        sa.event.remove(postgres_database_engine, event, fail)
    assert _used(postgres_database_engine, "example.com") == {}


def test_expired_deadline_reserves_nothing(postgres_database_engine: sa.Engine) -> None:
    throttle = PostgresApexThrottle(engine=postgres_database_engine, windows=((60, 10),))

    with pytest.raises(RateLimitUnavailable, match="deadline exceeded"):
        throttle.reserve("example.com", cost=1, deadline_monotonic=time.monotonic() - 1.0)
    assert _used(postgres_database_engine, "example.com") == {}


def test_concurrent_instances_share_one_window(postgres_database_engine: sa.Engine) -> None:
    hostname = f"rate-limit-{uuid.uuid4().hex}.example"
    throttles = [PostgresApexThrottle(engine=postgres_database_engine, windows=((60, 10),)) for _ in range(2)]
    barrier = threading.Barrier(20)
    outcomes: list[float | None] = []
    lock = threading.Lock()

    def run(index: int) -> None:
        barrier.wait(timeout=10.0)
        outcome = throttles[index % 2].reserve(hostname, cost=1)
        with lock:
            outcomes.append(outcome)

    threads = [threading.Thread(target=run, args=(index,)) for index in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30.0)

    assert len(outcomes) == 20
    assert outcomes.count(None) == 10
    assert _used(postgres_database_engine, hostname) == {60: 10}
