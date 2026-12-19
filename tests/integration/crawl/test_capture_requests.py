from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import time

import pytest
from sqlalchemy import func, select
from site_package_sdk import CaptureRef, ProcessUrlResult

from aichiver.crawl.capture_requests import CaptureRequestRunner, request_status
from aichiver.db.models import ApexDomain, CaptureRequest, GetUrl, PostUrl, SiteAiPackage
from aichiver.packages.contracts import CallDeferred, PackageCallTimedOut


@pytest.mark.parametrize('method', ['GET', 'POST'])
def test_blacklisted_request_is_skipped_without_network_or_failure_counts(postgres_session_factory, method):
    from aichiver.db.models import ApexBlacklistEntry
    def unexpected_call(*args, **kwargs):
        pytest.fail('blacklisted requests must not enter a package or send HTTP')
    runner = CaptureRequestRunner(SimpleNamespace(call=unexpected_call))
    with postgres_session_factory() as db:
        db.add(SiteAiPackage(id=0))
        db.commit()
        identity = runner.submit(db, url='https://sub.blocked.com/path', method=method)
        apex = db.scalar(select(ApexDomain))
        db.add(ApexBlacklistEntry(apex_domain_id=apex.id))
        db.commit()
        assert runner.run_next_due(db)['status'] == 'skipped'
        assert runner.execute(db, identity)['reason_code'] == 'runtime-blacklist'
        assert db.get(CaptureRequest, identity).state == 'completed'
        db.refresh(apex)
        assert apex.success_count == apex.failure_count == 0
        assert runner.run_next_due(db) is None


@pytest.fixture(autouse=True)
def authoring_policy(postgres_session_factory):
    from aichiver.db.models import SiteAiAuthoringPolicy
    with postgres_session_factory.begin() as db:
        db.add(SiteAiAuthoringPolicy(id=1, success_weight=1, failure_weight=1,
                                     thresholds=[], global_notes_auto=False))


def test_pending_post_survives_sessions_and_runs_with_all_original_options(postgres_session_factory):
    sessions = postgres_session_factory
    calls = []
    result = [CallDeferred("waiting")]

    def call(*args, **kwargs):
        calls.append((args, kwargs))
        return result[0]

    runner = CaptureRequestRunner(SimpleNamespace(call=call))
    with sessions() as db:
        db.add(SiteAiPackage(id=0))
        db.commit()
        identity = runner.submit(db, url="https://example.com/post", method="POST", body=b"a=1\x00\xff",
                                 content_type="application/x-www-form-urlencoded", proxy_url="http://proxy:8080",
                                 max_seconds=37)
        assert runner.execute(db, identity)["status"] == "pending"
        apex = db.scalar(select(ApexDomain))
        from tests.helpers.routing import binding
        waiting = binding(db, apex.id)
        db.commit()
    with sessions() as db:
        saved = db.get(CaptureRequest, identity)
        assert saved.body == b"a=1\x00\xff" and saved.state == "pending"
        assert db.scalar(select(func.count()).select_from(GetUrl)) == 0
        assert db.scalar(select(func.count()).select_from(PostUrl)) == 1
        assert runner.run_next_due(db) is None
        assert len(calls) == 1

        from aichiver.authoring.store import AuthoringJobRepository
        AuthoringJobRepository(db).finish(waiting.job_id, state="cancelled")
        db.commit()
    result[0] = ProcessUrlResult.completed(CaptureRef("post", 123))
    with sessions() as db:
        assert runner.run_next_due(db)["request_id"] == identity
        assert runner.run_next_due(db) is None
        saved = db.get(CaptureRequest, identity)
        assert saved.state == "completed", saved.error
        assert request_status(saved)["capture_id"] == "123"
    args, kwargs = calls[-1]
    assert args[:3] == (0, "router", "process_url")
    request = args[3]["request"]
    assert (request.url, request.method, request.body, request.content_type, request.proxy_url) == (
        "https://example.com/post", "POST", b"a=1\x00\xff", "application/x-www-form-urlencoded", "http://proxy:8080",
    )
    assert kwargs["url"] == request.url and kwargs["timeout"] == 37
    assert "observations" in kwargs


@pytest.mark.parametrize("started", [False, True])
def test_timed_out_post_can_retry_only_before_execution(postgres_session_factory, started):
    deadline = time.monotonic() + 10

    def expire(*args, observations, deadline_monotonic, **kwargs):
        assert deadline_monotonic == deadline
        observations.started = started
        raise PackageCallTimedOut("deadline expired")

    runner = CaptureRequestRunner(SimpleNamespace(call=expire))
    with postgres_session_factory() as db:
        db.add(SiteAiPackage(id=0))
        db.commit()
        identity = runner.submit(db, url="https://example.com/post", method="POST", body=b"payload")
        if started:
            with pytest.raises(PackageCallTimedOut):
                runner.execute(db, identity, deadline_monotonic=deadline)
            assert runner.run_next_due(db) is None
        else:
            assert runner.execute(db, identity, deadline_monotonic=deadline)["status"] == "pending"
        saved = db.get(CaptureRequest, identity)
        assert saved.state == ("failed" if started else "pending")
        assert saved.body == b"payload"


def test_failed_or_interrupted_post_is_not_automatically_replayed(postgres_session_factory):
    calls = []

    def fail(*args, **kwargs):
        calls.append(args)
        raise RuntimeError("connection disappeared after sending request")

    runner = CaptureRequestRunner(SimpleNamespace(call=fail))
    with postgres_session_factory() as db:
        db.add(SiteAiPackage(id=0))
        db.commit()
        identity = runner.submit(db, url="https://example.com/post", method="POST")
        with pytest.raises(RuntimeError):
            runner.execute(db, identity)
        assert runner.run_next_due(db) is None
        assert request_status(db.get(CaptureRequest, identity))["status"] == "failed"
        interrupted = runner.submit(db, url="https://example.com/other", method="POST")
        db.get(CaptureRequest, interrupted).state = "running"
        db.commit()
        runner.recover(db)
        assert db.get(CaptureRequest, interrupted).state == "indeterminate"
        assert runner.run_next_due(db) is None
        assert len(calls) == 1


def test_api_and_background_cannot_execute_the_same_post_twice(postgres_session_factory):
    sessions = postgres_session_factory
    entered, release = Event(), Event()
    calls = []

    def call(*args, **kwargs):
        calls.append(args)
        entered.set()
        assert release.wait(5)
        return ProcessUrlResult.completed()

    runner = CaptureRequestRunner(SimpleNamespace(call=call))
    with sessions() as db:
        db.add(SiteAiPackage(id=0))
        db.commit()
        identity = runner.submit(db, url="https://example.com/post", method="POST")
        stale = db.get(CaptureRequest, identity)
        assert stale.state == "pending"

        def run():
            with sessions() as worker:
                return runner.run_next_due(worker)

        with ThreadPoolExecutor(max_workers=1) as pool:
            background = pool.submit(run)
            try:
                assert entered.wait(3)
                assert runner.execute(db, identity)["status"] == "running"
            finally:
                release.set()
            outcome = background.result(timeout=3)
            assert outcome["status"] == "completed", outcome
        assert len(calls) == 1

@pytest.mark.parametrize("settlement_failure", [False, True])
def test_topic_run_commits_each_seed_and_continues_after_a_failed_item(
    postgres_session_factory, monkeypatch, settlement_failure,
):
    from threading import RLock
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from aichiver.api import operator
    from aichiver.learning.topic.profile import TopicSeedUrl
    from aichiver.packages.contracts import PackageCallFailed, PackageSettlementFailed

    calls, persisted = [], []

    def call(*args, observations, **kwargs):
        request = args[3]["request"]
        calls.append(request.url)
        observations.started = True
        with postgres_session_factory() as db:
            persisted.append(dict(db.execute(select(CaptureRequest.url, CaptureRequest.state)).all()))
        if request.url.endswith("/failed"):
            if settlement_failure:
                raise PackageSettlementFailed("receipt outcome unknown")
            raise PackageCallFailed("ValueError", "seed failed")
        return ProcessUrlResult.completed()

    profile = SimpleNamespace(canonical_name="test", seed_urls=tuple(
        TopicSeedUrl(f"https://example.com/{name}") for name in ("first", "failed", "last")
    ))
    monkeypatch.setattr(operator, "get_settings", lambda: None)
    monkeypatch.setattr(operator, "load_topic_profile", lambda settings: profile)
    with postgres_session_factory.begin() as db:
        db.add(SiteAiPackage(id=0))
    crawl = []
    resources = SimpleNamespace(
        session_factory=postgres_session_factory,
        capture_requests=CaptureRequestRunner(SimpleNamespace(call=call)),
        coordinator=SimpleNamespace(
            accepting=True, control_lock=RLock(), pool=SimpleNamespace(wait_idle=lambda **kwargs: None),
        ),
        frontier_runner=SimpleNamespace(
            run_next=lambda db, **kwargs: crawl.append("run") or {"status": "completed"},
            flush=lambda db: crawl.append("flush"),
        ),
    )
    app = FastAPI()
    app.state.resources = resources
    app.include_router(operator.router)
    with TestClient(app) as client:
        response = client.post("/api/operator/topic/run", json={"seed": True, "max_iterations": 1})

    assert response.status_code == 200, response.text
    result = response.json()
    failure_status = "settlement_failed" if settlement_failure else "failed"
    seeds = result["phases"]["seed"]
    assert seeds["seed_count"] == 3 and seeds["stop_reason"] == "completed"
    assert [seed["result"]["status"] for seed in seeds["seeds"]] == ["completed", failure_status, "completed"]
    assert calls == [seed.url for seed in profile.seed_urls]
    assert persisted[1][calls[0]] == "completed"
    assert persisted[2][calls[0]] == "completed" and persisted[2][calls[1]] == "failed"
    assert crawl == ["run", "flush"]
    assert result["phases"]["crawl"]["iterations"] == 1
    with postgres_session_factory() as db:
        assert dict(db.execute(select(CaptureRequest.url, CaptureRequest.state)).all()) == {
            calls[0]: "completed", calls[1]: "failed", calls[2]: "completed",
        }
        apex = db.scalar(select(ApexDomain))
        assert apex.success_count == 0 and apex.failure_count == int(not settlement_failure)  # No HTTP response was observed.


def test_manual_coordinator_retries_pending_requests_but_never_uncertain_posts(postgres_session_factory):
    from aichiver.crawl.coordinator import ResidentCoordinator
    from aichiver.crawl.frontier.pool import CrawlPool

    calls = []

    def call(*args, observations, **kwargs):
        request = args[3]["request"]
        calls.append(request.url)
        if request.url.endswith("/failed"):
            observations.started = True
            raise RuntimeError("connection lost after sending POST")
        if calls.count(request.url) == 1:
            return CallDeferred("waiting")
        return ProcessUrlResult.completed()

    def no_background_work(*args):
        pytest.fail("manual mode must not dispatch frontier or periodic work")

    runner = CaptureRequestRunner(SimpleNamespace(call=call))
    with postgres_session_factory() as db:
        db.add(SiteAiPackage(id=0))
        db.commit()
        pending = runner.submit(db, url="https://example.com/pending", method="POST", body=b"original")
        assert runner.execute(db, pending)["status"] == "pending"
        failed = runner.submit(db, url="https://example.com/failed", method="POST")
        assert runner.execute(db, failed, propagate=False)["status"] == "failed"
        uncertain = runner.submit(db, url="https://example.com/uncertain", method="POST")
        db.get(CaptureRequest, uncertain).state = "running"
        db.commit()
        runner.recover(db)

    pool = CrawlPool(
        SimpleNamespace(reserve_next=no_background_work, flush=lambda db: None),
        session_factory=postgres_session_factory, capture_requests=runner,
        periodic_runner=SimpleNamespace(run_next_due=no_background_work),
        workers=1, periodic_workers=1, idle_sleep_seconds=0.001, periodic_poll_seconds=0.01,
    )
    wake = Event()
    coordinator = ResidentCoordinator(
        pool, SimpleNamespace(reconcile=lambda: None, request_stop=wake.set, wake=wake.set, wait_for_work=wake.wait),
        background_crawl_enabled=False, runtime_failure_flush=lambda: None, runtime_failure_delay=lambda: None,
    )
    coordinator.start()
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with postgres_session_factory() as db:
                if db.get(CaptureRequest, pending).state == "completed":
                    break
            time.sleep(0.01)
        with postgres_session_factory() as db:
            assert db.get(CaptureRequest, pending).state == "completed"
            assert db.get(CaptureRequest, failed).state == "failed"
            assert db.get(CaptureRequest, uncertain).state == "indeterminate"
            assert runner.run_next_due(db) is None
        assert calls == ["https://example.com/pending", "https://example.com/failed", "https://example.com/pending"]
    finally:
        coordinator.stop()


@pytest.mark.parametrize("failure_stage", ["call", "processing"])
@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize("propagate", [False, True])
def test_settlement_failure_marks_request_failed_without_replay(
    postgres_session_factory, monkeypatch, failure_stage, method, propagate,
):
    from aichiver.db.models import GetUrlState
    from aichiver.packages.contracts import PackageSettlementFailed

    calls = []

    def call(*args, **kwargs):
        calls.append(args)
        if failure_stage == "call":
            raise PackageSettlementFailed("receipt outcome unknown")
        return ProcessUrlResult.completed()

    if failure_stage == "processing":
        def fail_settlement(*args, **kwargs):
            raise OSError("processing write failed")
        monkeypatch.setattr("aichiver.crawl.capture_requests.write_processing_facts", fail_settlement)
    runner = CaptureRequestRunner(SimpleNamespace(call=call))
    with postgres_session_factory() as db:
        db.add(SiteAiPackage(id=0))
        db.commit()
        identity = runner.submit(db, url="https://example.com/item", method=method)
        if propagate:
            with pytest.raises(PackageSettlementFailed):
                runner.execute(db, identity)
            outcome = request_status(db.get(CaptureRequest, identity))
        else:
            outcome = runner.execute(db, identity, propagate=False)
        saved = db.get(CaptureRequest, identity)
        assert outcome["status"] == request_status(saved)["status"] == "settlement_failed"
        assert saved.state == "failed"
        assert saved.error
        assert runner.run_next_due(db) is None
        assert runner.execute(db, identity)["status"] == "settlement_failed"
        assert len(calls) == 1
        if method == "GET":
            assert db.get(GetUrlState, saved.url_id).last_processing_attempted_at is None
        apex = db.scalar(select(ApexDomain))
        assert (apex.success_count, apex.failure_count) == (0, 0)


@pytest.fixture
def live_pipeline(postgres_session_factory, tmp_path):
    """Actual package Cell, SDK, host transaction and storage; only transport is fake."""
    import gzip
    from pathlib import Path
    import shutil
    import httpx
    from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
    from aichiver.infra.browser import DirectBrowserClient
    from aichiver.infra.http import DirectHttpClient
    from aichiver.packages.environment import ProductionRunEnvironment
    from aichiver.packages.layout import PackageLayout
    from aichiver.packages.routing import RouteReader
    from aichiver.packages.runtime import PackageRuntime
    from aichiver.packages.source.contracts import RuntimeSnapshot

    state = SimpleNamespace(
        raw=gzip.compress(b'<html><a href="/next">Next page</a></html>'),
        sends=[], delays=[], broken_stream=False,
    )

    class BrokenStream(httpx.SyncByteStream):
        def __iter__(self):
            yield state.raw
            raise httpx.ReadError("truncated transport")

    def respond(request):
        state.sends.append((request.method, str(request.url), request.content))
        return httpx.Response(200, headers={"Content-Type": "text/html", "Content-Encoding": "gzip"},
                              stream=BrokenStream() if state.broken_stream else httpx.ByteStream(state.raw))

    source = tmp_path / "source"
    shutil.copytree(Path(__file__).resolve().parents[3] / "scripts/site_packages/0", source)
    state.source = source
    layout = PackageLayout(tmp_path / "state", source)
    layout.ensure_directories()
    state.storage = LocalArtifactStorage(tmp_path / "artifacts", packfile_max_bytes=4096)
    browser = DirectBrowserClient()
    with postgres_session_factory.begin() as db:
        db.add(SiteAiPackage(id=0))
    with httpx.Client(transport=httpx.MockTransport(respond)) as raw, DirectHttpClient(raw) as http:
        def environment(snapshot, runtime):
            return ProductionRunEnvironment(
                snapshot, runtime=runtime, session_factory=postgres_session_factory, layout=layout,
                http=http, browser=browser, storage=state.storage,
                reserve_http=lambda url, deadline: state.delays.pop(0) if state.delays else None,
            )
        runtime = PackageRuntime(lambda identity: RuntimeSnapshot(identity, source, "test"),
                                 environment_factory=environment, route_reader=RouteReader(postgres_session_factory))
        state.runner = CaptureRequestRunner(runtime)
        try:
            yield state
        finally:
            runtime.close()
            browser.close()


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_modes_share_raw_archive_dedup_and_keep_post_out_of_get_state(
    postgres_session_factory, live_pipeline, method,
):
    from aichiver.db.models import GetCapture, GetUrlState, PostCapture
    from aichiver.packages.context.archive import DirectArchive
    flow = live_pipeline
    with postgres_session_factory() as db:
        captures = []
        for _ in range(2):
            identity = flow.runner.submit(db, url="https://example.com/item", method=method,
                                           body=b"query=1" if method == "POST" else b"")
            outcome = flow.runner.execute(db, identity)
            assert outcome["status"] == "completed", outcome
            captures.append(outcome["capture_id"])
        assert captures[0] == captures[1]
        model = GetCapture if method == "GET" else PostCapture
        assert db.scalar(select(func.count()).select_from(model)) == 1
        saved = DirectArchive(db, storage=flow.storage).read(
            url="https://example.com/item", capture=CaptureRef(method.lower(), int(captures[0])),
        )
        assert saved.body == flow.raw
        discovered = db.scalar(select(GetUrl.id).where(GetUrl.path == "/next"))
        assert discovered is not None
        request = db.get(CaptureRequest, identity)
        if method == "GET":
            state = db.get(GetUrlState, request.url_id)
            assert state.last_fetch_success_at is not None
            assert state.processing_completed_count == 2
            assert state.last_processing_attempted_at is not None
        else:
            assert all(state.processing_completed_count == 0 for state in db.scalars(select(GetUrlState)))
        apex = db.scalar(select(ApexDomain))
        assert apex.success_count == 2 and apex.failure_count == 0
    assert len(flow.sends) == 2


def test_deferred_post_persists_mode_and_delay_without_sending_or_blocking_other_work(
    postgres_session_factory, live_pipeline,
):
    from datetime import UTC, datetime, timedelta
    flow = live_pipeline
    flow.delays.append(60)
    with postgres_session_factory() as db:
        identity = flow.runner.submit(db, url="https://example.com/post", method="POST", body=b"original\x00\xff",
                                       content_type="text/plain")
        outcome = flow.runner.execute(db, identity)
        assert outcome["status"] == "pending" and outcome["retry_after_seconds"] == 60
        assert flow.sends == []
        assert flow.runner.run_next_due(db) is None
        assert flow.runner.execute(db, identity)["status"] == "pending"
        other = flow.runner.submit(db, url="https://example.org/other")
        assert flow.runner.run_next_due(db)["request_id"] == other
        saved = db.get(CaptureRequest, identity)
        assert saved.next_attempt_at is not None
        saved.next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()
    with postgres_session_factory() as db:
        assert flow.runner.run_next_due(db)["status"] == "completed"
        assert flow.runner.run_next_due(db) is None
        assert db.scalar(select(ApexDomain.failure_count).where(ApexDomain.apex_hostname == "example.com")) == 0
    assert flow.sends == [("GET", "https://example.org/other", b""), ("POST", "https://example.com/post", b"original\x00\xff")]


def test_bad_gzip_keeps_each_failed_capture_and_counts_once(postgres_session_factory, live_pipeline):
    from aichiver.db.models import GetCapture, GetUrlState
    flow = live_pipeline
    flow.raw = b"invalid gzip bytes"
    with postgres_session_factory() as db:
        for _ in range(2):
            identity = flow.runner.submit(db, url="https://example.com/item")
            result = flow.runner.execute(db, identity)
            assert result["status"] == "failed" and result["error_kind"] == "content_decoding_error"
        captures = db.scalars(select(GetCapture)).all()
        assert len(captures) == 2 and captures[0].artifact_id == captures[1].artifact_id
        apex = db.scalar(select(ApexDomain))
        assert apex.failure_count == 2 and apex.success_count == 0
        state = db.scalar(select(GetUrlState))
        assert state.processing_completed_count == 0 and state.processing_consecutive_failures == 2


def test_failed_post_keeps_partial_raw_body_once_and_never_replays(postgres_session_factory, live_pipeline):
    from aichiver.db.models import PostCapture
    from aichiver.packages.context.archive import DirectArchive
    flow = live_pipeline
    flow.broken_stream = True
    with postgres_session_factory() as db:
        identity = flow.runner.submit(db, url="https://example.com/post", method="POST", body=b"submitted")
        assert flow.runner.execute(db, identity, propagate=False)["status"] == "failed"
        assert flow.runner.run_next_due(db) is None
        assert flow.runner.execute(db, identity)["status"] == "failed"
        capture = db.scalar(select(PostCapture))
        assert capture.error_kind == "network_error"
        assert DirectArchive(db, storage=flow.storage).read(
            url="https://example.com/post", capture=CaptureRef("post", capture.id),
        ).body == flow.raw
        assert db.scalar(select(ApexDomain.failure_count)) == 1
    assert flow.sends == [("POST", "https://example.com/post", b"submitted")]


def test_post_parser_error_retains_already_received_body(postgres_session_factory, live_pipeline):
    from aichiver.db.models import PostCapture
    from aichiver.packages.context.archive import DirectArchive
    flow = live_pipeline
    with (flow.source / "default_site.py").open("a") as source:
        source.write('''
def parse_failure(script, state):
    raise RuntimeError("site parser defect after fetch")
DEFAULT_SITE.process_hooks.insert_before("response-postprocess", "parse-failure", parse_failure)
''')
    with postgres_session_factory() as db:
        identity = flow.runner.submit(db, url="https://example.com/post", method="POST", body=b"submitted")
        assert flow.runner.execute(db, identity, propagate=False)["status"] == "failed"
        capture = db.scalar(select(PostCapture))
        assert capture.error_kind == "runtime_error"
        assert DirectArchive(db, storage=flow.storage).read(
            url="https://example.com/post", capture=CaptureRef("post", capture.id),
        ).body == flow.raw
        assert db.scalar(select(ApexDomain.failure_count)) == 1


def test_specialized_result_without_page_skips_host_analysis(postgres_session_factory, live_pipeline):
    flow = live_pipeline
    flow.raw = b"invalid gzip bytes"
    (flow.source / "router.py").write_text('''
from dataclasses import replace
from .default_site import DEFAULT_SITE

async def select(url, function_name, kwargs):
    result = await DEFAULT_SITE.process_url(**kwargs)
    return replace(result, page=None)
''')
    with postgres_session_factory() as db:
        identity = flow.runner.submit(db, url="https://example.com/item")
        assert flow.runner.execute(db, identity)["status"] == "completed"
        assert db.scalar(select(ApexDomain.failure_count)) == 0


def test_overlapping_explicit_gets_both_settle_without_losing_completion_counts(postgres_session_factory):
    from threading import Barrier
    from aichiver.db.models import GetUrlState
    barrier = Barrier(2)
    def call(*args, **kwargs):
        barrier.wait(timeout=5)
        return ProcessUrlResult.completed()
    runner = CaptureRequestRunner(SimpleNamespace(call=call))
    with postgres_session_factory() as db:
        db.add(SiteAiPackage(id=0))
        db.commit()
        ids = [runner.submit(db, url="https://example.com/item") for _ in range(2)]
    def execute(identity):
        with postgres_session_factory() as db:
            return runner.execute(db, identity, propagate=False)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(execute, ids))
    assert [result["status"] for result in results] == ["completed", "completed"], results
    with postgres_session_factory() as db:
        assert db.scalar(select(GetUrlState.processing_completed_count)) == 2
        assert db.scalar(select(ApexDomain.success_count)) == 0  # Completed business work is not an HTTP success.

