"""Threadpool crawl: apex-serial + politeness interval + batched settle."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.application.crawl_pool import ApexThrottle, CrawlPool
from webarchiver.application.frontier import FrontierRunner
from webarchiver.application.sweep_frontier import SweepItem, SweepOutcome
from webarchiver.candidate_discovery.fast_feedback import FAST_LANE
from webarchiver.db.models import ApexDomain, FullDomain, GetCapture, GetUrl
from webarchiver.db.session import Base


class _FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_throttle_is_serial_per_apex() -> None:
    throttle = ApexThrottle(min_interval_seconds=0.0)
    assert throttle.try_acquire(1) is True
    assert throttle.try_acquire(1) is False  # same apex: one in flight
    assert throttle.try_acquire(2) is True  # other apexes unaffected
    throttle.release(1)
    assert throttle.try_acquire(1) is True


def test_throttle_enforces_min_interval_after_completion() -> None:
    clock = _FakeClock()
    throttle = ApexThrottle(min_interval_seconds=5.0, clock=clock)
    assert throttle.try_acquire(1) is True
    clock.now += 1.0
    throttle.release(1)

    # serial slot is free, but the politeness window has not elapsed
    assert throttle.try_acquire(1) is False
    clock.now += 4.9
    assert throttle.try_acquire(1) is False
    clock.now += 0.2
    assert throttle.try_acquire(1) is True


def test_throttle_jitter_extends_the_window_within_bounds() -> None:
    clock = _FakeClock()

    class FixedRng:
        @staticmethod
        def uniform(low: float, high: float) -> float:
            return high

    throttle = ApexThrottle(min_interval_seconds=2.0, jitter_seconds=3.0, rng=FixedRng(), clock=clock)
    throttle.try_acquire(7)
    throttle.release(7)
    clock.now += 4.9  # < 2 + 3
    assert throttle.try_acquire(7) is False
    clock.now += 0.2
    assert throttle.try_acquire(7) is True


def test_throttle_rejects_negative_intervals() -> None:
    with pytest.raises(ValueError):
        ApexThrottle(min_interval_seconds=-1.0)


def test_throttle_status_shape() -> None:
    throttle = ApexThrottle(min_interval_seconds=1.5, jitter_seconds=0.5)
    throttle.try_acquire(1)
    status = throttle.status()
    assert status["profile"] == "apex-throttle-status-v1"
    assert status["in_flight_count"] == 1
    assert status["min_interval_seconds"] == 1.5


@pytest.fixture()
def pool_db(tmp_path):
    # File-backed so each worker session gets its own connection (a shared
    # StaticPool connection is not safe under concurrent INSERTs).
    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'crawl-pool.sqlite'}",
        future=True,
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, future=True, expire_on_commit=False)
    FAST_LANE.clear()
    yield factory
    FAST_LANE.clear()
    engine.dispose()


def _seed(factory, *, apexes: int, per_apex: int) -> list[SweepItem]:
    db = factory()
    items: list[SweepItem] = []
    try:
        for apex_index in range(apexes):
            apex = ApexDomain(apex_hostname=f"apex{apex_index}.com", route_script_id=0)
            db.add(apex)
            db.flush()
            full_domain = FullDomain(apex_domain_id=apex.id, subdomain=None)
            db.add(full_domain)
            db.flush()
            for page in range(per_apex):
                row = GetUrl(
                    full_domain_id=full_domain.id,
                    scheme_code=1,
                    path=f"/p{page}",
                    original_url=f"https://apex{apex_index}.com/p{page}",
                )
                db.add(row)
                db.flush()
                items.append(SweepItem(url_id=row.id, url=row.original_url, apex_id=apex.id))
        db.commit()
    finally:
        db.close()
    return items


def _runner_recording(factory, concurrent_by_apex: dict[int, int], errors: list[str]):
    """A FrontierRunner whose execution records per-apex concurrency."""
    lock = threading.Lock()
    active: dict[int, int] = {}

    class Exec:
        @staticmethod
        def execute_url(db, *, url, url_id):
            apex_id = int(url.split("apex")[1].split(".")[0])
            with lock:
                active[apex_id] = active.get(apex_id, 0) + 1
                concurrent_by_apex[apex_id] = max(
                    concurrent_by_apex.get(apex_id, 0), active[apex_id]
                )
            time.sleep(0.01)
            with lock:
                active[apex_id] -= 1
            capture = GetCapture(url_id=url_id, script_id=0, artifact_id=0, http_status=200)
            db.add(capture)
            db.flush()
            from webarchiver.application.script_execution_types import ScriptExecutionResult

            return ScriptExecutionResult(
                script_path="scripts/route/0/0.py",
                script_id=0,
                capture_id=capture.id,
                capture_kind="get",
                result={"status": "ok"},
            )

    runner = FrontierRunner(script_execution=Exec(), flush_every=1000)
    _ = errors
    return runner


def test_crawl_pool_executes_everything_with_apex_serial_guarantee(pool_db) -> None:
    _seed(pool_db, apexes=3, per_apex=4)
    concurrent_by_apex: dict[int, int] = {}
    runner = _runner_recording(pool_db, concurrent_by_apex, [])
    pool = CrawlPool(
        runner,
        workers=4,
        min_interval_seconds=0.0,
        jitter_seconds=0.0,
        session_factory=pool_db,
        idle_sleep_seconds=0.005,
    )

    # rounds cycle forever by design; bound by iterations to observe one round
    evidence = pool.crawl(max_seconds=30.0, max_iterations=12)

    assert evidence["profile"] == "crawl-pool-run-v1"
    assert evidence["status_counts"] == {"captured": 12}
    assert evidence["completed"] == 12
    # apex-serial: no apex ever had two requests in flight
    assert concurrent_by_apex and all(peak == 1 for peak in concurrent_by_apex.values())

    db = pool_db()
    try:
        stamped = db.query(GetUrl).filter(GetUrl.last_success_at.is_not(None)).count()
        assert stamped == 12
    finally:
        db.close()


def test_crawl_pool_politeness_defers_same_apex_starts(pool_db) -> None:
    _seed(pool_db, apexes=1, per_apex=3)
    starts: list[float] = []
    lock = threading.Lock()

    class Exec:
        @staticmethod
        def execute_url(db, *, url, url_id):
            with lock:
                starts.append(time.monotonic())
            capture = GetCapture(url_id=url_id, script_id=0, artifact_id=0, http_status=200)
            db.add(capture)
            db.flush()
            from webarchiver.application.script_execution_types import ScriptExecutionResult

            return ScriptExecutionResult(
                script_path="scripts/route/0/0.py",
                script_id=0,
                capture_id=capture.id,
                capture_kind="get",
                result={"status": "ok"},
            )

    runner = FrontierRunner(script_execution=Exec(), flush_every=1000)
    pool = CrawlPool(
        runner,
        workers=3,
        min_interval_seconds=0.1,
        jitter_seconds=0.0,
        session_factory=pool_db,
        idle_sleep_seconds=0.005,
    )

    evidence = pool.crawl(max_seconds=30.0, max_iterations=3)

    assert evidence["status_counts"] == {"captured": 3}
    gaps = [second - first for first, second in zip(sorted(starts), sorted(starts)[1:])]
    assert all(gap >= 0.09 for gap in gaps), gaps  # min interval between same-apex starts


def test_crawl_pool_settles_deferred_items_without_stamping(pool_db) -> None:
    """Items selected but never attempted (budget hit) release the barrier
    without recording an attempt, so the next round re-selects them."""
    _seed(pool_db, apexes=1, per_apex=2)

    class Exec:
        @staticmethod
        def execute_url(db, *, url, url_id):
            capture = GetCapture(url_id=url_id, script_id=0, artifact_id=0, http_status=200)
            db.add(capture)
            db.flush()
            from webarchiver.application.script_execution_types import ScriptExecutionResult

            return ScriptExecutionResult(
                script_path="scripts/route/0/0.py",
                script_id=0,
                capture_id=capture.id,
                capture_kind="get",
                result={"status": "ok"},
            )

    runner = FrontierRunner(script_execution=Exec(), flush_every=1000)
    # Huge politeness interval: the second same-apex item can never start.
    pool = CrawlPool(
        runner,
        workers=2,
        min_interval_seconds=3600.0,
        jitter_seconds=0.0,
        session_factory=pool_db,
        idle_sleep_seconds=0.005,
    )

    evidence = pool.crawl(max_seconds=0.5)

    assert evidence["status_counts"] == {"captured": 1}
    db = pool_db()
    try:
        attempted = db.query(GetUrl).filter(GetUrl.last_attempted_at.is_not(None)).count()
        assert attempted == 1  # the deferred item was settled, not stamped
        assert runner.sweep.status()["selected_count"] == 0  # nothing leaked past the barrier
    finally:
        db.close()


def test_sweep_outcome_batched_updates_only_touch_their_columns(pool_db) -> None:
    """The executemany flush path preserves unrelated columns."""
    (item,) = _seed(pool_db, apexes=1, per_apex=1)
    db = pool_db()
    try:
        row = db.get(GetUrl, item.url_id)
        row.topic_score = 88
        db.commit()

        runner = FrontierRunner(script_execution=None, flush_every=100)
        runner.sweep.record_outcome(
            db,
            SweepOutcome(
                url_id=item.url_id,
                attempted_at=datetime.now(UTC),
                capture_id=5,
                content_signature="sig-1",
            ),
        )
        runner.flush(db)
        db.refresh(row)
        assert row.topic_score == 88
        assert row.last_capture_id == 5
        assert row.content_signature == "sig-1"
        assert row.last_success_at is not None
    finally:
        db.close()


def test_crawl_pool_survives_a_crashed_worker_and_settles_its_selection(pool_db) -> None:
    """An error that escapes run_selected must not abort the loop or leave the
    selection stuck against the round barrier."""
    _seed(pool_db, apexes=1, per_apex=2)
    calls = {"count": 0}

    class Exec:
        @staticmethod
        def execute_url(db, *, url, url_id):
            calls["count"] += 1
            if calls["count"] == 1:
                return "unsupported-result-type"  # run_selected raises RuntimeError
            capture = GetCapture(url_id=url_id, script_id=0, artifact_id=0, http_status=200)
            db.add(capture)
            db.flush()
            from webarchiver.application.script_execution_types import ScriptExecutionResult

            return ScriptExecutionResult(
                script_path="scripts/route/0/0.py",
                script_id=0,
                capture_id=capture.id,
                capture_kind="get",
                result={"status": "ok"},
            )

    runner = FrontierRunner(script_execution=Exec(), flush_every=1000)
    pool = CrawlPool(
        runner,
        workers=1,
        min_interval_seconds=0.0,
        jitter_seconds=0.0,
        session_factory=pool_db,
        idle_sleep_seconds=0.005,
    )

    evidence = pool.crawl(max_seconds=10.0, max_iterations=2)

    assert evidence["status_counts"].get("worker_error") == 1
    assert evidence["status_counts"].get("captured") == 1
    assert runner.sweep.status()["selected_count"] == 0  # crashed selection settled
