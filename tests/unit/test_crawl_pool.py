"""Threadpool crawl dispatch + the shared politeness throttle."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.application.crawl_pool import CrawlPool
from webarchiver.application.frontier import FrontierRunner
from webarchiver.application.sweep_frontier import SweepItem, SweepOutcome
from webarchiver.candidate_discovery.fast_feedback import FAST_LANE
from webarchiver.capture.politeness import ApexThrottle
from webarchiver.db.models import ApexDomain, FullDomain, GetCapture, GetUrl
from webarchiver.db.session import Base


class _FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_throttle_session_is_serial_per_apex() -> None:
    throttle = ApexThrottle(min_interval_seconds=0.0)
    entered = threading.Event()
    released = threading.Event()
    second_ran = threading.Event()

    def holder() -> None:
        with throttle.session("a.com"):
            entered.set()
            released.wait(timeout=5.0)

    def contender() -> None:
        with throttle.session("a.com"):
            second_ran.set()

    first = threading.Thread(target=holder)
    second = threading.Thread(target=contender)
    first.start()
    entered.wait(timeout=5.0)
    second.start()
    time.sleep(0.05)
    assert not second_ran.is_set()  # same apex: blocked while held
    released.set()
    first.join(timeout=5.0)
    second.join(timeout=5.0)
    assert second_ran.is_set()


def test_throttle_would_admit_reflects_slot_and_interval() -> None:
    clock = _FakeClock()
    throttle = ApexThrottle(min_interval_seconds=5.0, clock=clock, sleep=lambda _s: None)
    assert throttle.would_admit("a.com") is True
    with throttle.session("a.com"):
        assert throttle.would_admit("a.com") is False  # slot held
        assert throttle.would_admit("b.com") is True  # other apexes unaffected
        throttle.stamp("a.com")
    # slot free, but the politeness window has not elapsed
    assert throttle.would_admit("a.com") is False
    clock.now += 4.9
    assert throttle.would_admit("a.com") is False
    clock.now += 0.2
    assert throttle.would_admit("a.com") is True


def test_throttle_wait_turn_sleeps_out_the_interval() -> None:
    clock = _FakeClock()
    slept: list[float] = []

    def fake_sleep(seconds: float) -> None:
        slept.append(seconds)
        clock.now += seconds

    throttle = ApexThrottle(min_interval_seconds=3.0, clock=clock, sleep=fake_sleep)
    throttle.stamp("a.com")
    throttle.wait_turn("a.com")
    assert sum(slept) == pytest.approx(3.0)
    slept.clear()
    throttle.wait_turn("a.com")  # already due: no sleep
    assert slept == []


def test_throttle_jitter_extends_the_window_within_bounds() -> None:
    clock = _FakeClock()

    class FixedRng:
        @staticmethod
        def uniform(low: float, high: float) -> float:
            return high

    throttle = ApexThrottle(
        min_interval_seconds=2.0, jitter_seconds=3.0, rng=FixedRng(), clock=clock
    )
    throttle.stamp("x.com")
    clock.now += 4.9  # < 2 + 3
    assert throttle.would_admit("x.com") is False
    clock.now += 0.2
    assert throttle.would_admit("x.com") is True


def test_throttle_rejects_negative_intervals() -> None:
    with pytest.raises(ValueError):
        ApexThrottle(min_interval_seconds=-1.0)


def test_throttle_status_shape() -> None:
    throttle = ApexThrottle(min_interval_seconds=1.5, jitter_seconds=0.5)
    with throttle.session("a.com"):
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
                items.append(
                    SweepItem(
                        url_id=row.id,
                        url=row.original_url,
                        apex_id=apex.id,
                        apex_key=f"apex{apex_index}.com",
                    )
                )
        db.commit()
    finally:
        db.close()
    return items


def _capture_result(db, url_id: int):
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


def test_crawl_pool_executes_everything_with_apex_serial_dispatch(pool_db) -> None:
    _seed(pool_db, apexes=3, per_apex=4)
    lock = threading.Lock()
    active: dict[str, int] = {}
    concurrent_by_apex: dict[str, int] = {}

    class Exec:
        @staticmethod
        def execute_url(db, *, url, url_id):
            apex = url.split("//")[1].split("/")[0]
            with lock:
                active[apex] = active.get(apex, 0) + 1
                concurrent_by_apex[apex] = max(concurrent_by_apex.get(apex, 0), active[apex])
            time.sleep(0.01)
            with lock:
                active[apex] -= 1
            return _capture_result(db, url_id)

    runner = FrontierRunner(script_execution=Exec(), flush_every=1000)
    pool = CrawlPool(
        runner,
        workers=4,
        throttle=ApexThrottle(min_interval_seconds=0.0),
        session_factory=pool_db,
        idle_sleep_seconds=0.005,
    )

    # rounds cycle forever by design; bound by iterations to observe one round
    evidence = pool.crawl(max_seconds=30.0, max_iterations=12)

    assert evidence["profile"] == "crawl-pool-run-v1"
    assert evidence["status_counts"] == {"captured": 12}
    assert evidence["completed"] == 12
    # apex-serial dispatch: no apex ever had two requests in flight
    assert concurrent_by_apex and all(peak == 1 for peak in concurrent_by_apex.values())

    db = pool_db()
    try:
        stamped = db.query(GetUrl).filter(GetUrl.last_success_at.is_not(None)).count()
        assert stamped == 12
    finally:
        db.close()


def test_crawl_pool_defers_apex_not_yet_due(pool_db) -> None:
    """An apex inside its politeness window is deferred, not dispatched —
    the pool peeks the shared throttle rather than parking a worker on it."""
    _seed(pool_db, apexes=1, per_apex=2)

    class Exec:
        @staticmethod
        def execute_url(db, *, url, url_id):
            return _capture_result(db, url_id)

    runner = FrontierRunner(script_execution=Exec(), flush_every=1000)
    throttle = ApexThrottle(min_interval_seconds=3600.0)
    pool = CrawlPool(
        runner,
        workers=2,
        throttle=throttle,
        session_factory=pool_db,
        idle_sleep_seconds=0.005,
    )
    # The first execution stamps the apex (as the fetch primitive would);
    # the second item then sits behind the hour-long window.
    original = pool._execute

    def execute_and_stamp(item):
        try:
            return original(item)
        finally:
            throttle.stamp(item.apex_key)

    pool._execute = execute_and_stamp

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
            return _capture_result(db, url_id)

    runner = FrontierRunner(script_execution=Exec(), flush_every=1000)
    pool = CrawlPool(
        runner,
        workers=1,
        throttle=ApexThrottle(min_interval_seconds=0.0),
        session_factory=pool_db,
        idle_sleep_seconds=0.005,
    )

    evidence = pool.crawl(max_seconds=10.0, max_iterations=2)

    assert evidence["status_counts"].get("worker_error") == 1
    assert evidence["status_counts"].get("captured") == 1
    assert runner.sweep.status()["selected_count"] == 0  # crashed selection settled


# --- active crawl plans in the pool loop -----------------------------------------


def _register_plan_package(factory, tmp_path, body: str) -> int:
    from webarchiver.application.crawl_plans import register_plan
    from webarchiver.db.models import CrawlerScript

    package_dir = tmp_path / "site_packages" / "7"
    package_dir.mkdir(parents=True, exist_ok=True)
    (package_dir / "plans.py").write_text(body, encoding="utf-8")
    db = factory()
    try:
        script = CrawlerScript(script_path=str(package_dir / "plans.py"))
        db.add(script)
        db.flush()
        plan = register_plan(
            db,
            route_script_id=7,
            entrypoint="plans.py:full",
            now=datetime.now(UTC) - timedelta(seconds=1),
        )
        db.commit()
        return int(plan.id)
    finally:
        db.close()


def _plan_runner_for(tmp_path):
    from types import SimpleNamespace

    from webarchiver.application.crawl_plans import PlanRunner

    settings = SimpleNamespace(
        plan_max_fetches=100,
        plan_max_seconds=300.0,
        plan_failure_retry_seconds=3600.0,
        plan_degraded_after=3,
    )
    return PlanRunner(
        settings_provider=lambda: settings,
        package_dir_for=lambda script_id: tmp_path / "site_packages" / "7",
        script_root_provider=lambda: tmp_path,
    )


def test_crawl_pool_runs_due_plans_alongside_sweep(pool_db, tmp_path) -> None:
    from webarchiver.db.models import CrawlPlan

    _seed(pool_db, apexes=2, per_apex=1)
    plan_id = _register_plan_package(pool_db, tmp_path, "def full(ctx):\n    pass\n")

    class Exec:
        @staticmethod
        def execute_url(db, *, url, url_id):
            return _capture_result(db, url_id)

    runner = FrontierRunner(script_execution=Exec(), flush_every=1000)
    pool = CrawlPool(
        runner,
        workers=2,
        throttle=ApexThrottle(min_interval_seconds=0.0),
        session_factory=pool_db,
        idle_sleep_seconds=0.005,
        plan_runner=_plan_runner_for(tmp_path),
        plan_workers=1,
        plan_poll_seconds=0.0,
    )

    evidence = pool.crawl(max_seconds=10.0, max_iterations=2)

    assert evidence["status_counts"] == {"captured": 2}
    assert evidence["plans_dispatched"] == 1
    assert evidence["plan_status_counts"] == {"completed": 1}
    db = pool_db()
    try:
        assert db.get(CrawlPlan, plan_id).status == "done"
    finally:
        db.close()


def test_crawl_pool_exhaustion_waits_for_due_plans(pool_db, tmp_path) -> None:
    """An empty sweep with a due plan must run the plan, not stop early."""
    plan_id = _register_plan_package(pool_db, tmp_path, "def full(ctx):\n    pass\n")

    class Exec:
        @staticmethod
        def execute_url(db, *, url, url_id):  # pragma: no cover - sweep is empty
            raise AssertionError("no sweep items exist")

    runner = FrontierRunner(script_execution=Exec(), flush_every=1000)
    pool = CrawlPool(
        runner,
        workers=1,
        throttle=ApexThrottle(min_interval_seconds=0.0),
        session_factory=pool_db,
        idle_sleep_seconds=0.005,
        plan_runner=_plan_runner_for(tmp_path),
        plan_workers=1,
        plan_poll_seconds=0.0,
    )

    evidence = pool.crawl(max_seconds=10.0)

    assert evidence["stop_reason"] == "queue_exhausted"
    assert evidence["plan_status_counts"] == {"completed": 1}
    from webarchiver.db.models import CrawlPlan

    db = pool_db()
    try:
        assert db.get(CrawlPlan, plan_id).status == "done"
    finally:
        db.close()


def test_crawl_pool_without_plan_runner_keeps_legacy_shape(pool_db) -> None:
    _seed(pool_db, apexes=1, per_apex=1)

    class Exec:
        @staticmethod
        def execute_url(db, *, url, url_id):
            return _capture_result(db, url_id)

    runner = FrontierRunner(script_execution=Exec(), flush_every=1000)
    pool = CrawlPool(
        runner,
        workers=1,
        throttle=ApexThrottle(min_interval_seconds=0.0),
        session_factory=pool_db,
        idle_sleep_seconds=0.005,
    )

    evidence = pool.crawl(max_seconds=10.0, max_iterations=1)

    assert "plans_dispatched" not in evidence
    assert "plan_status_counts" not in evidence
