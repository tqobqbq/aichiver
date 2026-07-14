"""Active crawl plans: registration, due-selection, slice budgets, settlement."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.application.crawl_plans import (
    PlanEntrypointError,
    PlanRunner,
    due_plans,
    parse_entrypoint,
    pause_plans,
    register_plan,
)
from webarchiver.capture.budget import BudgetExhausted, charge_active_fetch, slice_budget
from webarchiver.db.models import CrawlerScript, CrawlPlan
from webarchiver.db.session import Base


@pytest.fixture()
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, future=True, expire_on_commit=False)
    session = factory()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


class _FixedRng:
    def __init__(self, value: float = 0.5) -> None:
        self.value = value

    def random(self) -> float:
        return self.value


# --- slice budget --------------------------------------------------------------


def test_slice_budget_charges_fetches_then_raises() -> None:
    with slice_budget(max_fetches=2):
        charge_active_fetch()
        charge_active_fetch()
        with pytest.raises(BudgetExhausted):
            charge_active_fetch()


def test_slice_budget_time_limit_uses_injected_clock() -> None:
    clock = SimpleNamespace(now=100.0)
    with slice_budget(max_seconds=10.0, clock=lambda: clock.now):
        charge_active_fetch()
        clock.now += 11.0
        with pytest.raises(BudgetExhausted):
            charge_active_fetch()


def test_charge_active_fetch_is_noop_without_budget() -> None:
    charge_active_fetch()  # sweep workers / passive dispatch: nothing to charge


def test_slice_budget_resets_on_exit() -> None:
    with slice_budget(max_fetches=1):
        charge_active_fetch()
    charge_active_fetch()  # outside: unmetered again


# --- entrypoint parsing ----------------------------------------------------------


def test_parse_entrypoint_accepts_module_and_function() -> None:
    assert parse_entrypoint("plans.py:incremental") == ("plans.py", "incremental")


@pytest.mark.parametrize(
    "bad",
    ["", "plans.py", "incremental", "../evil.py:run", "plans.py:", "a/b.py:run", "plans.py:1st"],
)
def test_parse_entrypoint_rejects_malformed(bad: str) -> None:
    with pytest.raises(PlanEntrypointError):
        parse_entrypoint(bad)


# --- registration ----------------------------------------------------------------


def test_register_plan_periodic_gets_jittered_start(db) -> None:
    now = datetime(2026, 7, 14, tzinfo=UTC)
    plan = register_plan(
        db,
        route_script_id=7,
        entrypoint="plans.py:incremental",
        interval_seconds=86400,
        now=now,
        rng=_FixedRng(0.5),
    )
    assert plan.status == "active"
    assert plan.next_run_at == now + timedelta(seconds=43200)


def test_register_plan_one_shot_is_due_immediately(db) -> None:
    now = datetime(2026, 7, 14, tzinfo=UTC)
    plan = register_plan(db, route_script_id=7, entrypoint="plans.py:full", now=now)
    assert plan.interval_seconds is None
    assert plan.next_run_at == now


def test_register_plan_is_idempotent_for_unchanged_active_plan(db) -> None:
    now = datetime(2026, 7, 14, tzinfo=UTC)
    first = register_plan(
        db, route_script_id=7, entrypoint="plans.py:incremental", interval_seconds=3600, now=now
    )
    scheduled = first.next_run_at
    again = register_plan(
        db,
        route_script_id=7,
        entrypoint="plans.py:incremental",
        interval_seconds=3600,
        now=now + timedelta(hours=5),
    )
    assert again.id == first.id
    assert again.next_run_at == scheduled  # schedule untouched


def test_register_plan_rearms_paused_or_changed_plan(db) -> None:
    now = datetime(2026, 7, 14, tzinfo=UTC)
    plan = register_plan(
        db, route_script_id=7, entrypoint="plans.py:incremental", interval_seconds=3600, now=now
    )
    plan.status = "degraded"
    plan.consecutive_failures = 9
    plan.last_error = "boom"
    db.flush()
    rearmed = register_plan(
        db,
        route_script_id=7,
        entrypoint="plans.py:incremental",
        interval_seconds=7200,
        now=now,
        rng=_FixedRng(0.0),
    )
    assert rearmed.id == plan.id
    assert rearmed.status == "active"
    assert rearmed.interval_seconds == 7200
    assert rearmed.consecutive_failures == 0
    assert rearmed.last_error is None


def test_pause_plans_pauses_active_and_degraded(db) -> None:
    now = datetime(2026, 7, 14, tzinfo=UTC)
    register_plan(db, route_script_id=7, entrypoint="plans.py:full", now=now)
    degraded = register_plan(
        db, route_script_id=7, entrypoint="plans.py:incremental", interval_seconds=60, now=now
    )
    degraded.status = "degraded"
    done = register_plan(db, route_script_id=7, entrypoint="plans.py:sweep", now=now)
    done.status = "done"
    db.flush()

    assert pause_plans(db, route_script_id=7) == 2
    statuses = {p.entrypoint: p.status for p in db.query(CrawlPlan).all()}
    assert statuses == {
        "plans.py:full": "paused",
        "plans.py:incremental": "paused",
        "plans.py:sweep": "done",
    }


def test_due_plans_selects_only_due_active_rows_in_order(db) -> None:
    now = datetime(2026, 7, 14, tzinfo=UTC)
    late = register_plan(db, route_script_id=1, entrypoint="plans.py:a", now=now - timedelta(hours=1))
    early = register_plan(db, route_script_id=2, entrypoint="plans.py:a", now=now - timedelta(hours=2))
    register_plan(
        db, route_script_id=3, entrypoint="plans.py:a", interval_seconds=3600, now=now, rng=_FixedRng(0.9)
    )  # future
    paused = register_plan(db, route_script_id=4, entrypoint="plans.py:a", now=now - timedelta(hours=3))
    paused.status = "paused"
    db.flush()

    due = due_plans(db, now=now, limit=10)
    assert [p.id for p in due] == [early.id, late.id]
    assert [p.id for p in due_plans(db, now=now, limit=10, exclude_ids={early.id})] == [late.id]


# --- PlanRunner ------------------------------------------------------------------


def _plan_package(tmp_path: Path, db, body: str) -> tuple[int, Path]:
    package_dir = tmp_path / "site_packages" / "7"
    package_dir.mkdir(parents=True)
    plan_path = package_dir / "plans.py"
    plan_path.write_text(body, encoding="utf-8")
    script = CrawlerScript(script_path=str(plan_path))
    db.add(script)
    db.flush()
    return int(script.id), package_dir


def _runner(tmp_path: Path, package_dir: Path, **settings_overrides) -> PlanRunner:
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
        package_dir_for=lambda script_id: package_dir,
        script_root_provider=lambda: tmp_path,
        rng=_FixedRng(0.0),
    )


def test_plan_runner_completes_one_shot_plan(tmp_path, db) -> None:
    _script_id, package_dir = _plan_package(
        tmp_path,
        db,
        "RAN = []\n\ndef full(ctx):\n    RAN.append(ctx.script_id)\n",
    )
    now = datetime.now(UTC) - timedelta(seconds=1)
    plan = register_plan(db, route_script_id=7, entrypoint="plans.py:full", now=now)
    db.commit()

    outcome = _runner(tmp_path, package_dir).run_next_due(db)

    assert outcome is not None and outcome.status == "completed"
    refreshed = db.get(CrawlPlan, plan.id)
    assert refreshed.status == "done"
    assert refreshed.last_run_at is not None
    assert refreshed.consecutive_failures == 0


def test_plan_runner_reschedules_periodic_plan(tmp_path, db) -> None:
    _script_id, package_dir = _plan_package(tmp_path, db, "def incremental(ctx):\n    pass\n")
    now = datetime.now(UTC) - timedelta(seconds=1)
    plan = register_plan(
        db, route_script_id=7, entrypoint="plans.py:incremental", interval_seconds=3600,
        now=now - timedelta(hours=2), rng=_FixedRng(0.0),
    )
    db.commit()

    outcome = _runner(tmp_path, package_dir).run_next_due(db)

    assert outcome.status == "rescheduled"
    refreshed = db.get(CrawlPlan, plan.id)
    assert refreshed.status == "active"
    # ~1h ahead of the run stamp (interval + up to 10% jitter; rng fixed at 0).
    assert refreshed.next_run_at - refreshed.last_run_at == timedelta(seconds=3600)


def test_plan_runner_budget_exhausted_continues_next_tick(tmp_path, db) -> None:
    _script_id, package_dir = _plan_package(
        tmp_path,
        db,
        "from webarchiver.capture.budget import charge_active_fetch\n"
        "def incremental(ctx):\n"
        "    for _ in range(50):\n"
        "        charge_active_fetch()\n",
    )
    now = datetime.now(UTC) - timedelta(seconds=1)
    plan = register_plan(
        db, route_script_id=7, entrypoint="plans.py:incremental", interval_seconds=86400,
        now=now - timedelta(days=2), rng=_FixedRng(0.0),
    )
    db.commit()

    outcome = _runner(tmp_path, package_dir, plan_max_fetches=5).run_next_due(db)

    assert outcome.status == "continued"
    assert outcome.fetches == 5
    refreshed = db.get(CrawlPlan, plan.id)
    assert refreshed.status == "active"
    assert refreshed.consecutive_failures == 0
    # Due again immediately: the next tick picks the continuation up.
    assert due_plans(db, limit=1)[0].id == plan.id


def test_plan_runner_failure_counts_toward_degraded(tmp_path, db) -> None:
    _script_id, package_dir = _plan_package(
        tmp_path,
        db,
        "def incremental(ctx):\n    raise RuntimeError('page order violated')\n",
    )
    start = datetime.now(UTC) - timedelta(days=30)
    plan = register_plan(
        db, route_script_id=7, entrypoint="plans.py:incremental", interval_seconds=1,
        now=start, rng=_FixedRng(0.0),
    )
    db.commit()
    runner = _runner(tmp_path, package_dir)

    for expected_failures in (1, 2):
        outcome = runner.run_plan_id(db, plan.id)
        assert outcome.status == "failed"
        refreshed = db.get(CrawlPlan, plan.id)
        assert refreshed.consecutive_failures == expected_failures
        assert "page order violated" in refreshed.last_error
        assert refreshed.status == "active"

    outcome = runner.run_plan_id(db, plan.id)
    assert outcome.status == "degraded"
    refreshed = db.get(CrawlPlan, plan.id)
    assert refreshed.status == "degraded"
    assert refreshed.consecutive_failures == 3


def test_plan_runner_success_resets_failure_streak(tmp_path, db) -> None:
    _script_id, package_dir = _plan_package(tmp_path, db, "def incremental(ctx):\n    pass\n")
    plan = register_plan(
        db, route_script_id=7, entrypoint="plans.py:incremental", interval_seconds=60,
        now=datetime.now(UTC) - timedelta(hours=1), rng=_FixedRng(0.0),
    )
    plan.consecutive_failures = 2
    plan.last_error = "old"
    db.commit()

    outcome = _runner(tmp_path, package_dir).run_plan_id(db, plan.id)

    assert outcome.status == "rescheduled"
    refreshed = db.get(CrawlPlan, plan.id)
    assert refreshed.consecutive_failures == 0
    assert refreshed.last_error is None


def test_plan_runner_unregistered_script_fails_closed(tmp_path, db) -> None:
    package_dir = tmp_path / "site_packages" / "7"
    package_dir.mkdir(parents=True)
    (package_dir / "plans.py").write_text("def full(ctx):\n    pass\n", encoding="utf-8")
    plan = register_plan(
        db, route_script_id=7, entrypoint="plans.py:full",
        now=datetime.now(UTC) - timedelta(seconds=1),
    )
    db.commit()

    outcome = _runner(tmp_path, package_dir).run_plan_id(db, plan.id)

    assert outcome.status == "failed"
    assert "not registered" in outcome.error


def test_plan_runner_missing_function_fails_closed(tmp_path, db) -> None:
    _script_id, package_dir = _plan_package(tmp_path, db, "def other(ctx):\n    pass\n")
    plan = register_plan(
        db, route_script_id=7, entrypoint="plans.py:full",
        now=datetime.now(UTC) - timedelta(seconds=1),
    )
    db.commit()

    outcome = _runner(tmp_path, package_dir).run_plan_id(db, plan.id)

    assert outcome.status == "failed"
    assert "entrypoint function not found" in outcome.error


def test_plan_runner_binds_runtime_for_script_api(tmp_path, db) -> None:
    """Plan functions reach the platform through the same bound runtime as N.py."""
    _script_id, package_dir = _plan_package(
        tmp_path,
        db,
        "from webarchiver.script_runtime.binding import current_runtime\n"
        "SEEN = {}\n"
        "def full(ctx):\n"
        "    SEEN['script_id'] = current_runtime().script_id\n"
        "    SEEN['ctx_script_id'] = ctx.script_id\n",
    )
    plan = register_plan(
        db, route_script_id=7, entrypoint="plans.py:full",
        now=datetime.now(UTC) - timedelta(seconds=1),
    )
    db.commit()

    outcome = _runner(tmp_path, package_dir).run_plan_id(db, plan.id)

    assert outcome.status == "completed"
    from webarchiver.script_runtime.loader import load_script_module

    module = load_script_module(str(package_dir / "plans.py"))
    assert module.SEEN["script_id"] == _script_id
    assert module.SEEN["ctx_script_id"] == _script_id
