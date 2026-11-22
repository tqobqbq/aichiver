from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
import time

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select, text, update

from aichiver.crawl.periodic.runner import PeriodicTaskRunner
from aichiver.capture.politeness.postgres import PostgresApexThrottle
from aichiver.db.models import ApexRateLimitWindow, CrawlPlan, GetCapture, SiteAiPackage
from aichiver.infra.http import DirectHttpClient
from aichiver.packages.factory import build_host_resources, production_environment_factory
from aichiver.packages.layout import PackageLayout
from aichiver.packages.runtime import PackageRuntime
from aichiver.packages.source.contracts import RuntimeSnapshot
from aichiver.packages.contracts import PackageCallTimedOut
from tests.helpers.crawl import HeldLeadership

_DUE = datetime(2026, 9, 1, tzinfo=UTC)


def _seed(session_factory):
    with session_factory.begin() as db:
        db.add(SiteAiPackage(id=7, current_commit_oid="a" * 40))
        db.flush()
        db.add(CrawlPlan(id=1, site_ai_package_id=7, task_name="refresh", interval_seconds=60, next_run_at=_DUE))
        db.execute(text("CREATE TABLE periodic_test_effects (value integer NOT NULL)"))
        db.execute(text("INSERT INTO periodic_test_effects VALUES (0)"))


def _effects(session_factory) -> int:
    with session_factory() as db:
        return db.scalar(text("SELECT value FROM periodic_test_effects"))


class _Runtime:
    def __init__(self, session_factory, *, reschedule=False):
        self.session_factory = session_factory
        self.reschedule = reschedule
        self.calls = 0

    def call(self, package_id, entry, function_name, kwargs, *, timeout=None, deadline_monotonic=None, observations=None):
        assert (package_id, entry, function_name, kwargs) == (7, "periodic", "refresh", {})
        if deadline_monotonic is not None and deadline_monotonic <= time.monotonic():
            raise PackageCallTimedOut("package call deadline expired")
        self.calls += 1
        with self.session_factory.begin() as db:
            db.execute(text("UPDATE periodic_test_effects SET value = value + 1"))
            if self.reschedule:
                db.execute(update(CrawlPlan).where(CrawlPlan.id == 1).values(
                    schedule_version=1, interval_seconds=120, next_run_at=_DUE + timedelta(days=365),
                ))
        return None


@pytest.fixture
def real_periodic_runtime(postgres_session_factory, postgres_database_engine, tmp_path: Path):
    _seed(postgres_session_factory)
    source = tmp_path / "source"
    source.mkdir()
    (source / "router.py").write_text("def select(url, function_name, kwargs): return True\n")
    layout = PackageLayout(tmp_path / "state", source)
    layout.ensure_directories()
    resources = build_host_resources(
        session_factory=postgres_session_factory, layout=layout,
        settings=SimpleNamespace(
            local_artifact_root=tmp_path / "artifacts", local_artifact_packfile_max_bytes=4096,
            default_request_timeout_seconds=5.0, site_ai_authoring_proxy_pool_json=SecretStr('{"routes":[]}'),
        ),
    )
    throttle = PostgresApexThrottle(engine=postgres_database_engine, windows=((3600, 10),))
    reports = []
    runtime = PackageRuntime(
        lambda package: RuntimeSnapshot(package, source, "periodic-postgres"),
        environment_factory=production_environment_factory(resources, throttle=throttle),
        pycache=tmp_path / "pycache", default_timeout=5,
        failure_handler=lambda *args: reports.append(args),
    )
    try:
        yield SimpleNamespace(source=source, runtime=runtime, resources=resources, throttle=throttle, reports=reports)
    finally:
        runtime.close()
        resources.close()


def test_real_periodic_deferral_commits_progress_and_uses_its_retry_delay(
    real_periodic_runtime, postgres_session_factory,
):
    source, runtime = real_periodic_runtime.source, real_periodic_runtime.runtime
    (source / "periodic.py").write_text(
        "from site_package_sdk import PeriodicResult, db\n"
        "def refresh():\n"
        "    db.execute('UPDATE periodic_test_effects SET value=value+1')\n"
        "    return PeriodicResult.deferred('rate_limited', retry_after_seconds=17)\n"
    )
    with postgres_session_factory.begin() as db:
        db.execute(update(CrawlPlan).values(consecutive_failures=2, last_error="old failure"))

    with postgres_session_factory() as db:
        outcome = PeriodicTaskRunner(leadership=HeldLeadership(), package_runtime=runtime).run_next_due(db)

    assert (outcome.status, outcome.reason_code, outcome.retry_after_seconds) == ("deferred", "rate_limited", 17)
    assert _effects(postgres_session_factory) == 1
    with postgres_session_factory() as db:
        plan = db.get(CrawlPlan, 1)
        assert plan.interval_seconds == 60
        assert plan.next_run_at == plan.last_run_at + timedelta(seconds=18)
        assert (plan.consecutive_failures, plan.last_error, plan.schedule_version) == (0, None, 1)


@pytest.mark.parametrize("ending", ["raise RuntimeError('failed work')", "return {'status':'deferred'}"])
def test_real_periodic_exception_or_invalid_result_preserves_completed_stage(
    real_periodic_runtime, postgres_session_factory, ending,
):
    source, runtime = real_periodic_runtime.source, real_periodic_runtime.runtime
    (source / "periodic.py").write_text(
        "from site_package_sdk import db\n"
        "def refresh():\n"
        "    db.execute('UPDATE periodic_test_effects SET value=value+1')\n"
        f"    {ending}\n"
    )
    with postgres_session_factory() as db:
        outcome = PeriodicTaskRunner(leadership=HeldLeadership(), package_runtime=runtime).run_next_due(db)

    assert outcome.status == "failed"
    assert _effects(postgres_session_factory) == 1
    with postgres_session_factory() as db:
        plan = db.get(CrawlPlan, 1)
        assert plan.consecutive_failures == 1
        assert plan.next_run_at == plan.last_run_at + timedelta(seconds=60)


def test_uncaught_http_quota_defers_periodic_and_frees_worker_for_other_package(
    real_periodic_runtime, postgres_session_factory,
):
    flow = real_periodic_runtime
    (flow.source / "periodic.py").write_text('''
from site_package_sdk import RateLimitDeferred, db, http
def refresh():
    db.execute('UPDATE periodic_test_effects SET value=value+1')
    quota = None
    try:
        http.get('https://blocked.example/page')
    except RateLimitDeferred as failure:
        quota = failure
    with db.transaction():
        db.execute('UPDATE periodic_test_effects SET value=value+1000')
        if quota is not None:
            raise quota
def other():
    db.execute('UPDATE periodic_test_effects SET value=value+10')
''')
    assert flow.throttle.reserve("blocked.example", cost=10) is None
    with postgres_session_factory.begin() as db:
        db.add(SiteAiPackage(id=8, current_commit_oid="b" * 40))
        db.flush()
        db.add(CrawlPlan(id=2, site_ai_package_id=8, task_name="other", interval_seconds=60, next_run_at=_DUE))
        db.execute(update(CrawlPlan).where(CrawlPlan.id == 1).values(consecutive_failures=2, last_error="old"))
    sends = []

    def respond(request):
        sends.append(str(request.url))
        return httpx.Response(200, stream=httpx.ByteStream(b"actual transport reached"))

    flow.resources.http.close()
    with httpx.Client(transport=httpx.MockTransport(respond)) as raw, DirectHttpClient(raw) as direct:
        flow.resources.http = direct
        runner = PeriodicTaskRunner(leadership=HeldLeadership(), package_runtime=flow.runtime)
        started = time.monotonic()
        with postgres_session_factory() as db:
            outcome = runner.run_next_due(db)
            assert (outcome.status, outcome.reason_code) == ("deferred", "rate_limited")
            assert 3590 <= outcome.retry_after_seconds <= 3601
            assert _effects(postgres_session_factory) == 1  # +1000 stage rolled back.
            other = runner.run_next_due(db)
            assert (other.site_ai_package_id, other.status) == (8, "committed")
            assert runner.run_next_due(db) is None
            plan = db.get(CrawlPlan, 1)
            assert plan.next_run_at == plan.last_run_at + timedelta(seconds=outcome.retry_after_seconds + 1)
            assert (plan.interval_seconds, plan.consecutive_failures, plan.last_error) == (60, 0, None)
            assert db.scalar(select(GetCapture).limit(1)) is None
        assert time.monotonic() - started < 5
        assert _effects(postgres_session_factory) == 11
        assert sends == [] and flow.reports == []
        assert flow.runtime.status_snapshot()["active_count"] == 0

        # Restore quota only in this disposable test DB and retry the same scheduled entry.
        with postgres_session_factory.begin() as db:
            db.execute(update(ApexRateLimitWindow).values(window_ends_at=_DUE))
            db.execute(update(CrawlPlan).where(CrawlPlan.id == 1).values(next_run_at=_DUE))
        with postgres_session_factory() as db:
            assert runner.run_next_due(db).status == "committed"
        assert _effects(postgres_session_factory) == 1012
        assert sends == ["https://blocked.example/page"] and flow.reports == []


def test_periodic_effects_precede_the_independent_schedule_commit(postgres_session_factory):
    _seed(postgres_session_factory)
    runner = PeriodicTaskRunner(leadership=HeldLeadership(), package_runtime=_Runtime(postgres_session_factory))

    with postgres_session_factory() as db:
        assert runner.run_next_due(db).status == "committed"
        assert runner.run_next_due(db) is None

    assert _effects(postgres_session_factory) == 1
    with postgres_session_factory() as db:
        plan = db.get(CrawlPlan, 1)
        assert (plan.schedule_version, plan.consecutive_failures) == (1, 0)
        assert plan.next_run_at == plan.last_run_at + timedelta(seconds=60)


@pytest.mark.parametrize("landed", [False, True])
def test_failed_schedule_write_only_releases_the_plan(postgres_session_factory, monkeypatch, landed):
    _seed(postgres_session_factory)
    runtime = _Runtime(postgres_session_factory)
    runner = PeriodicTaskRunner(leadership=HeldLeadership(), package_runtime=runtime)

    with postgres_session_factory() as db:
        commit = db.commit

        def lose_once():
            monkeypatch.setattr(db, "commit", commit)
            if landed:
                commit()
            raise ConnectionError("schedule COMMIT outcome unknown")

        monkeypatch.setattr(db, "commit", lose_once)
        assert runner.run_next_due(db).status == "settlement_failed"
        again = runner.run_next_due(db)

    # An unwritten schedule leaves the plan due, so the task runs at least once more.
    assert (again is None) == landed
    assert runtime.calls == (1 if landed else 2)
    with postgres_session_factory() as db:
        assert db.scalar(select(CrawlPlan.schedule_version)) == 1


def test_package_schedule_mutation_survives_the_runner_cas(postgres_session_factory):
    _seed(postgres_session_factory)
    runner = PeriodicTaskRunner(leadership=HeldLeadership(), package_runtime=_Runtime(postgres_session_factory, reschedule=True))

    with postgres_session_factory() as db:
        assert runner.run_next_due(db).status == "stale"

    assert _effects(postgres_session_factory) == 1
    with postgres_session_factory() as db:
        plan = db.get(CrawlPlan, 1)
        assert plan.interval_seconds == 120
        assert plan.next_run_at == _DUE + timedelta(days=365)


def test_excluded_and_expired_plans_do_not_run(postgres_session_factory):
    _seed(postgres_session_factory)
    runtime = _Runtime(postgres_session_factory)
    runner = PeriodicTaskRunner(leadership=HeldLeadership(), package_runtime=runtime)

    with postgres_session_factory() as db:
        assert runner.run_next_due(db, exclude_ids={1}) is None
        assert runner.run_next_due(db, deadline_monotonic=0.0).status == "stale"

    assert runtime.calls == 0


def test_cancelled_call_releases_the_plan_without_a_failure(postgres_session_factory):
    from aichiver.packages.contracts import PackageCallCancelled

    _seed(postgres_session_factory)
    runtime = _Runtime(postgres_session_factory)
    runtime.call = lambda *args, **kwargs: (_ for _ in ()).throw(PackageCallCancelled("operator stop"))
    runner = PeriodicTaskRunner(leadership=HeldLeadership(), package_runtime=runtime)

    with postgres_session_factory() as db:
        assert runner.run_next_due(db).status == "stale"
        plan = db.get(CrawlPlan, 1)
        assert (plan.schedule_version, plan.consecutive_failures) == (0, 0)


def test_lost_leadership_stops_before_the_package_runs(postgres_session_factory):
    from aichiver.infra.postgres_locks import CoordinatorLeadershipUnavailable

    class _Lost:
        def assert_held(self):
            raise CoordinatorLeadershipUnavailable("coordinator leadership was lost")

    _seed(postgres_session_factory)
    runtime = _Runtime(postgres_session_factory)
    runner = PeriodicTaskRunner(package_runtime=runtime, leadership=_Lost())

    with postgres_session_factory() as db, pytest.raises(CoordinatorLeadershipUnavailable):
        runner.run_next_due(db)
    assert runtime.calls == 0
