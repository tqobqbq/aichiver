"""Threadpool crawl dispatch + the shared politeness throttle."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from webarchiver.application.crawl_pool import CrawlPool
from webarchiver.application.frontier import FrontierRunner
from webarchiver.application.plan_scheduler import ActivePlanScheduler
from webarchiver.application.sweep_frontier import SweepItem, SweepOutcome
from webarchiver.candidate_discovery.fast_feedback import FAST_LANE
from webarchiver.capture.politeness import ApexThrottle, RateLimitDeferred
from webarchiver.db.enums import CaptureStatus
from webarchiver.db.models import (
    ApexDomain,
    Artifact,
    ArtifactFile,
    CrawlPlan,
    FullDomain,
    GetCapture,
    GetUrl,
    SchemeCode,
    SweepState,
)
from webarchiver.db.session import Base
from webarchiver.replay.urlkey_index import upsert_replay_urlkey_capture_index
from webarchiver.script_runtime.binding import capture_settlement_receipt
from webarchiver.script_runtime.contracts import CaptureDeferred, RateLimitDecision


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


@pytest.fixture(autouse=True)
def _accept_fixture_artifact_bytes(monkeypatch):
    """Crawl-pool fixtures model pack metadata without writing packfiles."""

    storage = SimpleNamespace(matches_content_identity=lambda *_args, **_kwargs: True)
    monkeypatch.setattr(
        "webarchiver.storage.factory.build_artifact_storage",
        lambda: storage,
    )


def _seed(factory, *, apexes: int, per_apex: int) -> list[SweepItem]:
    db = factory()
    items: list[SweepItem] = []
    try:
        if db.get(SchemeCode, 1) is None:
            db.add(SchemeCode(id=1, name="https"))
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
    url_row = db.get(GetUrl, url_id)
    artifact_file = ArtifactFile(written_bytes=1)
    db.add(artifact_file)
    db.flush()
    artifact = Artifact(
        file_id=artifact_file.id,
        offset=0,
        size_bytes=1,
        content_hash=f"{url_id:032x}",
    )
    db.add(artifact)
    db.flush()
    captured_at = datetime.now(UTC)
    capture = GetCapture(
        url_id=url_id,
        script_id=0,
        artifact_id=artifact.id,
        status=CaptureStatus.COMPLETED,
        http_status=200,
        final_url=url_row.original_url,
        started_at=captured_at,
        finished_at=captured_at,
    )
    db.add(capture)
    db.flush()
    upsert_replay_urlkey_capture_index(
        db,
        capture_kind="get",
        capture_id=capture.id,
    )
    receipt = capture_settlement_receipt(
        db,
        capture_kind="get",
        capture_id=capture.id,
    )
    url_row.last_attempted_at = captured_at
    url_row.last_success_at = captured_at
    url_row.last_http_status = 200
    url_row.last_capture_id = capture.id
    url_row.last_error_kind = None
    url_row.consecutive_failures = 0
    db.commit()
    from webarchiver.application.script_execution_types import ScriptExecutionResult

    return ScriptExecutionResult(
        script_path="scripts/route/0/0.py",
        script_id=0,
        capture_id=capture.id,
        capture_kind="get",
        result={"status": "ok"},
        settlement_receipt=receipt,
    )


def test_crawl_pool_executes_everything_with_worker_parallelism(pool_db) -> None:
    _seed(pool_db, apexes=3, per_apex=4)

    class Exec:
        @staticmethod
        def execute_url(db, *, url, url_id):
            time.sleep(0.01)
            return _capture_result(db, url_id)

    runner = FrontierRunner(script_execution=Exec(), flush_every=1000)
    pool = CrawlPool(
        runner,
        workers=4,
        throttle=ApexThrottle(windows=()),
        session_factory=pool_db,
        idle_sleep_seconds=0.005,
    )

    # rounds cycle forever by design; bound by iterations to observe one round
    evidence = pool.crawl(max_iterations=12)

    assert evidence["profile"] == "crawl-pool-run-v1"
    assert evidence["status_counts"] == {"captured": 12}
    assert evidence["completed"] == 12

    db = pool_db()
    try:
        stamped = db.query(GetUrl).filter(GetUrl.last_success_at.is_not(None)).count()
        assert stamped == 12
    finally:
        db.close()


def test_crawl_pool_rotates_authoritatively_rate_limited_item_to_fifo_tail(pool_db) -> None:
    items = _seed(pool_db, apexes=1, per_apex=2)
    executed: list[int] = []

    class Exec:
        @staticmethod
        def execute_url(db, *, url, url_id):
            executed.append(url_id)
            if url_id == items[0].url_id:
                raise RateLimitDeferred(
                    RateLimitDecision(
                        apex_id=items[0].apex_id,
                        allowed=False,
                        reserved=False,
                        retry_after_seconds=3600.0,
                        cost=10,
                    )
                )
            return _capture_result(db, url_id)

    runner = FrontierRunner(script_execution=Exec(), flush_every=1000)
    pool = CrawlPool(
        runner,
        workers=1,
        throttle=ApexThrottle(windows=()),
        session_factory=pool_db,
        idle_sleep_seconds=0.005,
    )
    evidence = pool.crawl(max_iterations=2)

    assert executed == [items[0].url_id, items[1].url_id]
    assert evidence["status_counts"] == {"captured": 1, "rate_limited": 1}
    db = pool_db()
    try:
        attempted = db.query(GetUrl).filter(GetUrl.last_attempted_at.is_not(None)).count()
        assert attempted == 1
        assert db.get(GetUrl, items[0].url_id).last_attempted_at is None
        assert runner.sweep.status()["selected_count"] == 0  # nothing leaked past the barrier
        assert runner.sweep.status()["queue_size"] == 1
    finally:
        db.close()


def test_crawl_pool_never_applies_global_throttle_before_routed_script(pool_db) -> None:
    (item,) = _seed(pool_db, apexes=1, per_apex=1)

    class Limiter:
        @staticmethod
        def peek(apex_id, *, cost=1):
            raise AssertionError("coordinator must not pre-empt the routed script policy")

        @staticmethod
        def would_admit(apex_id, *, cost=1):
            raise AssertionError("coordinator must not pre-empt the routed script policy")

        @staticmethod
        def status():
            return {"profile": "test-rate-limiter"}

    class Exec:
        @staticmethod
        def execute_url(db, *, url, url_id):
            return _capture_result(db, url_id)

    evidence = CrawlPool(
        FrontierRunner(script_execution=Exec(), flush_every=1000),
        workers=1,
        throttle=Limiter(),
        session_factory=pool_db,
        idle_sleep_seconds=0.001,
    ).crawl(max_iterations=1)

    assert evidence["status_counts"] == {"captured": 1}


def test_scan_quantum_yields_without_hiding_later_runnable_urls(pool_db) -> None:
    """A deferred first id goes behind the later runnable URL."""
    items = _seed(pool_db, apexes=2, per_apex=1)
    executed: list[int] = []

    class Exec:
        @staticmethod
        def execute_url(db, *, url, url_id):
            executed.append(url_id)
            if url_id == items[0].url_id:
                raise RateLimitDeferred(
                    RateLimitDecision(
                        apex_id=items[0].apex_id,
                        allowed=False,
                        reserved=False,
                        retry_after_seconds=30.0,
                        cost=10,
                    )
                )
            return _capture_result(db, url_id)

    runner = FrontierRunner(
        script_execution=Exec(),
        flush_every=1000,
        min_round_interval_seconds=0.0,
    )
    evidence = CrawlPool(
        runner,
        workers=1,
        throttle=ApexThrottle(windows=()),
        session_factory=pool_db,
        idle_sleep_seconds=0.001,
        sweep_scan_quantum=1,
    ).crawl(max_iterations=2)

    assert executed == [items[0].url_id, items[1].url_id]
    assert evidence["status_counts"] == {"captured": 1, "rate_limited": 1}
    db = pool_db()
    try:
        assert db.get(GetUrl, items[0].url_id).last_attempted_at is None
        assert db.get(GetUrl, items[1].url_id).last_success_at is not None
    finally:
        db.close()


def test_all_denied_queue_cycle_waits_for_earliest_apex_retry(pool_db, monkeypatch) -> None:
    """Only a complete worker-classified cycle may park the FIFO."""
    items = _seed(pool_db, apexes=2, per_apex=1)
    clock = {"now": 1000.0}
    sleeps: list[float] = []
    ready_at = {
        items[0].apex_id: 1008.0,
        items[1].apex_id: 1003.0,
    }

    def monotonic() -> float:
        return clock["now"]

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr("webarchiver.application.crawl_pool.time.monotonic", monotonic)
    monkeypatch.setattr("webarchiver.application.crawl_pool.time.sleep", sleep)

    class Exec:
        @staticmethod
        def execute_url(db, *, url, url_id):
            item = next(candidate for candidate in items if candidate.url_id == url_id)
            retry_after = max(0.0, ready_at[item.apex_id] - clock["now"])
            if retry_after > 0:
                raise RateLimitDeferred(
                    RateLimitDecision(
                        apex_id=item.apex_id,
                        allowed=False,
                        reserved=False,
                        retry_after_seconds=retry_after,
                        cost=10,
                    )
                )
            return _capture_result(db, url_id)

    evidence = CrawlPool(
        FrontierRunner(
            script_execution=Exec(),
            flush_every=1000,
            min_round_interval_seconds=0.0,
        ),
        workers=1,
        throttle=ApexThrottle(windows=()),
        session_factory=pool_db,
        idle_sleep_seconds=5.0,
        sweep_scan_quantum=2,
    ).crawl(max_iterations=3)

    assert sleeps[0] == pytest.approx(3.0)
    assert evidence["status_counts"] == {"rate_limited": 3}


def test_all_capture_deferred_cycle_waits_for_retry(pool_db, monkeypatch) -> None:
    """A temporary capture-route outage parks the FIFO like admission denial."""

    (item,) = _seed(pool_db, apexes=1, per_apex=1)
    clock = {"now": 1000.0}
    ready_at = 1003.0
    sleeps: list[float] = []

    monkeypatch.setattr(
        "webarchiver.application.crawl_pool.time.monotonic",
        lambda: clock["now"],
    )

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr("webarchiver.application.crawl_pool.time.sleep", sleep)

    class Exec:
        @staticmethod
        def execute_url(db, *, url, url_id):
            assert url_id == item.url_id
            retry_after = max(0.0, ready_at - clock["now"])
            if retry_after > 0:
                raise CaptureDeferred(
                    reason="proxy_pool_cooldown",
                    not_before=datetime.now(UTC) + timedelta(seconds=retry_after),
                )
            raise RuntimeError("synthetic post-retry stop")

    evidence = CrawlPool(
        FrontierRunner(
            script_execution=Exec(),
            flush_every=1000,
            min_round_interval_seconds=0.0,
        ),
        workers=1,
        throttle=ApexThrottle(windows=()),
        session_factory=pool_db,
        idle_sleep_seconds=10.0,
        sweep_scan_quantum=1,
    ).crawl(max_iterations=2)

    assert sleeps[0] == pytest.approx(3.0, abs=0.1)
    assert evidence["status_counts"] == {
        "capture_deferred": 1,
        "failed": 1,
    }


def test_all_denied_cycle_waits_for_every_in_flight_result(
    pool_db,
    monkeypatch,
) -> None:
    items = _seed(pool_db, apexes=2, per_apex=1)
    clock = {"now": 1000.0}
    first_denied = threading.Event()
    release_second = threading.Event()
    second_finished = threading.Event()
    sleep_called = threading.Event()

    monkeypatch.setattr(
        "webarchiver.application.crawl_pool.time.monotonic",
        lambda: clock["now"],
    )

    def sleep(seconds: float) -> None:
        assert second_finished.is_set(), "the queue parked before every worker result arrived"
        sleep_called.set()
        clock["now"] += seconds

    monkeypatch.setattr("webarchiver.application.crawl_pool.time.sleep", sleep)

    def release_after_observing_first_result() -> None:
        assert first_denied.wait(2.0)
        assert not sleep_called.wait(0.05)
        release_second.set()

    releaser = threading.Thread(target=release_after_observing_first_result)
    releaser.start()

    class Exec:
        @staticmethod
        def execute_url(db, *, url, url_id):
            item = next(candidate for candidate in items if candidate.url_id == url_id)
            if url_id == items[0].url_id:
                first_denied.set()
            else:
                assert release_second.wait(2.0)
                second_finished.set()
            raise RateLimitDeferred(
                RateLimitDecision(
                    apex_id=item.apex_id,
                    allowed=False,
                    reserved=False,
                    retry_after_seconds=10.0,
                    cost=10,
                )
            )

    evidence = CrawlPool(
        FrontierRunner(
            script_execution=Exec(),
            flush_every=1000,
            min_round_interval_seconds=0.0,
        ),
        workers=2,
        throttle=ApexThrottle(windows=()),
        session_factory=pool_db,
        idle_sleep_seconds=20.0,
        sweep_scan_quantum=2,
    ).crawl(max_iterations=3)
    releaser.join(timeout=2.0)

    assert not releaser.is_alive()
    assert sleep_called.is_set()
    assert evidence["status_counts"] == {"rate_limited": 3}


def test_fast_lane_front_insertion_interrupts_long_all_denied_wait(
    pool_db,
    monkeypatch,
) -> None:
    (ordinary,) = _seed(pool_db, apexes=1, per_apex=1)
    clock = {"now": 1000.0}
    sleeps: list[float] = []
    fast_url_id: list[int] = []
    executed: list[int] = []

    def monotonic() -> float:
        return clock["now"]

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock["now"] += seconds
        if fast_url_id:
            return
        with pool_db() as db:
            source = db.get(GetUrl, ordinary.url_id)
            row = GetUrl(
                full_domain_id=source.full_domain_id,
                scheme_code=1,
                path="/fast-after-park",
                original_url="https://apex0.com/fast-after-park",
            )
            db.add(row)
            db.commit()
            fast_url_id.append(row.id)
        assert FAST_LANE.push(fast_url_id[0]) is True

    monkeypatch.setattr("webarchiver.application.crawl_pool.time.monotonic", monotonic)
    monkeypatch.setattr("webarchiver.application.crawl_pool.time.sleep", sleep)

    class Exec:
        @staticmethod
        def execute_url(db, *, url, url_id):
            executed.append(url_id)
            if url_id == ordinary.url_id:
                raise RateLimitDeferred(
                    RateLimitDecision(
                        apex_id=ordinary.apex_id,
                        allowed=False,
                        reserved=False,
                        retry_after_seconds=100.0,
                        cost=10,
                    )
                )
            return _capture_result(db, url_id)

    evidence = CrawlPool(
        FrontierRunner(
            script_execution=Exec(),
            flush_every=1000,
            min_round_interval_seconds=0.0,
        ),
        workers=1,
        throttle=ApexThrottle(windows=()),
        session_factory=pool_db,
        idle_sleep_seconds=0.25,
        sweep_scan_quantum=1,
    ).crawl(max_iterations=2)

    assert sleeps == [pytest.approx(0.25)]
    assert executed == [ordinary.url_id, fast_url_id[0]]
    assert evidence["status_counts"] == {"captured": 1, "rate_limited": 1}


def test_rate_limit_queue_retry_does_not_start_a_new_sweep_round(
    pool_db,
    monkeypatch,
) -> None:
    """A FIFO retry remains in its current durable sweep round."""
    (item,) = _seed(pool_db, apexes=1, per_apex=1)
    clock = {"now": 1000.0}
    sleeps: list[float] = []
    ready_at = 1008.0

    def monotonic() -> float:
        return clock["now"]

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr("webarchiver.application.crawl_pool.time.monotonic", monotonic)
    monkeypatch.setattr("webarchiver.application.crawl_pool.time.sleep", sleep)

    class Exec:
        @staticmethod
        def execute_url(db, *, url, url_id):
            assert url_id == item.url_id
            retry_after = max(0.0, ready_at - clock["now"])
            if retry_after > 0:
                raise RateLimitDeferred(
                    RateLimitDecision(
                        apex_id=item.apex_id,
                        allowed=False,
                        reserved=False,
                        retry_after_seconds=retry_after,
                        cost=10,
                    )
                )
            return _capture_result(db, url_id)

    CrawlPool(
        FrontierRunner(
            script_execution=Exec(),
            flush_every=1000,
            min_round_interval_seconds=5.0,
        ),
        workers=1,
        throttle=ApexThrottle(windows=()),
        session_factory=pool_db,
        idle_sleep_seconds=10.0,
        sweep_scan_quantum=1,
    ).crawl(max_iterations=2)

    assert sleeps[0] == pytest.approx(8.0)


def test_sweep_outcome_batched_updates_only_touch_their_columns(pool_db) -> None:
    """The executemany flush path preserves unrelated columns."""
    (item,) = _seed(pool_db, apexes=1, per_apex=1)
    db = pool_db()
    try:
        row = db.get(GetUrl, item.url_id)
        row.topic_score = 88
        db.commit()

        capture_result = _capture_result(db, item.url_id)
        runner = FrontierRunner(script_execution=None, flush_every=100)
        runner.sweep.record_outcome(
            db,
            SweepOutcome(
                url_id=item.url_id,
                attempted_at=datetime.now(UTC),
                capture_id=capture_result.capture_id,
                capture_receipt=capture_result.settlement_receipt,
            ),
        )
        runner.flush(db)
        db.refresh(row)
        assert row.topic_score == 88
        assert row.last_capture_id == capture_result.capture_id
        assert row.last_success_at is not None
    finally:
        db.close()


def test_crawl_pool_survives_a_crashed_worker_and_settles_its_selection(pool_db) -> None:
    """An escaped worker error remains retryable through final flush/restart."""
    items = _seed(pool_db, apexes=1, per_apex=2)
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
        throttle=ApexThrottle(windows=()),
        session_factory=pool_db,
        idle_sleep_seconds=0.005,
    )

    evidence = pool.crawl(max_iterations=2)

    assert evidence["status_counts"].get("worker_error") == 1
    assert evidence["status_counts"].get("captured") == 1
    assert runner.sweep.status()["selected_count"] == 0
    assert runner.sweep.status()["queue_size"] == 1

    db = pool_db()
    try:
        # CrawlPool's exit safety flush cannot cross the unverified first URL.
        state = db.get(SweepState, 1)
        assert state is not None and state.cursor == items[0].url_id - 1
        assert db.get(GetUrl, items[0].url_id).last_attempted_at is None

        restarted = FrontierRunner(
            script_execution=Exec(),
            flush_every=1000,
            min_round_interval_seconds=0.0,
        )
        recovered = restarted.select_next(db)
        assert recovered is not None and recovered.url_id == items[0].url_id
    finally:
        db.close()


# --- active crawl plans in the pool loop -----------------------------------------


def _register_plan_package(factory, tmp_path, body: str) -> int:
    from webarchiver.application.crawl_plans import register_plan
    from webarchiver.db.models import CrawlerScript

    package_dir = tmp_path / "site_packages" / "7"
    package_dir.mkdir(parents=True, exist_ok=True)
    (package_dir / "plans.py").write_text(body, encoding="utf-8")
    db = factory()
    try:
        from webarchiver.db.enums import ScriptStatus

        script = CrawlerScript(
            script_path=str(package_dir / "plans.py"),
            status=ScriptStatus.ACTIVE,
            is_active=True,
        )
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


def _plan_runner_for(tmp_path, **settings_overrides):
    from types import SimpleNamespace

    from webarchiver.application.crawl_plans import PlanRunner

    settings = SimpleNamespace(
        **{
            "plan_max_fetches": 100,
            "plan_max_seconds": 300.0,
            "plan_failure_retry_seconds": 3600.0,
            "plan_degraded_after": 3,
            **settings_overrides,
        }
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
        throttle=ApexThrottle(windows=()),
        session_factory=pool_db,
        idle_sleep_seconds=0.005,
        plan_runner=_plan_runner_for(tmp_path),
        plan_workers=1,
        plan_poll_seconds=0.0,
    )

    evidence = pool.crawl(max_iterations=3)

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
        throttle=ApexThrottle(windows=()),
        session_factory=pool_db,
        idle_sleep_seconds=0.005,
        plan_runner=_plan_runner_for(tmp_path),
        plan_workers=1,
        plan_poll_seconds=0.0,
    )

    evidence = pool.crawl(max_iterations=1)

    assert evidence["stop_reason"] == "max_iterations"
    assert evidence["plan_status_counts"] == {"completed": 1}
    from webarchiver.db.models import CrawlPlan

    db = pool_db()
    try:
        assert db.get(CrawlPlan, plan_id).status == "done"
    finally:
        db.close()


def test_crawl_pool_continues_a_budget_sliced_plan_in_later_rounds(pool_db, tmp_path) -> None:
    plan_id = _register_plan_package(
        pool_db,
        tmp_path,
        "from webarchiver.capture.budget import charge_active_fetch\n"
        "def full(ctx):\n"
        "    charge_active_fetch()\n"
        "    charge_active_fetch()\n",
    )

    class Exec:
        @staticmethod
        def execute_url(db, *, url, url_id):  # pragma: no cover - sweep is empty
            raise AssertionError("no sweep items exist")

    runner = FrontierRunner(script_execution=Exec(), flush_every=1000)
    pool = CrawlPool(
        runner,
        workers=1,
        throttle=ApexThrottle(windows=()),
        session_factory=pool_db,
        idle_sleep_seconds=0.001,
        plan_runner=_plan_runner_for(tmp_path, plan_max_fetches=1),
        plan_workers=1,
        plan_poll_seconds=0.0,
    )

    evidence = pool.crawl(max_iterations=2)

    assert evidence["stop_reason"] == "max_iterations"
    assert evidence["plans_dispatched"] == 2
    assert evidence["plan_status_counts"]["continued"] == 2
    assert evidence["plan_scheduler"]["completed_rounds"] >= 2
    db = pool_db()
    try:
        assert db.get(CrawlPlan, plan_id).status == "active"
    finally:
        db.close()


def _seed_plan_rows(factory, next_run_times: list[datetime]) -> list[int]:
    db = factory()
    try:
        rows = []
        for index, next_run_at in enumerate(next_run_times):
            row = CrawlPlan(
                route_script_id=1000 + index,
                entrypoint=f"plans.py:plan_{index}",
                interval_seconds=60,
                status="active",
                next_run_at=next_run_at,
            )
            db.add(row)
            rows.append(row)
        db.commit()
        return [int(row.id) for row in rows]
    finally:
        db.close()


def test_active_plan_scheduler_scans_by_id_into_a_bounded_ready_queue(pool_db) -> None:
    now = datetime.now(UTC)
    plan_ids = _seed_plan_rows(
        pool_db,
        [
            now - timedelta(seconds=4),
            now + timedelta(hours=1),
            now - timedelta(seconds=2),
            now - timedelta(seconds=1),
        ],
    )
    scheduler = ActivePlanScheduler(ready_capacity=2, scan_batch_size=2)
    db = pool_db()
    try:
        first = scheduler.refill(db, now=now)
        assert first.enqueued == 2
        assert first.ready_count == 2
        assert scheduler.pop_ready() == plan_ids[0]

        second = scheduler.refill(db, now=now)
        assert second.enqueued == 1
        assert second.ready_count == 2
        assert scheduler.pop_ready() == plan_ids[2]
        assert scheduler.pop_ready() == plan_ids[3]
    finally:
        db.close()


def test_active_plan_scheduler_binds_python_due_cutoff_in_scan_sql(pool_db) -> None:
    due_cutoff = datetime(2001, 2, 3, 4, 5, 6, tzinfo=UTC)
    (plan_id,) = _seed_plan_rows(pool_db, [due_cutoff - timedelta(seconds=1)])
    scheduler = ActivePlanScheduler(ready_capacity=1, scan_batch_size=1)
    db = pool_db()
    statements: list[tuple[str, object]] = []

    def capture_sql(_conn, _cursor, statement, parameters, _context, _executemany) -> None:
        statements.append((statement, parameters))

    bind = db.get_bind()
    event.listen(bind, "before_cursor_execute", capture_sql)
    try:
        poll = scheduler.refill(db, now=due_cutoff)
    finally:
        event.remove(bind, "before_cursor_execute", capture_sql)
        db.close()

    assert poll.enqueued == 1
    assert scheduler.pop_ready() == plan_id
    scans = [
        (statement, parameters)
        for statement, parameters in statements
        if "ORDER BY crawl_plans.id ASC" in statement
        and "crawl_plans.next_run_at <=" in statement
    ]
    assert len(scans) == 1
    statement, parameters = scans[0]
    assert "CURRENT_TIMESTAMP" not in statement.upper()
    assert "2001-02-03 04:05:06" in repr(parameters)


def test_active_plan_scheduler_future_low_id_waits_for_next_round_after_cursor_passes_it(
    pool_db,
) -> None:
    now = datetime(2026, 7, 14, tzinfo=UTC)
    future_id, due_id = _seed_plan_rows(
        pool_db,
        [now + timedelta(seconds=5), now - timedelta(seconds=1)],
    )
    scheduler = ActivePlanScheduler(ready_capacity=1, scan_batch_size=1)
    db = pool_db()
    try:
        first = scheduler.refill(db, now=now)
        assert first.enqueued == 1
        assert scheduler.pop_ready() == due_id

        # The SQL scan cursor passed the lower future id when it selected the
        # higher due id. Even after the cutoff advances, finish this round first.
        completed = scheduler.refill(db, now=now + timedelta(seconds=10))
        assert completed.round_completed is True
        assert completed.enqueued == 0
        assert scheduler.pop_ready() is None

        next_round = scheduler.refill(db, now=now + timedelta(seconds=10))
        assert next_round.enqueued == 1
        assert scheduler.pop_ready() == future_id
    finally:
        db.close()


def test_active_plan_scheduler_defers_mid_round_registrations_to_next_round(pool_db) -> None:
    now = datetime.now(UTC)
    first_ids = _seed_plan_rows(
        pool_db,
        [now - timedelta(seconds=2), now - timedelta(seconds=1)],
    )
    scheduler = ActivePlanScheduler(ready_capacity=1, scan_batch_size=1)
    db = pool_db()
    try:
        first = scheduler.refill(db, now=now)
        assert first.enqueued == 1
        assert scheduler.pop_ready() == first_ids[0]

        added = CrawlPlan(
            route_script_id=2000,
            entrypoint="plans.py:mid_round",
            interval_seconds=60,
            status="active",
            next_run_at=now - timedelta(seconds=1),
        )
        db.add(added)
        db.flush()
        new_id = int(added.id)
        db.get(CrawlPlan, first_ids[0]).status = "done"

        second = scheduler.refill(db, now=now)
        assert second.enqueued == 1
        assert scheduler.pop_ready() == first_ids[1]
        db.get(CrawlPlan, first_ids[1]).status = "done"
        db.commit()

        # The newly appended id was above the round-tail snapshot, so the
        # scheduler first closes the old round and only sees it next round.
        completed = scheduler.refill(db, now=now)
        assert completed.round_completed is True
        assert scheduler.pop_ready() is None
        next_round = scheduler.refill(db, now=now)
        assert next_round.enqueued == 1
        assert scheduler.pop_ready() == new_id
    finally:
        db.close()


def test_active_plan_scheduler_parks_until_earliest_future_plan(pool_db) -> None:
    now = datetime.now(UTC)
    plan_ids = _seed_plan_rows(
        pool_db,
        [now + timedelta(seconds=30), now + timedelta(seconds=60)],
    )
    scheduler = ActivePlanScheduler(ready_capacity=2, scan_batch_size=1)
    db = pool_db()
    try:
        first = scheduler.refill(db, now=now)
        assert first.round_completed is True
        assert first.scanned == 0
        assert first.due_seen == 0
        assert first.next_run_at == now + timedelta(seconds=30)
        assert scheduler.parked is True
        assert scheduler.seconds_until_wakeup(now=now) == pytest.approx(30.0)

        parked = scheduler.refill(db, now=now + timedelta(seconds=1))
        assert parked.scanned == 0
        assert parked.ready_count == 0

        due = CrawlPlan(
            route_script_id=2000,
            entrypoint="plans.py:new_due",
            interval_seconds=60,
            status="active",
            next_run_at=now,
        )
        db.add(due)
        db.commit()
        due_id = int(due.id)

        refreshed = scheduler.refill(db, now=now + timedelta(seconds=1))
        assert refreshed.enqueued == 1
        assert scheduler.pop_ready() == due_id
        assert due_id > max(plan_ids)
    finally:
        db.close()


def test_active_plan_scheduler_does_not_rescan_ready_or_unavailable_due_ids(pool_db) -> None:
    now = datetime.now(UTC)
    plan_ids = _seed_plan_rows(pool_db, [now - timedelta(seconds=1), now + timedelta(hours=1)])
    due_id = plan_ids[0]
    scheduler = ActivePlanScheduler(ready_capacity=2, scan_batch_size=1)
    db = pool_db()
    try:
        first = scheduler.refill(db, now=now)
        assert first.enqueued == 1
        assert first.round_completed is True
        assert scheduler.parked is True

        # The due row is already in the ready queue.  A parked refresh should
        # consult the earliest eligible schedule, not reopen the ID round.
        ready_refresh = scheduler.refill(db, now=now)
        assert ready_refresh.scanned == 0
        assert ready_refresh.enqueued == 0

        assert scheduler.pop_ready() == due_id
        # Treat the popped row as in-flight.  The same unavailable set remains
        # parked without another O(N) scan.
        in_flight_refresh = scheduler.refill(db, now=now, exclude_ids={due_id})
        assert in_flight_refresh.scanned == 0
        assert in_flight_refresh.enqueued == 0

        # Once the worker becomes available again, strict ID rotation resumes
        # and the still-due row is eligible for a new round.
        resumed = scheduler.refill(db, now=now)
        assert resumed.enqueued == 1
        assert scheduler.pop_ready() == due_id
    finally:
        db.close()


def test_crawl_pool_does_not_refill_scheduler_while_plan_workers_are_busy(pool_db) -> None:
    from types import SimpleNamespace

    now = datetime.now(UTC) - timedelta(seconds=1)
    _seed_plan_rows(pool_db, [now])
    started = threading.Event()

    class CountingScheduler(ActivePlanScheduler):
        refill_calls = 0

        def refill(self, *args, **kwargs):
            self.refill_calls += 1
            return super().refill(*args, **kwargs)

    class SlowPlanRunner:
        @staticmethod
        def run_plan_id(db, plan_id, *, require_due=False):
            assert require_due is True
            started.set()
            time.sleep(0.05)
            return SimpleNamespace(status="completed")

    scheduler = CountingScheduler(ready_capacity=1, scan_batch_size=1)

    class Exec:
        @staticmethod
        def execute_url(db, *, url, url_id):  # pragma: no cover - sweep is empty
            raise AssertionError("no sweep items exist")

    pool = CrawlPool(
        FrontierRunner(script_execution=Exec(), flush_every=1000),
        workers=1,
        throttle=ApexThrottle(windows=()),
        session_factory=pool_db,
        idle_sleep_seconds=0.001,
        plan_runner=SlowPlanRunner(),
        plan_workers=1,
        plan_poll_seconds=0.0,
        plan_scheduler=scheduler,
    )

    pool.crawl(max_iterations=1)

    assert started.is_set()
    assert scheduler.refill_calls == 1


def test_crawl_pool_round_robin_prevents_continued_plan_starvation(pool_db) -> None:
    from types import SimpleNamespace

    now = datetime.now(UTC) - timedelta(seconds=1)
    plan_ids = _seed_plan_rows(pool_db, [now, now, now])
    order: list[int] = []
    runs: dict[int, int] = {}

    class RotatingPlanRunner:
        @staticmethod
        def run_plan_id(db, plan_id, *, require_due=False):
            assert require_due is True
            plan_id = int(plan_id)
            order.append(plan_id)
            runs[plan_id] = runs.get(plan_id, 0) + 1
            row = db.get(CrawlPlan, plan_id)
            if runs[plan_id] == 1:
                row.next_run_at = datetime.now(UTC)
                status = "continued"
            else:
                row.status = "done"
                status = "completed"
            db.commit()
            return SimpleNamespace(status=status)

    class Exec:
        @staticmethod
        def execute_url(db, *, url, url_id):  # pragma: no cover - sweep is empty
            raise AssertionError("no sweep items exist")

    pool = CrawlPool(
        FrontierRunner(script_execution=Exec(), flush_every=1000),
        workers=1,
        throttle=ApexThrottle(windows=()),
        session_factory=pool_db,
        idle_sleep_seconds=0.001,
        plan_runner=RotatingPlanRunner(),
        plan_workers=1,
        plan_poll_seconds=0.0,
        plan_ready_capacity=1,
        plan_scan_batch_size=1,
    )

    evidence = pool.crawl(max_iterations=6)

    assert evidence["stop_reason"] == "max_iterations"
    assert order == plan_ids + plan_ids
    assert evidence["plan_status_counts"] == {"completed": 3, "continued": 3}


def test_crawl_pool_waits_for_future_plan_then_dispatches_it(pool_db) -> None:
    from types import SimpleNamespace

    due_at = datetime.now(UTC) + timedelta(seconds=0.05)
    (plan_id,) = _seed_plan_rows(pool_db, [due_at])
    calls: list[int] = []

    class FuturePlanRunner:
        @staticmethod
        def run_plan_id(db, selected_plan_id, *, require_due=False):
            assert require_due is True
            calls.append(int(selected_plan_id))
            db.get(CrawlPlan, int(selected_plan_id)).status = "done"
            db.commit()
            return SimpleNamespace(status="completed")

    class Exec:
        @staticmethod
        def execute_url(db, *, url, url_id):  # pragma: no cover - sweep is empty
            raise AssertionError("no sweep items exist")

    pool = CrawlPool(
        FrontierRunner(script_execution=Exec(), flush_every=1000),
        workers=1,
        throttle=ApexThrottle(windows=()),
        session_factory=pool_db,
        idle_sleep_seconds=0.001,
        plan_runner=FuturePlanRunner(),
        plan_workers=1,
        plan_poll_seconds=1.0,
        plan_ready_capacity=1,
    )

    evidence = pool.crawl(max_iterations=1)

    assert calls == [plan_id]
    assert evidence["stop_reason"] == "max_iterations"
    assert evidence["plan_status_counts"] == {"completed": 1}


def test_plan_wakeup_preempts_a_later_all_denied_sweep_retry(pool_db, monkeypatch) -> None:
    """Passive parking must never hide an earlier active-plan alarm."""
    from collections import deque
    from types import SimpleNamespace

    (item,) = _seed(pool_db, apexes=1, per_apex=1)
    clock = {"now": 1000.0}
    sleeps: list[float] = []
    plan_calls: list[int] = []

    def monotonic() -> float:
        return clock["now"]

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr("webarchiver.application.crawl_pool.time.monotonic", monotonic)
    monkeypatch.setattr("webarchiver.application.crawl_pool.time.sleep", sleep)

    class AlarmScheduler:
        def __init__(self) -> None:
            self.ready = deque()
            self.parked = True
            self.parked_exclude_ids = frozenset()
            self.has_active_plans = True

        def pop_ready(self):
            return self.ready.popleft() if self.ready else None

        def seconds_until_wakeup(self):
            return max(0.0, 1002.0 - clock["now"])

        def refill(self, db, *, exclude_ids):
            if clock["now"] >= 1002.0 and not self.ready and 91 not in exclude_ids:
                self.ready.append(91)
                self.parked = False
            return SimpleNamespace()

        @staticmethod
        def status():
            return {"profile": "test-plan-scheduler"}

    class PlanRunner:
        @staticmethod
        def run_plan_id(db, plan_id, *, require_due=False):
            assert require_due is True
            plan_calls.append(int(plan_id))
            return SimpleNamespace(status="completed")

    class Exec:
        @staticmethod
        def execute_url(db, *, url, url_id):
            raise RateLimitDeferred(
                RateLimitDecision(
                    apex_id=item.apex_id,
                    allowed=False,
                    reserved=False,
                    retry_after_seconds=10.0,
                    cost=10,
                )
            )

    evidence = CrawlPool(
        FrontierRunner(
            script_execution=Exec(),
            flush_every=1000,
            min_round_interval_seconds=0.0,
        ),
        workers=1,
        throttle=ApexThrottle(windows=()),
        session_factory=pool_db,
        idle_sleep_seconds=5.0,
        plan_runner=PlanRunner(),
        plan_workers=1,
        plan_poll_seconds=20.0,
        plan_scheduler=AlarmScheduler(),
    ).crawl(max_iterations=2)

    assert sleeps[0] == pytest.approx(2.0)
    assert plan_calls == [91]
    assert evidence["plan_status_counts"] == {"completed": 1}


def test_plan_alarm_wakes_while_a_sweep_future_is_still_running(pool_db) -> None:
    """FIRST_COMPLETED waiting is also bounded by the next plan alarm."""
    from collections import deque
    from types import SimpleNamespace

    _seed(pool_db, apexes=1, per_apex=1)
    due_at = time.monotonic() + 0.05
    sweep_finished = threading.Event()
    plan_started = threading.Event()
    plan_started_before_sweep_finished: list[bool] = []

    class AlarmScheduler:
        def __init__(self) -> None:
            self.ready = deque()
            self.parked = True
            self.parked_exclude_ids = frozenset()
            self.has_active_plans = True

        def pop_ready(self):
            return self.ready.popleft() if self.ready else None

        def seconds_until_wakeup(self):
            return max(0.0, due_at - time.monotonic())

        def refill(self, db, *, exclude_ids):
            if time.monotonic() >= due_at and not self.ready and 92 not in exclude_ids:
                self.ready.append(92)
                self.parked = False
            return SimpleNamespace()

        @staticmethod
        def status():
            return {"profile": "test-plan-scheduler"}

    class PlanRunner:
        @staticmethod
        def run_plan_id(db, plan_id, *, require_due=False):
            assert require_due is True
            plan_started_before_sweep_finished.append(not sweep_finished.is_set())
            plan_started.set()
            return SimpleNamespace(status="completed")

    class Exec:
        @staticmethod
        def execute_url(db, *, url, url_id):
            time.sleep(0.2)
            sweep_finished.set()
            return _capture_result(db, url_id)

    evidence = CrawlPool(
        FrontierRunner(
            script_execution=Exec(),
            flush_every=1000,
            min_round_interval_seconds=0.0,
        ),
        workers=1,
        throttle=ApexThrottle(windows=()),
        session_factory=pool_db,
        idle_sleep_seconds=0.5,
        plan_runner=PlanRunner(),
        plan_workers=1,
        plan_poll_seconds=1.0,
        plan_scheduler=AlarmScheduler(),
    ).crawl(max_iterations=2)

    assert plan_started.is_set()
    assert sweep_finished.is_set()
    assert plan_started_before_sweep_finished == [True]
    assert evidence["plan_status_counts"] == {"completed": 1}


def test_empty_resident_pool_stops_only_via_shutdown_hook(pool_db) -> None:
    checks = {"count": 0}

    def stop_requested() -> bool:
        checks["count"] += 1
        return checks["count"] >= 3

    class Exec:
        @staticmethod
        def execute_url(db, *, url, url_id):  # pragma: no cover - frontier is empty
            raise AssertionError("empty frontier")

    evidence = CrawlPool(
        FrontierRunner(
            script_execution=Exec(),
            flush_every=1000,
            min_round_interval_seconds=60.0,
        ),
        workers=1,
        throttle=ApexThrottle(windows=()),
        session_factory=pool_db,
        idle_sleep_seconds=0.001,
    ).crawl(stop_requested=stop_requested)

    assert evidence["stop_reason"] == "stopped"
    assert evidence["iterations"] == 0
    assert checks["count"] == 3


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
        throttle=ApexThrottle(windows=()),
        session_factory=pool_db,
        idle_sleep_seconds=0.005,
    )

    evidence = pool.crawl(max_iterations=1)

    assert "plans_dispatched" not in evidence
    assert "plan_status_counts" not in evidence
