from __future__ import annotations

from types import SimpleNamespace

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import os
import sqlite3
from pathlib import Path
from threading import Event
import time

import httpx
import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker

from site_package_sdk import FetchedResponse, ProcessUrlRequest, ProcessUrlResult

from aichiver.capture.politeness.contracts import RateLimitDeferred
from aichiver.db.enums import GetUrlErrorKind
from aichiver.db.models import GetUrlState
from aichiver.packages.layout import PackageLayout
from aichiver.infra.browser import DirectBrowserClient
from aichiver.infra.http import DirectHttpClient
from aichiver.packages.cell import RunCancellation
from aichiver.packages.contracts import (
    CallObservations,
    Invocation,
    PackageCallFailed,
    PackageCallCancelled,
    PackageCallTimedOut,
    PackageContractError,
)
from aichiver.packages.environment import ProductionRunEnvironment
from aichiver.packages.rpc import register
from aichiver.packages.runtime import PackageRuntime
from aichiver.packages.source.contracts import RuntimeSnapshot

_HOST: dict[str, object] = {}


class _CancellableSqliteConnection(sqlite3.Connection):
    """Give this test driver the production psycopg cancellation interface."""

    def cancel(self):
        self.interrupt()


@register("tests.production_host")
def _production_host(context, name, *args):
    return _HOST[name](*args)


def build_test_environment(snapshot, runtime, config, *, learning=None):
    resources = config["resources"]
    environment = ProductionRunEnvironment(
        snapshot,
        runtime=runtime,
        session_factory=resources.session_factory,
        layout=PackageLayout(Path(config["state_root"]), snapshot.source),
        http=resources.http,
        browser=resources.browser,
        storage=resources.storage,
        learning=learning,
        reserve_http=resources.reserve_http,
    )
    resources.environments.append(environment)
    return environment


def _runtime(snapshot, config, **options) -> PackageRuntime:
    return PackageRuntime(
        lambda _package_id: snapshot,
        environment_factory=lambda source, runtime: build_test_environment(source, runtime, config),
        startup_timeout=10,
        **options,
    )


def _admit_all(urls):
    return [True] * len(urls)


def _no_network(_request):
    raise AssertionError("test must not fetch")


def _no_storage(*_args, **_kwargs):
    raise AssertionError("test must not store artifact bytes")


class _Learning:
    """A learning owner recording post-commit frontier decisions."""

    def __init__(self, engine, *, fail: bool = False) -> None:
        self.engine = engine
        self.fail = fail
        self.calls = []

    def record_frontier_decisions(self, entry):
        with self.engine.connect() as connection:
            visible = connection.scalar(text("SELECT COUNT(*) FROM effects"))
        self.calls.append((visible, entry))
        if self.fail:
            raise RuntimeError("temporary learning ingress failure")


@pytest.fixture
def production_cell(tmp_path, monkeypatch):
    # These SQLite tests exercise the call/rollback boundary; PostgreSQL receipt
    # durability is covered by integration/packages/test_failure_receipts.py.
    failure_receipts = []
    monkeypatch.setattr("aichiver.packages.environment.persist_failure_receipts",
                        lambda *args, receipts, **kwargs: failure_receipts.extend(receipts))
    source = tmp_path / "package"
    source.mkdir()
    (source / "router.py").write_text(
        "def select(url, function_name, kwargs):\n    return True\n"
    )
    (source / "frontend.py").write_text("""
from site_package_sdk import ProcessUrlResult, current, db, expose
import os
import time
host = expose('tests.production_host')
count = 0
def write(*, outcome='completed'):
    global count
    count += 1
    with db.transaction():
        db.execute('INSERT INTO effects VALUES (:value)', {'value': outcome})
        if outcome == 'raise':
            raise RuntimeError('package failure')
        if outcome == 'invalid':
            return object()
        if outcome == 'cancel':
            time.sleep(10)
            return None
        if outcome == 'deferred':
            return ProcessUrlResult.deferred('retry', retry_after_seconds=1)
        if outcome == 'skipped':
            return ProcessUrlResult.skipped('skip')
        return {'pid': os.getpid(), 'scratch': str(current.scratch()), 'count': count,
                'visible': db.scalar('SELECT COUNT(*) FROM effects')}

def hang():
    with db.transaction():
        db.execute("INSERT INTO effects VALUES ('uncommitted')")
        (current.resources() / 'running').write_text(str(current.scratch()))
        while True:
            pass

def pause():
    db.execute("INSERT INTO effects VALUES ('completed stage')")
    host('pause')
    db.execute("INSERT INTO effects VALUES ('too late')")
""")
    (source / "lifecycle.py").write_text("""
from site_package_sdk import current, db
def prepare():
    db.execute("INSERT INTO effects VALUES ('prepare')")
    (current.resources() / 'prepared').write_text('ready')
def trial():
    assert db.scalar('SELECT COUNT(*) FROM effects') >= 1
    db.execute("INSERT INTO effects VALUES ('trial')")
""")
    database_url = f"sqlite:///{tmp_path / 'cell.sqlite'}"
    engine = create_engine(database_url, connect_args={"factory": _CancellableSqliteConnection})
    from aichiver.db.models import ApexDomain
    ApexDomain.__table__.create(engine)
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE effects (value TEXT NOT NULL)"))
        connection.execute(ApexDomain.__table__.insert().values(id=3, apex_hostname="example.org"))
    http_client = httpx.Client(transport=httpx.MockTransport(_no_network))
    resources = SimpleNamespace(
        failure_receipts=failure_receipts,
        engine=engine,
        session_factory=sessionmaker(engine, expire_on_commit=False),
        http=DirectHttpClient(http_client),
        browser=DirectBrowserClient(),
        storage=SimpleNamespace(put_bytes=_no_storage, get_bytes=_no_storage),
        environments=[],
        reserve_http=None,
    )
    snapshot = RuntimeSnapshot(7, source, "test-commit")
    config = {"resources": resources, "state_root": str(tmp_path / "state")}
    _HOST.clear()
    try:
        yield snapshot, config, engine
    finally:
        _HOST.clear()
        resources.browser.close()
        resources.http.close()
        http_client.close()
        engine.dispose()


def test_host_resources_are_shared_and_each_call_has_its_own_state(production_cell):
    snapshot, config, engine = production_cell
    with closing(_runtime(snapshot, config)) as runtime:
        first = runtime.call(7, "frontend", "write", {})
        second = runtime.call(7, "frontend", "write", {})
        assert first["pid"] == second["pid"] != os.getpid()
        assert (first["count"], second["count"]) == (1, 2)
        assert (first["visible"], second["visible"]) == (1, 2)
        assert first["scratch"] != second["scratch"]
        assert not Path(first["scratch"]).exists()
        assert not Path(second["scratch"]).exists()
        assert (
            runtime.call(7, "frontend", "write", {"outcome": "skipped"}).outcome
            == "skipped"
        )
        assert (
            runtime.call(7, "frontend", "write", {"outcome": "deferred"}).outcome
            == "deferred"
        )
        with pytest.raises(PackageCallFailed, match="package failure"):
            runtime.call(7, "frontend", "write", {"outcome": "raise"})
        # Any picklable value crosses the Pipe; each host consumer checks its own types.
        assert type(runtime.call(7, "frontend", "write", {"outcome": "invalid"})) is object
        # Package failures keep the resident Cell and its module state.
        third = runtime.call(7, "frontend", "write", {})
        assert (third["count"], third["pid"]) == (7, first["pid"])
        assert not runtime.runs
    resources = config["resources"]
    assert len(resources.environments) == 7
    for environment in resources.environments:
        assert environment.session_factory is resources.session_factory
        assert environment.http is resources.http
        assert environment.browser is resources.browser
        assert environment.storage is resources.storage
    with engine.connect() as connection:
        assert connection.execute(
            text("SELECT value FROM effects")
        ).scalars().all() == [
            "completed",
            "completed",
            "skipped",
            "deferred",
            "invalid",
            "completed",
        ]


def test_same_package_calls_share_one_cell_one_at_a_time(production_cell):
    snapshot, config, engine = production_cell
    with closing(_runtime(snapshot, config)) as runtime, ThreadPoolExecutor(max_workers=2) as workers:
        futures = [workers.submit(runtime.call, 7, "frontend", "write", {}) for _ in range(2)]
        results = [future.result(timeout=15) for future in futures]
    assert len({result["pid"] for result in results}) == 1
    assert sorted(result["count"] for result in results) == [1, 2]
    assert all(not Path(result["scratch"]).exists() for result in results)
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT COUNT(*) FROM effects")) == 2


def test_hard_cancel_rolls_back_and_removes_host_owned_scratch(production_cell):
    snapshot, config, engine = production_cell
    running = Path(config["state_root"]) / "resources" / "7" / "running"
    with closing(_runtime(snapshot, config)) as runtime, ThreadPoolExecutor(max_workers=1) as worker:
        future = worker.submit(runtime.call, 7, "frontend", "hang", {})
        deadline = time.monotonic() + 10
        while not running.exists() and time.monotonic() < deadline:
            if future.done():
                future.result()
            time.sleep(0.01)
        assert running.exists(), "script never entered its uncancellable loop"
        scratch = Path(running.read_text())
        assert scratch.exists()
        with engine.connect() as connection:
            assert connection.scalar(text("SELECT COUNT(*) FROM effects")) == 0
        run_id = next(iter(runtime.runs))
        assert runtime.cancel(run_id)
        with pytest.raises(PackageCallCancelled):
            future.result(timeout=5)
        assert not scratch.exists()
        assert not runtime.runs
        # The shared resources remain usable after the call's Cell is killed.
        assert runtime.call(7, "frontend", "write", {})["visible"] == 1
    with engine.connect() as connection:
        assert connection.execute(text("SELECT value FROM effects")).scalars().all() == ["completed"]


def test_stop_waits_for_host_operation_before_releasing_transaction(production_cell):
    snapshot, config, engine = production_cell
    entered, release = Event(), Event()
    commits = []

    @event.listens_for(config["resources"].session_factory, "before_commit")
    def observe_commit(_session):
        commits.append(True)

    def pause():
        entered.set()
        assert release.wait(10)

    _HOST["pause"] = pause
    with closing(_runtime(snapshot, config)) as runtime, ThreadPoolExecutor(max_workers=2) as workers:
        call = workers.submit(runtime.call, 7, "frontend", "pause", {})
        try:
            assert entered.wait(10)
            run = next(iter(runtime.runs.values()))
            stopped = workers.submit(runtime.cancel, run.run_id)
            deadline = time.monotonic() + 5
            while not run.control.is_set() and time.monotonic() < deadline:
                time.sleep(0.005)
            assert run.control.is_set()
            assert not stopped.done()
            assert not run.finished.is_set()
        finally:
            release.set()
        assert stopped.result(timeout=10)
        with pytest.raises(PackageCallCancelled):
            call.result(timeout=5)
    assert commits == [True]
    with engine.connect() as connection:
        assert connection.scalars(text("SELECT value FROM effects")).all() == ["completed stage"]


def test_stage_that_already_committed_is_preserved_but_call_can_still_be_stopped(
    production_cell, monkeypatch,
):
    snapshot, config, engine = production_cell
    committing, release, stopping = Event(), Event(), Event()
    (snapshot.source / "frontend.py").write_text("""
from site_package_sdk import db
import time

def write():
    db.execute("INSERT INTO effects VALUES ('completed')")
    time.sleep(30)  # The operation is still running after the first stage.
""")

    @event.listens_for(config["resources"].session_factory, "before_commit")
    def pause_commit(_session):
        committing.set()
        assert release.wait(10)

    with closing(_runtime(snapshot, config)) as runtime, ThreadPoolExecutor(max_workers=2) as workers:
        call = workers.submit(runtime.call, 7, "frontend", "write", {})
        try:
            assert committing.wait(10)
            run = next(iter(runtime.runs.values()))
            stop = run.control.stop

            def observed_stop(failure):
                stopping.set()
                return stop(failure)

            monkeypatch.setattr(run.control, "stop", observed_stop)
            stopped = workers.submit(runtime.cancel, run.run_id)
            assert stopping.wait(5)
            assert not stopped.done()
        finally:
            release.set()
        with pytest.raises(PackageCallCancelled):
            call.result(timeout=10)
        assert stopped.result(timeout=5)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT value FROM effects")).scalars().all() == ["completed"]


def test_validation_rolls_back_and_activation_commits(production_cell):
    snapshot, config, engine = production_cell
    with closing(_runtime(snapshot, config)) as runtime:
        runtime.validate(snapshot)
        with engine.connect() as connection:
            assert connection.scalar(text("SELECT COUNT(*) FROM effects")) == 0
        assert (
            Path(config["state_root"]) / "resources" / "7" / "prepared"
        ).read_text() == "ready"
        runtime.prepare(snapshot)
    with engine.connect() as connection:
        assert connection.execute(
            text("SELECT value FROM effects")
        ).scalars().all() == ["prepare"]
    assert (
        Path(config["state_root"]) / "resources" / "7" / "prepared"
    ).read_text() == "ready"


def test_discovery_is_published_only_after_known_commit(production_cell):
    snapshot, config, engine = production_cell
    learning = _Learning(engine)
    environment = build_test_environment(snapshot, None, config, learning=learning)
    invocation = Invocation(7, "frontend", "write", {})
    with environment.operation(invocation, RunCancellation(), _admit_all, CallObservations()) as ctx:
        ctx.db.execute("INSERT INTO effects VALUES ('committed')")
        ctx.urls._frontier_counts["percentile"] += 2
        environment.after_call(ProcessUrlResult.completed())
    assert learning.calls == [(1, {"source_url_id": None, "source_value": None, "source_percentile": None, "counts": {"percentile": 2}})]
    with pytest.raises(RuntimeError):
        with environment.operation(invocation, RunCancellation(), _admit_all, CallObservations()) as ctx:
            ctx.db.execute("INSERT INTO effects VALUES ('rolled-back')")
            ctx.urls._frontier_counts["pruned"] += 1
            raise RuntimeError("rollback")
    assert len(learning.calls) == 1


def test_admission_uses_this_cell_for_its_package_and_the_runtime_for_others(
    production_cell, monkeypatch,
):
    snapshot, config, _ = production_cell
    foreign = []

    class Runtime:
        def call(self, package_id, entry, function_name, kwargs, *, deadline_monotonic):
            foreign.append((package_id, entry, function_name, kwargs, deadline_monotonic))
            return [False]

    from aichiver.packages.routing import ApexRoute
    monkeypatch.setattr("aichiver.packages.context.packages.apex_routes", lambda db, hosts: {
        host: ApexRoute(7 if host == "example.org" else 8, "ready") for host in hosts
    })
    environment = build_test_environment(snapshot, Runtime(), config)
    local = []
    with environment.operation(
        Invocation(7, "frontend", "write", {}), RunCancellation(),
        lambda urls: local.append(urls) or [True] * len(urls), CallObservations(),
    ) as ctx:
        assert ctx.packages.can_admit_url("https://example.org/")
        assert not ctx.packages.can_admit_url("https://example.net/")
        assert set(Path(config["state_root"]).joinpath("resources").iterdir()) == {
            ctx.resources,
        }
    assert local == [["https://example.org/"]]
    assert foreign == [(8, "admission", "can_admit_url", {"urls": ["https://example.net/"]}, None)]


def test_missing_quota_backend_fails_closed(production_cell):
    snapshot, config, _ = production_cell
    environment = build_test_environment(snapshot, None, config)
    with environment.operation(
        Invocation(7, "frontend", "write", {}), RunCancellation(), _admit_all, CallObservations(),
    ) as ctx:
        with pytest.raises(PackageContractError, match="quota backend"):
            ctx.http.get("https://example.org/")


@pytest.mark.parametrize("entry, function_name, deferred", [
    ("router", "process_url", True),
    ("frontend", "process_url", False),
    ("periodic", "run", True),
    ("lifecycle", "prepare", False),
])
def test_scheduled_operations_defer_quota_without_waiting(
    production_cell, entry, function_name, deferred,
):
    snapshot, config, _ = production_cell
    reservations, sends = [], []

    def reserve(url, deadline):
        reservations.append((url, deadline))
        return 0.005 if len(reservations) == 1 else None

    def respond(request):
        sends.append(str(request.url))
        return httpx.Response(200, stream=httpx.ByteStream(b"accepted"))

    config["resources"].reserve_http = reserve
    with httpx.Client(transport=httpx.MockTransport(respond)) as raw, DirectHttpClient(raw) as http:
        config["resources"].http = http
        environment = build_test_environment(snapshot, None, config)
        cancellation = RunCancellation()
        cancellation.deadline = time.monotonic() + 5
        kwargs = {}
        with environment.operation(
            Invocation(7, entry, function_name, kwargs),
            cancellation, _admit_all, CallObservations(),
        ) as ctx:
            if deferred:
                with pytest.raises(RateLimitDeferred):
                    ctx.http.get("https://example.org/")
            else:
                assert ctx.http.get("https://example.org/").body == b"accepted"
    assert len(reservations) == (1 if deferred else 2)
    assert all(deadline == cancellation.deadline for _, deadline in reservations)
    assert sends == ([] if deferred else ["https://example.org/"])


def test_quota_deferred_url_releases_same_cell_to_another_apex_without_fetch_failure(production_cell):
    snapshot, config, _ = production_cell
    (snapshot.source / "router.py").write_text("""
from site_package_sdk import DefaultSiteScript
script = DefaultSiteScript()
def select(url, function_name, kwargs):
    return getattr(script, function_name)(**kwargs)
""")
    with (snapshot.source / "frontend.py").open("a") as stream:
        stream.write("""
def fetch(url):
    from site_package_sdk import http
    return {'body': http.get(url).body, 'pid': os.getpid()}
""")
    reserved, release = Event(), Event()
    reservations, sends = [], []

    def reserve(url, deadline):
        reservations.append(url)
        if url == "https://example.org/limited":
            reserved.set()
            assert release.wait(timeout=5)
            return 5.0
        return None

    def respond(request):
        sends.append(str(request.url))
        return httpx.Response(200, stream=httpx.ByteStream(b"other apex"))

    config["resources"].reserve_http = reserve
    request = ProcessUrlRequest("https://example.org/limited", url_id=12, apex_domain_id=3, apex_hostname="example.org")
    observations = CallObservations()
    with httpx.Client(transport=httpx.MockTransport(respond)) as raw, DirectHttpClient(raw) as http:
        config["resources"].http = http
        with ThreadPoolExecutor(max_workers=2) as workers, closing(_runtime(snapshot, config)) as runtime:
            initial = runtime.call(7, "frontend", "write", {})
            limited = workers.submit(
                runtime.call, 7, "router", "process_url", {"request": request},
                url=request.url, observations=observations,
            )
            try:
                assert reserved.wait(timeout=3)
                other = workers.submit(
                    runtime.call, 7, "frontend", "fetch", {"url": "https://example.net/ready"},
                )
                deadline = time.monotonic() + 3
                while len(runtime.runs) < 2 and time.monotonic() < deadline:
                    time.sleep(0.005)
                assert sorted(run["state"] for run in runtime.status_snapshot()["runs"]) == ["queued", "running"]
                release.set()
                assert limited.result(timeout=2) == ProcessUrlResult.deferred("rate_limited", retry_after_seconds=5)
                assert other.result(timeout=2) == {"body": b"other apex", "pid": initial["pid"]}
            finally:
                release.set()
    assert reservations == [request.url, "https://example.net/ready"]
    assert sends == ["https://example.net/ready"]
    assert observations.fetch_failure is None
    assert observations.committed_fetch_observation is None


def test_fetch_summary_uses_the_package_transaction(production_cell):
    snapshot, config, engine = production_cell
    GetUrlState.__table__.create(engine)
    with engine.begin() as connection:
        connection.execute(GetUrlState.__table__.insert().values(url_id=12))

    environment = build_test_environment(snapshot, None, config)
    request = ProcessUrlRequest("https://example.org/", url_id=12, apex_domain_id=3, apex_hostname="example.org")
    invocation = Invocation(
        7, "router", "process_url", {"request": request}, url=request.url
    )
    response = FetchedResponse(
        requested_url=request.url,
        request_method="GET",
        request_body=None,
        request_content_type=None,
        body=b"ok",
        status_code=200,
        content_type="text/plain",
        final_url=request.url,
    )
    with environment.operation(invocation, RunCancellation(), _admit_all, CallObservations()) as ctx:
        ctx.stage_fetch_observation(response)
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT last_http_status, last_fetch_success_at FROM get_url_states"
            )
        ).one()
        assert row.last_http_status == 200
        assert row.last_fetch_success_at is not None
    observations = CallObservations()
    with pytest.raises(TimeoutError):
        with environment.operation(invocation, RunCancellation(), _admit_all, observations) as ctx:
            ctx.stage_fetch_failure(request.url, TimeoutError("fetch timeout"))
            raise TimeoutError("fetch timeout")
    observed = observations.fetch_failure
    assert observed.url_id == request.url_id
    assert observed.error_kind == GetUrlErrorKind.TIMEOUT
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT last_http_status, last_fetch_error_kind FROM get_url_states"
            )
        ).one()
        assert tuple(row) == (200, None)


@pytest.mark.parametrize("caught", [False, True])
def test_fetch_failure_reaches_host_observations_on_error_and_deferred(production_cell, caught):
    snapshot, config, engine = production_cell
    checkouts = []

    @event.listens_for(engine, "checkout")
    def record_checkout(*_args):
        checkouts.append(True)
    (snapshot.source / "router.py").write_text("""
from site_package_sdk import ProcessUrlResult, urls
def select(url, function_name, kwargs):
    request = kwargs['request']
    failure = TimeoutError('transport timeout')
    urls.stage_fetch_failure(request.url, failure)
    if kwargs['caught']:
        return ProcessUrlResult.deferred('retry', retry_after_seconds=1)
    raise failure
""")
    request = ProcessUrlRequest("https://example.org/", url_id=12, apex_domain_id=3, apex_hostname="example.org")
    observations = CallObservations()
    with closing(_runtime(snapshot, config)) as runtime:
        def invoke():
            return runtime.call(
                7, "router", "process_url", {"request": request, "caught": caught},
                url=request.url, observations=observations,
            )
        if caught:
            assert invoke().outcome == "deferred"
        else:
            with pytest.raises(PackageCallFailed, match="transport timeout"):
                invoke()
    assert observations.fetch_failure.url_id == 12
    assert observations.fetch_failure.error_kind == "timeout"
    assert checkouts == []


@pytest.mark.parametrize("committed", [False, True])
def test_host_keeps_failure_and_only_confirmed_success_baseline(
    production_cell, committed,
):
    snapshot, config, engine = production_cell
    GetUrlState.__table__.create(engine)
    with engine.begin() as connection:
        connection.execute(GetUrlState.__table__.insert().values(url_id=12))
    (snapshot.source / "router.py").write_text("""
from site_package_sdk import FetchedResponse, ProcessUrlResult, urls
def select(url, function_name, kwargs):
    request = kwargs['request']
    urls.stage_fetch_observation(FetchedResponse(
        requested_url=request.url, request_method='GET', request_body=None,
        request_content_type=None, body=b'ok', status_code=200,
        content_type='text/plain', final_url=request.url,
    ))
    urls.stage_fetch_failure(request.url, TimeoutError('transport failure'))
    if not kwargs['committed']:
        raise RuntimeError('rollback')
    return ProcessUrlResult.deferred('retry', retry_after_seconds=1)
""")
    request = ProcessUrlRequest("https://example.org/", url_id=12, apex_domain_id=3, apex_hostname="example.org")
    observations = CallObservations()
    with closing(_runtime(snapshot, config)) as runtime:
        def invoke():
            return runtime.call(
                7, "router", "process_url", {"request": request, "committed": committed},
                url=request.url, observations=observations,
            )
        if committed:
            assert invoke().outcome == "deferred"
        else:
            with pytest.raises(PackageCallFailed, match="rollback"):
                invoke()
    assert observations.fetch_failure.error_kind == "timeout"
    assert observations.committed_fetch_observation is not None
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT last_http_status FROM get_url_states")) == 200


@pytest.mark.parametrize("fail", [False, True])
def test_activation_and_package_prepare_share_one_transaction(production_cell, fail):
    snapshot, config, engine = production_cell

    def activate(session):
        assert session.scalar(text("SELECT COUNT(*) FROM effects")) == 1
        session.execute(text("INSERT INTO effects VALUES ('activated')"))
        if fail:
            raise RuntimeError("activation failed")

    with closing(_runtime(snapshot, config)) as runtime:
        if fail:
            with pytest.raises(RuntimeError, match="activation failed"):
                runtime.prepare(snapshot, before_commit=activate)
        else:
            runtime.prepare(snapshot, before_commit=activate)
    with engine.connect() as connection:
        values = connection.execute(text("SELECT value FROM effects")).scalars().all()
    assert values == ([] if fail else ["prepare", "activated"])


def test_deadline_rolls_back_without_closing_shared_host_resources(
    production_cell,
):
    snapshot, config, engine = production_cell
    with closing(_runtime(snapshot, config)) as runtime:
        runtime.call(7, "frontend", "write", {})
        started = time.monotonic()
        with pytest.raises(PackageCallTimedOut):
            runtime.call(7, "frontend", "write", {"outcome": "cancel"}, timeout=0.05)
        assert time.monotonic() - started < 2
        second = runtime.call(7, "frontend", "write", {})
        assert second["count"] == 1
    with engine.connect() as connection:
        assert connection.execute(
            text("SELECT value FROM effects")
        ).scalars().all() == ["completed", "completed"]


def test_commit_failure_rolls_back_package_effects(production_cell):
    snapshot, config, engine = production_cell
    @event.listens_for(config["resources"].session_factory, "before_commit")
    def fail_commit(_session):
        raise RuntimeError("commit failed")

    with closing(_runtime(snapshot, config)) as runtime:
        with pytest.raises(RuntimeError, match="commit failed"):
            runtime.call(7, "frontend", "write", {})
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT COUNT(*) FROM effects")) == 0


def test_commit_runs_in_host_and_cannot_mutate_the_script_return_value(production_cell):
    snapshot, config, engine = production_cell
    committing_pids = []

    @event.listens_for(config["resources"].session_factory, "before_commit")
    def observe_commit(_session):
        committing_pids.append(os.getpid())

    (snapshot.source / "frontend.py").write_text("""
from sqlalchemy import event
from sqlalchemy.orm import Session
from site_package_sdk import db

result = {'phase': 'before'}

@event.listens_for(Session, 'before_commit')
def mutate_result(_session):
    result['phase'] = 'after'

def write():
    db.execute("INSERT INTO effects VALUES ('committed')")
    return result

def latest():
    return result
""")
    with closing(_runtime(snapshot, config)) as runtime:
        assert runtime.call(7, "frontend", "write", {}) == {"phase": "before"}
        assert runtime.call(7, "frontend", "latest", {}) == {"phase": "before"}
    assert committing_pids == [os.getpid()]
    with engine.connect() as connection:
        assert connection.execute(
            text("SELECT value FROM effects")
        ).scalars().all() == ["committed"]


def test_plain_operation_discovery_is_committed_even_when_ingress_fails(
    production_cell,
):
    snapshot, config, engine = production_cell
    learning = _Learning(engine, fail=True)
    environment = build_test_environment(snapshot, None, config, learning=learning)
    with environment.operation(
        Invocation(7, "frontend", "write", {}), RunCancellation(), _admit_all, CallObservations(),
    ) as ctx:
        ctx.db.execute("INSERT INTO effects VALUES ('committed')")
        ctx.urls._frontier_counts["keyword"] += 1
    assert learning.calls[0][0] == 1
    assert learning.calls[0][1]["counts"] == {"keyword": 1}
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT COUNT(*) FROM effects")) == 1


@pytest.mark.parametrize("status", [200, 204, 206, 299, 301, 304, 403, 404, 418, 503])
def test_selected_http_observation_and_result_only_accept_2xx(production_cell, status):
    snapshot, config, engine = production_cell
    GetUrlState.__table__.create(engine)
    with engine.begin() as connection:
        connection.execute(GetUrlState.__table__.insert().values(url_id=12))
    (snapshot.source / "router.py").write_text("""
from site_package_sdk import FetchedResponse, ProcessUrlResult, urls
def select(url, function_name, kwargs):
    request = kwargs['request']
    urls.stage_fetch_observation(FetchedResponse(
        requested_url=request.url, request_method='GET', request_body=None,
        request_content_type=None, body=b'evidence', status_code=kwargs['status'],
        content_type='text/plain', final_url=request.url,
    ))
    return ProcessUrlResult.completed()
""")
    request = ProcessUrlRequest("https://example.org/", url_id=12, apex_domain_id=3, apex_hostname="example.org")
    observations = CallObservations()
    with closing(_runtime(snapshot, config)) as runtime:
        result = runtime.call(7, "router", "process_url", {"request": request, "status": status},
                              url=request.url, observations=observations)
    ok = 200 <= status < 300
    assert result.outcome == ("completed" if ok else "failed")
    assert result.error_kind == (None if ok else "http_error")
    with config['resources'].session_factory() as db:
        state = db.get(GetUrlState, 12)
        assert state.last_http_status == status
        assert (state.last_fetch_success_at is not None) == ok
        assert state.last_fetch_error_kind == (None if ok else GetUrlErrorKind.HTTP_ERROR)


def test_caught_transport_failure_cannot_be_returned_as_completed(production_cell):
    snapshot, config, _ = production_cell
    (snapshot.source / 'router.py').write_text("""
from site_package_sdk import ProcessUrlResult, http
def select(url, function_name, kwargs):
    try:
        http.post(url, body=b'')
    except Exception:
        pass
    return ProcessUrlResult.completed()
""")
    def fail(request):
        raise httpx.ConnectError('upstream unavailable', request=request)
    config['resources'].reserve_http = lambda *args: None
    with httpx.Client(transport=httpx.MockTransport(fail)) as raw, DirectHttpClient(raw) as http:
        config['resources'].http = http
        request = ProcessUrlRequest('https://example.org/', url_id=None, apex_domain_id=3,
                                    apex_hostname='example.org', method='POST')
        with closing(_runtime(snapshot, config)) as runtime:
            result = runtime.call(7, 'router', 'process_url', {'request': request}, url=request.url)
        assert result.outcome == 'failed'
        assert result.error_kind == 'network_error'
