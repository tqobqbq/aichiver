"""Active crawl plans: registration, due-selection, slice budgets, settlement."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from webarchiver.application.crawl_plans import (
    PlanEntrypointError,
    PlanRunner,
    due_plans,
    parse_entrypoint,
    pause_plans,
    pause_undeclared_plans,
    register_plan,
)
from webarchiver.capture.budget import BudgetExhausted, charge_active_fetch, slice_budget
from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import CrawlerScript, CrawlPlan, GetUrl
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


def test_pause_plans_preserves_degraded_repair_signal(db) -> None:
    now = datetime(2026, 7, 14, tzinfo=UTC)
    register_plan(db, route_script_id=7, entrypoint="plans.py:full", now=now)
    degraded = register_plan(
        db, route_script_id=7, entrypoint="plans.py:incremental", interval_seconds=60, now=now
    )
    degraded.status = "degraded"
    done = register_plan(db, route_script_id=7, entrypoint="plans.py:sweep", now=now)
    done.status = "done"
    db.flush()

    assert pause_plans(db, route_script_id=7) == 1
    statuses = {p.entrypoint: p.status for p in db.query(CrawlPlan).all()}
    assert statuses == {
        "plans.py:full": "paused",
        "plans.py:incremental": "degraded",
        "plans.py:sweep": "done",
    }


def test_pause_undeclared_plans_reconciles_new_manifest(db) -> None:
    now = datetime(2026, 7, 14, tzinfo=UTC)
    keep = register_plan(db, route_script_id=7, entrypoint="plans.py:keep", now=now)
    removed = register_plan(db, route_script_id=7, entrypoint="plans.py:removed", now=now)
    removed_degraded = register_plan(
        db,
        route_script_id=7,
        entrypoint="plans.py:removed_degraded",
        interval_seconds=60,
        now=now,
    )
    removed_degraded.status = "degraded"
    db.flush()

    assert pause_undeclared_plans(
        db,
        route_script_id=7,
        declared_entrypoints={"plans.py:keep"},
    ) == 2
    assert keep.status == "active"
    assert removed.status == "paused"
    assert removed_degraded.status == "paused"


def test_due_plans_selects_only_due_active_rows_in_id_order(db) -> None:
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
    assert [p.id for p in due] == [late.id, early.id]
    assert [p.id for p in due_plans(db, now=now, limit=10, exclude_ids={late.id})] == [early.id]


def test_due_plans_scans_past_future_low_ids_before_applying_result_limit(db) -> None:
    now = datetime(2026, 7, 14, tzinfo=UTC)
    future = register_plan(
        db,
        route_script_id=1,
        entrypoint="plans.py:future",
        interval_seconds=3600,
        now=now,
        rng=_FixedRng(0.9),
    )
    due = register_plan(
        db,
        route_script_id=2,
        entrypoint="plans.py:due",
        now=now - timedelta(seconds=1),
    )

    assert future.id < due.id
    assert [row.id for row in due_plans(db, now=now, limit=1)] == [due.id]


def test_due_plans_binds_python_due_cutoff_in_sql(db) -> None:
    due_cutoff = datetime(2001, 2, 3, 4, 5, 6, tzinfo=UTC)
    due = register_plan(
        db,
        route_script_id=1,
        entrypoint="plans.py:due_cutoff",
        now=due_cutoff - timedelta(seconds=1),
    )
    db.flush()
    statements: list[tuple[str, object]] = []

    def capture_sql(_conn, _cursor, statement, parameters, _context, _executemany) -> None:
        statements.append((statement, parameters))

    bind = db.get_bind()
    event.listen(bind, "before_cursor_execute", capture_sql)
    try:
        selected = due_plans(db, now=due_cutoff, limit=1)
    finally:
        event.remove(bind, "before_cursor_execute", capture_sql)

    assert [row.id for row in selected] == [due.id]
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


# --- PlanRunner ------------------------------------------------------------------


def _plan_package(tmp_path: Path, db, body: str) -> tuple[int, Path]:
    package_dir = tmp_path / "site_packages" / "7"
    package_dir.mkdir(parents=True)
    plan_path = package_dir / "plans.py"
    plan_path.write_text(body, encoding="utf-8")
    script = CrawlerScript(
        script_path=str(plan_path),
        status=ScriptStatus.ACTIVE,
        is_active=True,
    )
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


def test_plan_runner_require_due_skips_a_rearmed_future_plan(tmp_path, db) -> None:
    _script_id, package_dir = _plan_package(
        tmp_path,
        db,
        "def full(ctx):\n"
        "    pass\n",
    )
    plan = register_plan(
        db,
        route_script_id=7,
        entrypoint="plans.py:full",
        now=datetime.now(UTC) - timedelta(seconds=1),
    )
    plan.next_run_at = datetime.now(UTC) + timedelta(hours=1)
    db.commit()

    runner = _runner(tmp_path, package_dir)
    outcome = runner.run_plan_id(db, plan.id, require_due=True)

    assert outcome.status == "cancelled"
    assert "no longer due" in (outcome.error or "")
    refreshed = db.get(CrawlPlan, plan.id)
    assert refreshed.status == "active"
    assert refreshed.last_run_at is None

    # Explicit plan-id execution is an operator action, not a scheduler poll;
    # it intentionally ignores next_run_at unless the caller opts into the
    # due requirement.
    manual = runner.run_plan_id(db, plan.id)
    assert manual.status == "completed"
    assert db.get(CrawlPlan, plan.id).status == "done"


def test_plan_runner_treats_publication_selection_timeout_as_cancellation(
    tmp_path,
    db,
    monkeypatch,
) -> None:
    from contextlib import contextmanager

    from webarchiver.application import plan_process

    _script_id, package_dir = _plan_package(
        tmp_path,
        db,
        "def full(ctx):\n    raise AssertionError('must not run')\n",
    )
    plan = register_plan(
        db,
        route_script_id=7,
        entrypoint="plans.py:full",
        interval_seconds=None,
        now=datetime.now(UTC),
    )
    db.commit()

    @contextmanager
    def blocked_selection(*_args, **_kwargs):
        raise plan_process.PackagePublicationTimeout("publication still active")
        yield  # pragma: no cover

    monkeypatch.setattr(plan_process, "package_route_read_guard", blocked_selection)

    outcome = _runner(tmp_path, package_dir).run_plan_id(db, plan.id)

    assert outcome.status == "cancelled"
    assert "publication still active" in (outcome.error or "")
    refreshed = db.get(CrawlPlan, plan.id)
    assert refreshed.status == "active"
    assert refreshed.consecutive_failures == 0
    assert refreshed.last_run_at is None


def test_plan_runner_discards_settlement_after_plan_is_paused(tmp_path, db) -> None:
    """A freeze/pause that wins before settlement must beat an old frame.

    The script frame has already run here, but the simulated governance update
    changes the row before PlanRunner's compare-and-swap.  The old one-shot
    frame must not turn the paused row into ``done``.
    """

    _script_id, package_dir = _plan_package(tmp_path, db, "def full(ctx):\n    pass\n")
    plan = register_plan(
        db,
        route_script_id=7,
        entrypoint="plans.py:full",
        now=datetime.now(UTC) - timedelta(seconds=1),
    )
    original_next_run_at = plan.next_run_at
    db.commit()

    class _PauseBeforeSettlementRunner(PlanRunner):
        def _settle(self, db, snapshot, *, continued, budget, commit=True):
            db.query(CrawlPlan).filter(CrawlPlan.id == snapshot.plan_id).update(
                {"status": "paused"}, synchronize_session=False
            )
            # A real package freeze commits from its own transaction.  Commit
            # here as well so the CAS sees a durable governance change rather
            # than rolling the simulated pause back with the old frame.
            db.commit()
            return super()._settle(
                db,
                snapshot,
                continued=continued,
                budget=budget,
                commit=commit,
            )

    base = _runner(tmp_path, package_dir)
    runner = _PauseBeforeSettlementRunner(
        settings_provider=base._settings,
        load_script_module_fn=base._load_script_module,
        package_dir_for=base._package_dir_for,
        script_root_provider=base._script_root,
        rng=base._rng,
    )

    outcome = runner.run_plan_id(db, plan.id)

    assert outcome.status == "cancelled"
    assert "changed" in (outcome.error or "")
    refreshed = db.get(CrawlPlan, plan.id)
    assert refreshed.status == "paused"
    assert refreshed.next_run_at.replace(tzinfo=None) == original_next_run_at.replace(tzinfo=None)
    assert refreshed.last_run_at is None


def test_plan_runner_discards_failure_after_plan_is_paused(tmp_path, db) -> None:
    _script_id, package_dir = _plan_package(
        tmp_path,
        db,
        "def incremental(ctx):\n    raise RuntimeError('old package failed')\n",
    )
    plan = register_plan(
        db,
        route_script_id=7,
        entrypoint="plans.py:incremental",
        interval_seconds=60,
        now=datetime.now(UTC) - timedelta(hours=1),
        rng=_FixedRng(0.0),
    )
    db.commit()

    class _PauseBeforeFailureSettlementRunner(PlanRunner):
        def _settle_failure(self, db, snapshot, exc, settings, *, budget=None):
            db.query(CrawlPlan).filter(CrawlPlan.id == snapshot.plan_id).update(
                {"status": "paused"}, synchronize_session=False
            )
            db.commit()
            return super()._settle_failure(
                db,
                snapshot,
                exc,
                settings,
                budget=budget,
            )

    base = _runner(tmp_path, package_dir)
    runner = _PauseBeforeFailureSettlementRunner(
        settings_provider=base._settings,
        load_script_module_fn=base._load_script_module,
        package_dir_for=base._package_dir_for,
        script_root_provider=base._script_root,
        rng=base._rng,
    )

    outcome = runner.run_plan_id(db, plan.id)

    assert outcome.status == "cancelled"
    refreshed = db.get(CrawlPlan, plan.id)
    assert refreshed.status == "paused"
    assert refreshed.consecutive_failures == 0
    assert refreshed.last_error is None


def test_plan_runner_rejects_async_entrypoint(tmp_path, db) -> None:
    _script_id, package_dir = _plan_package(
        tmp_path,
        db,
        "async def full(ctx):\n    return None\n",
    )
    plan = register_plan(
        db,
        route_script_id=7,
        entrypoint="plans.py:full",
        now=datetime.now(UTC) - timedelta(seconds=1),
    )
    db.commit()

    outcome = _runner(tmp_path, package_dir).run_plan_id(db, plan.id)

    assert outcome.status == "failed"
    assert "synchronous" in (outcome.error or "")


def test_plan_runner_rolls_back_interrupted_authored_entrypoint(tmp_path, db) -> None:
    _script_id, package_dir = _plan_package(
        tmp_path,
        db,
        "from sqlalchemy import text\n"
        "def full(ctx):\n"
        "    ctx.db.execute(text(\"UPDATE crawl_plans SET status = 'paused'\"))\n"
        "    raise KeyboardInterrupt('plan interrupted')\n",
    )
    plan = register_plan(
        db,
        route_script_id=7,
        entrypoint="plans.py:full",
        now=datetime.now(UTC) - timedelta(seconds=1),
    )
    db.commit()

    with pytest.raises(KeyboardInterrupt, match="plan interrupted"):
        _runner(tmp_path, package_dir).run_plan_id(db, plan.id)

    assert db.in_transaction() is False
    db.expire_all()
    assert db.get(CrawlPlan, plan.id).status == "active"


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


def test_budget_continuation_preserves_failure_streak_and_fetch_count(tmp_path, db) -> None:
    _script_id, package_dir = _plan_package(
        tmp_path,
        db,
        "from webarchiver.capture.budget import charge_active_fetch\n"
        "def incremental(ctx):\n"
        "    for _ in range(10):\n"
        "        charge_active_fetch()\n",
    )
    plan = register_plan(
        db,
        route_script_id=7,
        entrypoint="plans.py:incremental",
        interval_seconds=86400,
        now=datetime.now(UTC) - timedelta(days=2),
        rng=_FixedRng(0.0),
    )
    plan.consecutive_failures = 2
    plan.last_error = "previous failure"
    db.commit()

    outcome = _runner(tmp_path, package_dir, plan_max_fetches=3).run_plan_id(db, plan.id)

    assert outcome.status == "continued"
    assert outcome.fetches == 3
    refreshed = db.get(CrawlPlan, plan.id)
    assert refreshed.consecutive_failures == 2
    assert refreshed.last_error == "previous failure"


def test_plan_runner_rate_limit_defers_without_counting_a_failure(tmp_path, db) -> None:
    _script_id, package_dir = _plan_package(
        tmp_path,
        db,
        "from webarchiver.capture.politeness import RateLimitDeferred\n"
        "from webarchiver.script_runtime.contracts import RateLimitDecision\n"
        "def incremental(ctx):\n"
        "    raise RateLimitDeferred(RateLimitDecision(7, False, False, 4.5), 1)\n",
    )
    plan = register_plan(
        db,
        route_script_id=7,
        entrypoint="plans.py:incremental",
        interval_seconds=86400,
        now=datetime.now(UTC) - timedelta(days=2),
        rng=_FixedRng(0.0),
    )
    plan.consecutive_failures = 2
    plan.last_error = "previous failure"
    db.commit()

    outcome = _runner(tmp_path, package_dir).run_plan_id(db, plan.id)

    assert outcome.status == "rate_limited"
    assert "1 started transport attempt" in (outcome.error or "")
    refreshed = db.get(CrawlPlan, plan.id)
    assert refreshed.status == "active"
    assert refreshed.consecutive_failures == 2
    assert refreshed.last_error == "previous failure"
    assert (refreshed.next_run_at - refreshed.last_run_at).total_seconds() == pytest.approx(4.5)
    assert due_plans(db, limit=1) == []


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


def test_plan_runner_rejects_paused_plan_without_force(tmp_path, db) -> None:
    _script_id, package_dir = _plan_package(tmp_path, db, "def incremental(ctx):\n    pass\n")
    plan = register_plan(
        db,
        route_script_id=7,
        entrypoint="plans.py:incremental",
        interval_seconds=60,
        now=datetime.now(UTC),
    )
    plan.status = "paused"
    db.commit()

    runner = _runner(tmp_path, package_dir)
    with pytest.raises(ValueError, match="force=True"):
        runner.run_plan_id(db, plan.id)

    original_next_run_at = plan.next_run_at
    outcome = runner.run_plan_id(db, plan.id, force=True)
    assert outcome.status == "diagnostic_succeeded"
    refreshed = db.get(CrawlPlan, plan.id)
    assert refreshed.status == "paused"
    assert refreshed.next_run_at.replace(tzinfo=None) == original_next_run_at.replace(tzinfo=None)


def test_plan_runner_force_failure_preserves_degraded_plan_state(tmp_path, db) -> None:
    _script_id, package_dir = _plan_package(
        tmp_path,
        db,
        "def incremental(ctx):\n    raise RuntimeError('diagnostic failure')\n",
    )
    plan = register_plan(
        db,
        route_script_id=7,
        entrypoint="plans.py:incremental",
        interval_seconds=60,
        now=datetime.now(UTC),
        rng=_FixedRng(0.0),
    )
    plan.status = "degraded"
    plan.consecutive_failures = 7
    plan.last_error = "production failure evidence"
    original_next_run_at = plan.next_run_at
    db.commit()

    outcome = _runner(tmp_path, package_dir).run_plan_id(db, plan.id, force=True)

    assert outcome.status == "diagnostic_failed"
    assert "diagnostic failure" in (outcome.error or "")
    refreshed = db.get(CrawlPlan, plan.id)
    assert refreshed.status == "degraded"
    assert refreshed.consecutive_failures == 7
    assert refreshed.last_error == "production failure evidence"
    assert refreshed.next_run_at.replace(tzinfo=None) == original_next_run_at.replace(tzinfo=None)


def test_plan_runner_force_budget_exhaustion_preserves_paused_schedule(tmp_path, db) -> None:
    _script_id, package_dir = _plan_package(
        tmp_path,
        db,
        "from webarchiver.capture.budget import charge_active_fetch\n"
        "def incremental(ctx):\n"
        "    charge_active_fetch()\n"
        "    charge_active_fetch()\n",
    )
    plan = register_plan(
        db,
        route_script_id=7,
        entrypoint="plans.py:incremental",
        interval_seconds=60,
        now=datetime.now(UTC),
        rng=_FixedRng(0.0),
    )
    plan.status = "paused"
    original_next_run_at = plan.next_run_at
    db.commit()

    outcome = _runner(tmp_path, package_dir, plan_max_fetches=1).run_plan_id(
        db,
        plan.id,
        force=True,
    )

    assert outcome.status == "diagnostic_budget_exhausted"
    assert outcome.fetches == 1
    refreshed = db.get(CrawlPlan, plan.id)
    assert refreshed.status == "paused"
    assert refreshed.next_run_at.replace(tzinfo=None) == original_next_run_at.replace(tzinfo=None)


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


def test_plan_runner_gateway_fetch_does_not_enter_url_frontier(tmp_path, db, monkeypatch) -> None:
    from ipaddress import ip_address

    from webarchiver.capture.base import CaptureResult
    from webarchiver.script_runtime import gateway as gateway_module

    monkeypatch.setattr(
        "webarchiver.capture.network_policy._resolve_host_addresses",
        lambda _host, _port: (ip_address("93.184.216.34"),),
    )
    monkeypatch.setattr(
        gateway_module,
        "request_url",
        lambda url, **kwargs: CaptureResult(
            request_url=url,
            final_url=url,
            status_code=200,
            content_type="text/plain; charset=utf-8",
            raw_bytes=b"active payload",
        ),
    )
    _script_id, package_dir = _plan_package(
        tmp_path,
        db,
        "from webarchiver.script_api import fetch_http\n"
        "SEEN = []\n"
        "def full(ctx):\n"
        "    SEEN.append(fetch_http('https://example.com/active').body)\n",
    )
    plan = register_plan(
        db,
        route_script_id=7,
        entrypoint="plans.py:full",
        now=datetime.now(UTC) - timedelta(seconds=1),
    )
    db.commit()

    outcome = _runner(tmp_path, package_dir).run_next_due(db)

    assert outcome is not None and outcome.status == "completed"
    assert db.get(CrawlPlan, plan.id).status == "done"
    assert db.query(GetUrl).count() == 0
    from webarchiver.script_runtime.loader import load_script_module

    module = load_script_module(str(package_dir / "plans.py"))
    assert module.SEEN == [b"active payload"]
