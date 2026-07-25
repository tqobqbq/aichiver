from __future__ import annotations

import contextlib
from datetime import UTC, datetime, timedelta
import json
import multiprocessing
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.application.plan_process import (
    PlanProcessExecutor,
    begin_package_publication,
    bind_plan_progress,
    finish_package_publication,
    limits_from_settings,
    package_publication_state,
    release_package_publication_after_transaction,
    report_plan_progress,
    terminate_process_group,
)
from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import CrawlerScript, CrawlPlan
from webarchiver.db.session import Base
from webarchiver.application.crawl_plans import PlanRunner, pause_plans_with_publication_barrier
from webarchiver.site_ai.agent_lease import FinishArtifacts
from webarchiver.site_ai.contracts import PlanRegistration


def _factory(tmp_path):
    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'plans.sqlite'}",
        future=True,
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine, future=True, expire_on_commit=False)


def _seed_plan(factory, scripts_root, body: str, *, watchdog: dict[str, float] | None = None) -> int:
    package = scripts_root / "site_packages" / "7"
    package.mkdir(parents=True)
    path = package / "plans.py"
    path.write_text(body, encoding="utf-8")
    if watchdog:
        (package / "manifest.json").write_text(
            json.dumps(
                {
                    "plans": [
                        {
                            "entry": "plans.py:full",
                            "interval_seconds": 60,
                            **watchdog,
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
    db = factory()
    try:
        db.add(CrawlerScript(script_path=str(path), status=ScriptStatus.ACTIVE, is_active=True))
        db.flush()
        plan = CrawlPlan(
            route_script_id=7,
            entrypoint="plans.py:full",
            interval_seconds=60,
            status="active",
            next_run_at=datetime.now(UTC) - timedelta(seconds=1),
        )
        db.add(plan)
        db.commit()
        return int(plan.id)
    finally:
        db.close()


def _settings(db_url: str, scripts_root, *, no_progress: float = 2.0):
    return SimpleNamespace(
        database_url=db_url,
        scripts_root=str(scripts_root),
        plan_process_timeout_seconds=5.0,
        plan_process_timeout_min_seconds=0.01,
        plan_process_timeout_max_seconds=30.0,
        plan_process_no_progress_timeout_seconds=no_progress,
        plan_process_no_progress_min_seconds=0.01,
        plan_process_no_progress_max_seconds=30.0,
        plan_process_terminate_grace_seconds=0.1,
        plan_failure_retry_seconds=60.0,
        plan_degraded_after=2,
    )


def _run_with_term_ignoring_descendant(pid_path: str) -> None:
    """Own a process group whose leader exits on TERM but child does not."""

    os.setsid()
    code = (
        "import os, signal, sys, time\n"
        "from pathlib import Path\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "Path(sys.argv[1]).write_text(str(os.getpid()), encoding='utf-8')\n"
        "time.sleep(30)\n"
    )
    subprocess.Popen([sys.executable, "-c", code, pid_path])
    time.sleep(30)


def _pid_is_live(pid: int) -> bool:
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    proc_stat = Path(f"/proc/{int(pid)}/stat")
    try:
        # A killed grandchild can briefly remain as a zombie under container
        # PID 1. It is no longer executable and should count as terminated.
        state = proc_stat.read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0]
    except (FileNotFoundError, IndexError, OSError):
        return True
    return state != "Z"


def test_progress_report_is_noop_without_sink() -> None:
    report_plan_progress("outside-plan")
    seen: list[str] = []
    with bind_plan_progress(seen.append):
        report_plan_progress("cursor")
    assert seen == ["cursor"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX process-group regression")
def test_terminate_process_group_kills_descendant_after_leader_exits(tmp_path) -> None:
    pid_path = tmp_path / "term-ignoring-descendant.pid"
    process = multiprocessing.get_context("spawn").Process(
        target=_run_with_term_ignoring_descendant,
        args=(str(pid_path),),
    )
    descendant_pid: int | None = None
    process.start()
    try:
        deadline = time.monotonic() + 5.0
        while not pid_path.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert pid_path.exists(), "descendant did not start"
        descendant_pid = int(pid_path.read_text(encoding="utf-8"))

        assert terminate_process_group(process, grace_seconds=0.1) is True
        deadline = time.monotonic() + 2.0
        while _pid_is_live(descendant_pid) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not _pid_is_live(descendant_pid)
    finally:
        if descendant_pid is not None and _pid_is_live(descendant_pid):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(descendant_pid, signal.SIGKILL)
        if process.is_alive():
            process.kill()
        process.join(timeout=1.0)


def test_limits_reject_values_outside_platform_bounds() -> None:
    settings = _settings("sqlite://", "/tmp/scripts")
    limits = limits_from_settings(settings)
    assert limits.timeout_seconds == 5.0
    assert limits.startup_timeout_seconds == 30.0
    try:
        limits_from_settings(settings, timeout_seconds=31)
    except ValueError as exc:
        assert "timeout_seconds" in str(exc)
    else:  # pragma: no cover - assertion clarity
        raise AssertionError("out-of-range timeout was accepted")

    settings.plan_process_startup_timeout_seconds = 301.0
    with pytest.raises(ValueError, match="startup_timeout_seconds"):
        limits_from_settings(settings)


def test_manifest_contract_accepts_legacy_and_watchdog_plan_declarations() -> None:
    artifacts = FinishArtifacts(
        scripts=["1.py"],
        codecs=["1.codec.html"],
        router="router.py",
        plans={
            "plans.py:full": None,
            "plans.py:incremental": {
                "interval_seconds": 3600,
                "max_run_seconds": 90,
                "no_progress_seconds": 15,
            },
        },
        live_checks=[{"url": "https://example.test/", "page_type": "page", "crawler": "1.py", "source_capture_ids": [1], "record_types": ["page"], "required_fields": ["source_url", "title"], "min_records": 1}],
        knowledge={"no_candidate_reason": "test fixture produced no reusable cross-site lesson"},
    )
    assert artifacts.plans["plans.py:full"] is None
    assert artifacts.plans["plans.py:incremental"] == {
        "interval_seconds": 3600,
        "max_run_seconds": 90.0,
        "no_progress_seconds": 15.0,
    }
    registration = PlanRegistration(
        entry="plans.py:incremental",
        interval_seconds=3600,
        max_run_seconds=90,
        no_progress_seconds=15,
    )
    assert registration.model_dump(exclude_none=True)["max_run_seconds"] == 90.0


def test_plan_process_timeout_kills_stuck_child_and_marks_failure(tmp_path) -> None:
    engine, factory = _factory(tmp_path)
    try:
        plan_id = _seed_plan(
            factory,
            tmp_path / "scripts",
            "import time\n"
            "def full(ctx):\n"
            "    time.sleep(30)\n",
            watchdog={"max_run_seconds": 5.0, "no_progress_seconds": 0.2},
        )
        db_url = f"sqlite+pysqlite:///{tmp_path / 'plans.sqlite'}"
        settings = _settings(db_url, tmp_path / "scripts", no_progress=2.0)
        executor = PlanProcessExecutor(session_factory=factory, settings_provider=lambda: settings)
        report = executor.execute(plan_id)
        assert report.timed_out is True
        assert report.timeout_kind == "no_progress_timeout"
        db = factory()
        try:
            row = db.get(CrawlPlan, plan_id)
            assert row is not None
            assert row.consecutive_failures == 1
            assert row.status == "active"
            assert "no_progress_timeout" in (row.last_error or "")
        finally:
            db.close()
    finally:
        engine.dispose()


def test_plan_process_success_returns_normal_plan_outcome(tmp_path) -> None:
    engine, factory = _factory(tmp_path)
    try:
        plan_id = _seed_plan(
            factory,
            tmp_path / "scripts",
            "def full(ctx):\n"
            "    ctx.plan_progress('cursor')\n",
        )
        db_url = f"sqlite+pysqlite:///{tmp_path / 'plans.sqlite'}"
        settings = _settings(db_url, tmp_path / "scripts")
        report = PlanProcessExecutor(session_factory=factory, settings_provider=lambda: settings).execute(plan_id)
        assert report.timed_out is False
        assert report.status == "rescheduled"
        assert report.progress_events >= 1
    finally:
        engine.dispose()


def test_plan_child_starts_with_empty_process_local_rate_limit_state(tmp_path) -> None:
    from webarchiver.capture.politeness import configure_apex_throttle

    engine, factory = _factory(tmp_path)
    evidence_path = tmp_path / "child-throttle.json"
    try:
        plan_id = _seed_plan(
            factory,
            tmp_path / "scripts",
            "import json\n"
            "from pathlib import Path\n"
            "from webarchiver.capture.politeness import apex_throttle\n"
            "def full(ctx):\n"
            f"    Path({str(evidence_path)!r}).write_text("
            "json.dumps(apex_throttle().status()), encoding='utf-8')\n",
        )
        configure_apex_throttle(
            windows=((60.0, 1),),
        )
        from webarchiver.capture.politeness import apex_throttle

        apex_throttle().reserve(99)
        settings = _settings(
            f"sqlite+pysqlite:///{tmp_path / 'plans.sqlite'}",
            tmp_path / "scripts",
        )

        report = PlanProcessExecutor(
            session_factory=factory,
            settings_provider=lambda: settings,
        ).execute(plan_id)

        assert report.status == "rescheduled"
        evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
        assert evidence["source"] == "process_local_memory"
        assert evidence["coordination_scope"] == "current_process"
        assert evidence["tracked_apex_count"] == 0
    finally:
        engine.dispose()


def test_forced_paused_plan_timeout_does_not_mutate_lifecycle_state(tmp_path) -> None:
    engine, factory = _factory(tmp_path)
    try:
        plan_id = _seed_plan(
            factory,
            tmp_path / "scripts",
            "import time\n"
            "def full(ctx):\n"
            "    time.sleep(30)\n",
            watchdog={"max_run_seconds": 5.0, "no_progress_seconds": 0.2},
        )
        db = factory()
        try:
            row = db.get(CrawlPlan, plan_id)
            row.status = "paused"
            original_next_run_at = row.next_run_at
            db.commit()
        finally:
            db.close()
        db_url = f"sqlite+pysqlite:///{tmp_path / 'plans.sqlite'}"
        settings = _settings(db_url, tmp_path / "scripts")
        report = PlanProcessExecutor(session_factory=factory, settings_provider=lambda: settings).execute(
            plan_id,
            force=True,
        )
        assert report.timed_out is True
        assert report.status == "diagnostic_failed"
        db = factory()
        try:
            row = db.get(CrawlPlan, plan_id)
            assert row.status == "paused"
            assert row.consecutive_failures == 0
            assert row.last_error is None
            assert row.next_run_at == original_next_run_at
        finally:
            db.close()
    finally:
        engine.dispose()


def test_non_forced_paused_plan_is_cancelled_before_process_start(tmp_path) -> None:
    engine, factory = _factory(tmp_path)
    try:
        plan_id = _seed_plan(
            factory,
            tmp_path / "scripts",
            "def full(ctx):\n"
            "    raise AssertionError('must not execute')\n",
        )
        db = factory()
        try:
            row = db.get(CrawlPlan, plan_id)
            row.status = "paused"
            db.commit()
        finally:
            db.close()
        settings = _settings(
            f"sqlite+pysqlite:///{tmp_path / 'plans.sqlite'}",
            tmp_path / "scripts",
        )
        report = PlanProcessExecutor(
            session_factory=factory,
            settings_provider=lambda: settings,
        ).execute(plan_id)
        assert report.status == "cancelled"
        assert report.child_pid is None
    finally:
        engine.dispose()


def test_scheduler_due_process_refuses_plan_rearmed_into_the_future(tmp_path) -> None:
    engine, factory = _factory(tmp_path)
    try:
        plan_id = _seed_plan(
            factory,
            tmp_path / "scripts",
            "def full(ctx):\n"
            "    raise AssertionError('rearmed plan must not execute')\n",
        )
        db = factory()
        try:
            row = db.get(CrawlPlan, plan_id)
            row.next_run_at = datetime.now(UTC) + timedelta(hours=1)
            db.commit()
        finally:
            db.close()

        settings = _settings(
            f"sqlite+pysqlite:///{tmp_path / 'plans.sqlite'}",
            tmp_path / "scripts",
        )
        report = PlanProcessExecutor(
            session_factory=factory,
            settings_provider=lambda: settings,
        ).execute(plan_id, require_due=True)

        assert report.cancelled is True
        assert report.cancel_kind == "not_due"
        assert report.status == "cancelled"
        assert report.child_pid is None
    finally:
        engine.dispose()


def test_child_rechecks_due_after_parent_snapshot_race(tmp_path, monkeypatch) -> None:
    from webarchiver.application import plan_process as plan_process_module

    engine, factory = _factory(tmp_path)
    try:
        plan_id = _seed_plan(
            factory,
            tmp_path / "scripts",
            "def full(ctx):\n"
            "    raise AssertionError('child due check must stop this')\n",
        )
        stale_due_snapshot = plan_process_module._snapshot_plan(factory, plan_id)
        assert stale_due_snapshot is not None
        db = factory()
        try:
            db.get(CrawlPlan, plan_id).next_run_at = datetime.now(UTC) + timedelta(hours=1)
            db.commit()
        finally:
            db.close()

        # Simulate the parent having selected/snapshotted the row just before
        # package governance re-armed it.  Spawned child imports a clean module
        # and therefore observes the real future schedule.
        monkeypatch.setattr(
            plan_process_module,
            "_snapshot_plan",
            lambda _factory, _plan_id: stale_due_snapshot,
        )
        settings = _settings(
            f"sqlite+pysqlite:///{tmp_path / 'plans.sqlite'}",
            tmp_path / "scripts",
        )
        report = PlanProcessExecutor(
            session_factory=factory,
            settings_provider=lambda: settings,
        ).execute(plan_id, require_due=True)

        assert report.status == "cancelled"
        assert report.cancelled is True
        assert report.cancel_kind == "not_due"
        assert report.child_pid is not None
    finally:
        engine.dispose()


def test_publication_gate_blocks_new_plan_process_before_start(tmp_path) -> None:
    engine, factory = _factory(tmp_path)
    scripts_root = tmp_path / "scripts"
    package_dir = scripts_root / "site_packages" / "7"
    try:
        plan_id = _seed_plan(
            factory,
            scripts_root,
            "def full(ctx):\n"
            "    raise AssertionError('publication gate must stop this')\n",
        )
        token = begin_package_publication(package_dir, 7)
        try:
            settings = _settings(
                f"sqlite+pysqlite:///{tmp_path / 'plans.sqlite'}",
                scripts_root,
            )
            report = PlanProcessExecutor(
                session_factory=factory,
                settings_provider=lambda: settings,
            ).execute(plan_id)
            assert report.cancelled is True
            assert report.cancel_kind == "package_publication"
            assert report.status == "cancelled"
            assert report.child_pid is None
        finally:
            finish_package_publication(package_dir, 7, token)
    finally:
        engine.dispose()


def test_running_plan_keeps_old_frame_and_commits_after_publication(tmp_path) -> None:
    engine, factory = _factory(tmp_path)
    scripts_root = tmp_path / "scripts"
    package_dir = scripts_root / "site_packages" / "7"
    started = tmp_path / "plan-started"
    release = tmp_path / "plan-release"
    observed = tmp_path / "plan-observed"
    try:
        plan_id = _seed_plan(
            factory,
            scripts_root,
            "from pathlib import Path\n"
            "import time\n"
            "def full(ctx):\n"
            f"    Path({str(started)!r}).write_text('started', encoding='utf-8')\n"
            f"    while not Path({str(release)!r}).exists():\n"
            "        time.sleep(0.01)\n"
            f"    Path({str(observed)!r}).write_text('old', encoding='utf-8')\n",
        )
        settings = _settings(
            f"sqlite+pysqlite:///{tmp_path / 'plans.sqlite'}",
            scripts_root,
            no_progress=20.0,
        )
        executor = PlanProcessExecutor(session_factory=factory, settings_provider=lambda: settings)
        reports = []
        thread = threading.Thread(target=lambda: reports.append(executor.execute(plan_id)))
        thread.start()
        deadline = time.monotonic() + 5.0
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert started.exists(), "plan child did not start"

        token = begin_package_publication(package_dir, 7)
        try:
            assert thread.is_alive()
            (package_dir / "plans.py").write_text(
                "from pathlib import Path\n"
                "def full(ctx):\n"
                f"    Path({str(observed)!r}).write_text('new', encoding='utf-8')\n",
                encoding="utf-8",
            )
        finally:
            finish_package_publication(package_dir, 7, token)
        release.write_text("go", encoding="utf-8")

        thread.join(timeout=5.0)
        assert not thread.is_alive()
        assert len(reports) == 1
        assert reports[0].status == "rescheduled"
        assert reports[0].cancelled is False
        assert observed.read_text(encoding="utf-8") == "old"

        second = executor.execute(plan_id)
        assert second.status == "rescheduled"
        assert observed.read_text(encoding="utf-8") == "new"
    finally:
        engine.dispose()


def test_pause_barrier_gates_selection_until_commit(tmp_path) -> None:
    engine, factory = _factory(tmp_path)
    scripts_root = tmp_path / "scripts"
    package_dir = scripts_root / "site_packages" / "7"
    try:
        plan_id = _seed_plan(
            factory,
            scripts_root,
            "def full(ctx):\n"
            "    return None\n",
        )
        db = factory()
        try:
            assert pause_plans_with_publication_barrier(
                db,
                route_script_id=7,
                package_dir=package_dir,
            ) == 1
            assert package_publication_state(package_dir, 7).publishing is True
            db.commit()
            assert package_publication_state(package_dir, 7).publishing is False
        finally:
            db.close()
        verify = factory()
        try:
            assert verify.get(CrawlPlan, plan_id).status == "paused"
        finally:
            verify.close()
    finally:
        engine.dispose()


def test_publication_gate_stays_closed_until_root_transaction_ends(tmp_path) -> None:
    engine, factory = _factory(tmp_path)
    package_dir = tmp_path / "scripts" / "site_packages" / "7"
    package_dir.mkdir(parents=True)
    try:
        db = factory()
        try:
            with db.begin():
                token = begin_package_publication(package_dir, 7)
                release_package_publication_after_transaction(db, package_dir, 7, token)
                assert package_publication_state(package_dir, 7).publishing is True
            assert package_publication_state(package_dir, 7).publishing is False
        finally:
            db.close()
    finally:
        engine.dispose()


def test_legacy_execution_lease_does_not_block_publication(tmp_path) -> None:
    package_dir = tmp_path / "scripts" / "site_packages" / "7"
    lease_dir = package_dir.parent / ".runtime" / "plan-execution" / "leases" / "7"
    lease_dir.mkdir(parents=True)
    (lease_dir / "stale.json").write_text("{}", encoding="utf-8")

    token = begin_package_publication(package_dir, 7)
    try:
        assert package_publication_state(package_dir, 7).publishing is True
    finally:
        finish_package_publication(package_dir, 7, token)


def test_concurrent_publisher_fails_without_replacing_owner_token(tmp_path) -> None:
    package_dir = tmp_path / "scripts" / "site_packages" / "7"
    token = begin_package_publication(package_dir, 7)
    try:
        with pytest.raises(RuntimeError, match="already in progress"):
            begin_package_publication(package_dir, 7)
        state = package_publication_state(package_dir, 7)
        assert state.publishing is True
        assert state.token == token
    finally:
        finish_package_publication(package_dir, 7, token)


def test_plan_entrypoint_selection_waits_for_publication(tmp_path) -> None:
    engine, factory = _factory(tmp_path)
    scripts_root = tmp_path / "scripts"
    package_dir = scripts_root / "site_packages" / "7"
    observed = tmp_path / "selected-plan"
    token = None
    try:
        plan_id = _seed_plan(
            factory,
            scripts_root,
            "def full(ctx):\n"
            "    raise AssertionError('old entrypoint must not be selected')\n",
        )
        token = begin_package_publication(package_dir, 7)
        outcomes = []
        errors = []

        def run_plan() -> None:
            db = factory()
            try:
                runner = PlanRunner(
                    package_dir_for=lambda _script_id: package_dir,
                    script_root_provider=lambda: scripts_root,
                )
                outcomes.append(runner.run_plan_id(db, plan_id))
            except BaseException as exc:  # evidence is asserted in the parent thread
                errors.append(exc)
            finally:
                db.close()

        thread = threading.Thread(target=run_plan)
        thread.start()
        time.sleep(0.1)
        assert thread.is_alive()
        assert not observed.exists()
        (package_dir / "plans.py").write_text(
            "from pathlib import Path\n"
            "def full(ctx):\n"
            f"    Path({str(observed)!r}).write_text('new', encoding='utf-8')\n",
            encoding="utf-8",
        )
        finish_package_publication(package_dir, 7, token)

        thread.join(timeout=5.0)
        assert not thread.is_alive()
        assert errors == []
        assert len(outcomes) == 1
        assert outcomes[0].status == "rescheduled"
        assert observed.read_text(encoding="utf-8") == "new"
    finally:
        if token is not None and package_publication_state(package_dir, 7).publishing:
            finish_package_publication(package_dir, 7, token)
        engine.dispose()
