from __future__ import annotations

import gzip
from contextlib import closing
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import func, select, text

from aichiver.api.archive.history import _history_item
from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.archive.replay.capture_lookup import (
    ReplayStorageError,
    capture_selection,
    read_selection_bytes,
)
from aichiver.artifact_identity import artifact_content_key
from aichiver.capture.politeness.postgres import PostgresApexThrottle
from aichiver.capture.request_cost import request_cost_for_url
from aichiver.db.enums import GetUrlErrorKind
from aichiver.db.models import (
    ApexDomain,
    ApexRateLimitWindow,
    Artifact,
    ArtifactFile,
    AuthoringWorkflow,
    GetCapture,
    GetUrlState,
    PostCapture,
    SiteAiPackage,
)
from aichiver.db.url_persistence import get_or_create_url
from aichiver.infra.browser import DirectBrowserClient
from aichiver.infra.http import DirectHttpClient
from aichiver.packages.cell import RunCancellation
from aichiver.packages.contracts import (
    CallObservations,
    HostProcessingError,
    Invocation,
    PackageCallFailed,
    PackageContractError,
    PackageSettlementFailed,
)
from aichiver.packages.environment import ProductionRunEnvironment
from aichiver.packages.factory import apex_quota_reservation
from aichiver.packages.layout import PackageLayout
from aichiver.packages.runtime import PackageRuntime
from aichiver.packages.source.contracts import RuntimeSnapshot
from aichiver.url_identity import extract_apex_domain
from site_package_sdk import (
    CaptureRef,
    FetchedResponse,
    FetchRequest,
    HttpResult,
    ProcessUrlRequest,
    ProcessUrlResult,
)


@pytest.fixture
def flow(postgres_session_factory, tmp_path):
    sessions = postgres_session_factory
    storage = LocalArtifactStorage(tmp_path / "artifacts", packfile_max_bytes=1 << 20)
    storage.ensure_empty_packfile()
    with sessions.begin() as db:
        db.add(ArtifactFile(id=0, written_bytes=1))
        db.add(Artifact(id=0, content_key=artifact_content_key(b"")))
        db.add(SiteAiPackage(id=0))
        db.flush()
        url = get_or_create_url(db, "https://receipt.example/item")
        apex = db.scalar(select(ApexDomain).where(ApexDomain.apex_hostname == "receipt.example"))
        request = ProcessUrlRequest("https://receipt.example/item", url_id=url.id, apex_domain_id=apex.id, apex_hostname=apex.apex_hostname)
        db.execute(text("CREATE TABLE receipt_effects (value text)"))
    source = tmp_path / "source"
    source.mkdir()
    layout = PackageLayout(tmp_path / "state", source)
    layout.ensure_directories()
    client = httpx.Client(transport=httpx.MockTransport(lambda request: pytest.fail("no network")))
    http = DirectHttpClient(client)
    browser = DirectBrowserClient()
    environment = ProductionRunEnvironment(
        RuntimeSnapshot(0, source, "deployment"), runtime=None, session_factory=sessions,
        layout=layout, http=http, browser=browser, storage=storage,
    )

    def operation(*, validation=False, periodic=False):
        invocation = (Invocation(0, "lifecycle", "validate") if validation else
                      Invocation(0, "periodic" if periodic else "router", "refresh" if periodic else "process_url",
                                 {"apex_id": request.apex_domain_id} if periodic else {"request": request},
                                 url=None if periodic else request.url))
        observations = CallObservations()
        return environment.operation(invocation, RunCancellation(), lambda urls: [True] * len(urls), observations), observations

    try:
        yield SimpleNamespace(sessions=sessions, environment=environment, request=request,
                              storage=storage, operation=operation)
    finally:
        browser.close()
        http.close()
        client.close()


def response(flow, body=b"raw gzip prefix", *, method="GET", status=200):
    return FetchedResponse(
        requested_url=flow.request.url, request_method=method,
        request_body=b"query" if method == "POST" else None,
        request_content_type="text/plain" if method == "POST" else None,
        body=body, status_code=status, content_type="text/html", content_encoding="gzip",
        final_url="https://receipt.example/final", headers={"content-encoding": "gzip"},
    )


def test_staged_failure_survives_root_rollback_with_raw_body_and_exactly_one_count(flow):
    operation, observations = flow.operation()
    with pytest.raises(AssertionError, match="later parser defect"):
        with operation as context:
            context.db.execute("INSERT INTO receipt_effects VALUES ('rolled back')")
            context.archive.stage_failure(FetchRequest(flow.request.url), error_kind="content_decoding_error",
                                          error_message="bad gzip", response=response(flow))
            raise AssertionError("later parser defect")
    assert observations.failure_count_owned
    with flow.sessions() as db:
        capture = db.scalar(select(GetCapture))
        assert capture.error_kind == GetUrlErrorKind.CONTENT_DECODING_ERROR
        assert capture.error_message == "bad gzip" and capture.http_status == 200
        assert capture.final_url_override == "https://receipt.example/final"
        selected = capture_selection(db, capture_kind="get", capture_id=capture.id)
        assert selected.response_content_encoding == "gzip"
        assert read_selection_bytes(selected, storage=flow.storage) == b"raw gzip prefix"
        assert db.get(ApexDomain, flow.request.apex_domain_id).failure_count == 1
        assert db.scalar(select(func.count()).select_from(GetCapture)) == 1
        assert db.scalar(text("SELECT count(*) FROM receipt_effects")) == 0


def test_multiple_failures_preserve_absent_body_empty_body_and_repeated_bytes(flow):
    operation, observations = flow.operation(periodic=True)
    with operation as context:
        for raw in (None, b"", b"same", b"same"):
            context.archive.stage_failure(FetchRequest(flow.request.url), error_kind="network_error",
                                          response=None if raw is None else response(flow, raw))
    assert observations.failure_count_owned
    with flow.sessions() as db:
        captures = db.scalars(select(GetCapture).order_by(GetCapture.id)).all()
        assert len(captures) == 4 and len({row.id for row in captures}) == 4
        assert captures[0].artifact_id is None
        assert captures[1].artifact_id is not None
        assert captures[2].artifact_id == captures[3].artifact_id
        assert db.get(ApexDomain, flow.request.apex_domain_id).failure_count == 4
        absent = capture_selection(db, capture_kind="get", capture_id=captures[0].id)
        assert absent.artifact is None
        assert _history_item(absent)["artifact_id"] is None
        assert _history_item(absent)["error_kind"] == "network_error"
        with pytest.raises(ReplayStorageError, match="no response body"):
            read_selection_bytes(absent, storage=flow.storage)
        empty = capture_selection(db, capture_kind="get", capture_id=captures[1].id)
        assert read_selection_bytes(empty, storage=flow.storage) == b""


def test_post_failure_preserves_request_body_without_fabricating_response(flow):
    operation, _ = flow.operation(periodic=True)
    with operation as context:
        context.archive.stage_failure(FetchRequest(flow.request.url, method="POST", body=b"query",
                                                  content_type="text/plain"), error_kind="timeout")
    with flow.sessions() as db:
        capture = db.scalar(select(PostCapture))
        assert capture.response_artifact_id is None and capture.request_artifact_id is not None
        selected = capture_selection(db, capture_kind="post", capture_id=capture.id)
        assert flow.storage.get_bytes(selected.request_artifact.id, selected.request_artifact.size_bytes) == b"query"
        assert _history_item(selected)["response_artifact_id"] is None


def test_validation_discards_failure_receipts_and_package_writes(flow):
    operation, observations = flow.operation(validation=True)
    with operation as context:
        context.db.execute("INSERT INTO receipt_effects VALUES ('validation')")
        context.archive.stage_failure(FetchRequest(flow.request.url), error_kind="timeout", response=response(flow))
    assert not observations.failure_count_owned
    with flow.sessions() as db:
        assert db.scalar(select(func.count()).select_from(GetCapture)) == 0
        assert db.scalar(select(func.count()).select_from(Artifact)) == 1
        assert db.get(ApexDomain, flow.request.apex_domain_id).failure_count == 0
        assert db.scalar(text("SELECT count(*) FROM receipt_effects")) == 0


def test_unhandled_failure_uses_archived_response_after_original_capture_rolls_back(flow):
    operation, observations = flow.operation()
    with pytest.raises(AssertionError, match="after archive"):
        with operation as context:
            context.archive.store(response(flow, b"original entity"))
            raise AssertionError("after archive")
    assert observations.failure_count_owned
    with flow.sessions() as db:
        captures = db.scalars(select(GetCapture)).all()
        assert len(captures) == 1 and captures[0].error_kind == GetUrlErrorKind.RUNTIME_ERROR
        selected = capture_selection(db, capture_kind="get", capture_id=captures[0].id)
        assert read_selection_bytes(selected, storage=flow.storage) == b"original entity"
        assert db.get(ApexDomain, flow.request.apex_domain_id).failure_count == 1


def test_lost_receipt_commit_ack_keeps_count_owned_and_never_retries(flow, monkeypatch):
    from aichiver.packages import environment as module
    persist = module.persist_failure_receipts
    def acknowledgement_lost(*args, **kwargs):
        persist(*args, **kwargs)
        raise ConnectionError("receipt commit acknowledgement lost")
    monkeypatch.setattr(module, "persist_failure_receipts", acknowledgement_lost)
    operation, observations = flow.operation()
    with pytest.raises(PackageSettlementFailed, match="failed to settle capture receipts") as failure:
        with operation as context:
            context.archive.stage_failure(FetchRequest(flow.request.url), error_kind="timeout")
            flow.environment.after_call(ProcessUrlResult.failed("timeout"))
    assert isinstance(failure.value.__cause__, ConnectionError)
    assert "acknowledgement lost" in str(failure.value.__cause__)
    assert observations.failure_count_owned
    with flow.sessions() as db:
        assert db.scalar(select(func.count()).select_from(GetCapture)) == 1
        assert db.get(ApexDomain, flow.request.apex_domain_id).failure_count == 1


@pytest.mark.parametrize("entry, recorded", [("frontend", True), ("lifecycle", False)])
def test_explicit_receipt_entry_contract(flow, entry, recorded):
    observations = CallObservations()
    with flow.environment.operation(
        Invocation(0, entry, "run"), RunCancellation(), lambda urls: [True] * len(urls), observations,
    ) as context:
        context.archive.stage_failure(FetchRequest(flow.request.url), error_kind="timeout")
    assert observations.failure_count_owned is recorded
    with flow.sessions() as db:
        assert db.scalar(select(func.count()).select_from(GetCapture)) == int(recorded)
        assert db.get(ApexDomain, flow.request.apex_domain_id).failure_count == int(recorded)


def test_admission_explicitly_rejects_failure_receipts(flow):
    observations = CallObservations()
    with pytest.raises(PackageContractError, match="admission does not support"):
        with flow.environment.operation(
            Invocation(0, "admission", "admit"), RunCancellation(), lambda urls: [True] * len(urls), observations,
        ) as context:
            context.archive.stage_failure(FetchRequest(flow.request.url), error_kind="timeout")
    assert not observations.failure_count_owned
    with flow.sessions() as db:
        assert db.scalar(select(func.count()).select_from(GetCapture)) == 0
        assert db.get(ApexDomain, flow.request.apex_domain_id).failure_count == 0


def test_successful_if_changed_write_never_reuses_a_failed_capture(flow):
    failed, _ = flow.operation()
    with failed as context:
        context.archive.stage_failure(FetchRequest(flow.request.url), error_kind="runtime_error",
                                      response=response(flow, b"unchanged bytes"))
    succeeded, _ = flow.operation()
    with succeeded as context:
        result = context.archive.store(response(flow, b"unchanged bytes"), if_changed=True)
    assert result.created
    repeated, _ = flow.operation()
    with repeated as context:
        unchanged = context.archive.store(response(flow, b"unchanged bytes"), if_changed=True)
    assert not unchanged.created and unchanged.capture == result.capture
    with flow.sessions() as db:
        captures = db.scalars(select(GetCapture).order_by(GetCapture.id)).all()
        assert len(captures) == 2
        assert captures[0].error_kind == GetUrlErrorKind.RUNTIME_ERROR
        assert captures[1].error_kind is None
        assert captures[0].artifact_id == captures[1].artifact_id
        assert db.get(ApexDomain, flow.request.apex_domain_id).failure_count == 1


def test_periodic_failures_count_each_apex_independently(flow):
    operation, observations = flow.operation(periodic=True)
    with operation as context:
        for url in (flow.request.url, "https://another.example/one", "https://another.example/two"):
            context.archive.stage_failure(FetchRequest(url), error_kind="network_error")
    assert observations.failure_count_owned
    with flow.sessions() as db:
        counts = dict(db.execute(select(ApexDomain.apex_hostname, ApexDomain.failure_count)).all())
        assert counts == {"receipt.example": 1, "another.example": 2}
        assert db.scalar(select(func.count()).select_from(GetCapture)) == 3


@pytest.mark.parametrize("raise_after_staging", [False, True])
def test_cell_rpc_commits_receipt_and_prior_stage_before_result_or_error(flow, raise_after_staging):
    snapshot = flow.environment.snapshot
    (snapshot.source / "router.py").write_text('''
from site_package_sdk import FetchRequest, FetchedResponse, ProcessUrlResult, archive, db

def select(url, function_name, kwargs):
    request = kwargs["request"]
    db.execute("INSERT INTO receipt_effects VALUES ('cell write')")
    archive.stage_failure(
        FetchRequest(request.url), error_kind="content_decoding_error", error_message="bad gzip",
        response=FetchedResponse(requested_url=request.url, request_method="GET", request_body=None,
                                 request_content_type=None, body=b"cell raw prefix", status_code=200,
                                 content_type="text/html", content_encoding="gzip", final_url=request.url),
    )
    if kwargs["raise_after_staging"]:
        raise AssertionError("cell parser defect")
    return ProcessUrlResult.failed("content_decoding_error")
''')
    observations = CallObservations()
    diagnostics = []
    with closing(PackageRuntime(
        lambda package_id: snapshot, environment_factory=lambda source, runtime: flow.environment,
        failure_handler=lambda *args: diagnostics.append(args), startup_timeout=10,
    )) as runtime:
        kwargs = {"request": flow.request, "raise_after_staging": raise_after_staging}
        if raise_after_staging:
            with pytest.raises(PackageCallFailed, match="cell parser defect"):
                runtime.call(0, "router", "process_url", kwargs, url=flow.request.url, observations=observations)
        else:
            result = runtime.call(0, "router", "process_url", kwargs, url=flow.request.url, observations=observations)
            assert result.outcome == "failed" and result.error_kind == "content_decoding_error"
    assert len(diagnostics) == int(raise_after_staging)
    assert observations.failure_count_owned
    with flow.sessions() as db:
        captures = db.scalars(select(GetCapture)).all()
        assert len(captures) == 1 and captures[0].http_status == 200
        assert captures[0].error_kind == GetUrlErrorKind.CONTENT_DECODING_ERROR
        selected = capture_selection(db, capture_kind="get", capture_id=captures[0].id)
        assert read_selection_bytes(selected, storage=flow.storage) == b"cell raw prefix"
        assert db.get(ApexDomain, flow.request.apex_domain_id).failure_count == 1
        assert db.scalar(text("SELECT count(*) FROM receipt_effects")) == 1


@pytest.mark.parametrize("capacity", [10, 11])
@pytest.mark.parametrize("method", ["GET", "PATCH"])
def test_package_solver_actions_use_the_same_postgres_quota(flow, capacity, method):
    snapshot = flow.environment.snapshot
    (snapshot.source / "router.py").write_text("""
from aisolver import Solver
from site_package_sdk import ProcessUrlResult
from site_package_sdk.aio import http

async def select(url, function_name, kwargs):
    async def has_next(response):
        return response.content == b"first"

    async def next_page(response):
        method = kwargs["method"]
        options = {"json": {"page": 2}} if method == "PATCH" else {}
        return (await http.request(method, url + "/next.json", delay_seconds=lambda: 0, **options)).response

    solver = Solver({has_next: [next_page]})
    result = await http.request(kwargs["request"], solver=solver)
    assert result.original.body == b"first" and result.response.content == b"second"
    return ProcessUrlResult.completed()
""")
    flow.environment.reserve_http = apex_quota_reservation(
        PostgresApexThrottle(engine=flow.sessions.kw["bind"], windows=((60, capacity),))
    )
    sent = []

    def respond(request):
        sent.append((request.method, request.url.path))
        if request.method == "PATCH":
            assert request.content == b'{"page":2}'
        body = b"first" if len(sent) == 1 else b"second"
        return httpx.Response(200, stream=httpx.ByteStream(body))

    with httpx.Client(transport=httpx.MockTransport(respond)) as raw:
        flow.environment.http = DirectHttpClient(raw, request_delay=lambda: 0.01)
        with closing(PackageRuntime(
            lambda package_id: snapshot, environment_factory=lambda source, runtime: flow.environment,
        )) as runtime:
            result = runtime.call(0, "router", "process_url", {"request": flow.request, "method": method},
                                  url=flow.request.url)
    if capacity == 10:
        assert result.outcome == "deferred" and result.retry_after_seconds > 0
        assert sent == [("GET", "/item")]
    else:
        assert result.outcome == "completed"
        assert sent == [("GET", "/item"), (method, "/item/next.json")]
    with flow.sessions() as db:
        assert db.scalars(select(ApexRateLimitWindow.used_cost)).one() == capacity
        assert db.scalar(select(func.count()).select_from(GetCapture)) == 0
        assert db.scalar(select(func.count()).select_from(PostCapture)) == 0


def test_verification_page_is_evidence_not_a_successful_page(flow):
    snapshot = flow.environment.snapshot
    (snapshot.source / "router.py").write_text("""
from site_package_sdk import DefaultSiteScript

def select(url, function_name, kwargs):
    return DefaultSiteScript().process_url(kwargs["request"])
""")
    flow.environment.reserve_http = apex_quota_reservation(
        PostgresApexThrottle(engine=flow.sessions.kw["bind"], windows=((60, 10),))
    )
    body = gzip.compress(b'<html><title>Verify you are human</title>'
                         b'<div class="h-captcha" data-sitekey="test"></div></html>')

    def respond(request):
        return httpx.Response(200, headers={"Content-Type": "text/html", "Content-Encoding": "gzip"},
                              stream=httpx.ByteStream(body))

    with httpx.Client(transport=httpx.MockTransport(respond)) as raw:
        flow.environment.http = DirectHttpClient(raw)
        with closing(PackageRuntime(
            lambda package_id: snapshot, environment_factory=lambda source, runtime: flow.environment,
        )) as runtime:
            result = runtime.call(0, "router", "process_url", {"request": flow.request}, url=flow.request.url)
    assert (result.outcome, result.error_kind, result.reason_code) == (
        "failed", "permission_denied", "human_verification",
    )
    with flow.sessions() as db:
        state = db.get(GetUrlState, flow.request.url_id)
        assert state.last_fetch_success_at is None
        assert state.last_fetch_error_kind == GetUrlErrorKind.PERMISSION_DENIED
        captured = db.scalars(select(GetCapture)).one()
        assert captured.http_status == 200 and captured.error_kind == GetUrlErrorKind.PERMISSION_DENIED
        assert "hcaptcha" in captured.error_message
        selected = capture_selection(db, capture_kind="get", capture_id=captured.id)
        assert read_selection_bytes(selected, storage=flow.storage) == body


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_redirect_limit_settles_once_without_diagnosis_and_preserves_history_across_restart(flow, method):
    from dataclasses import replace

    from aichiver.crawl.processing import FETCH_FACTS, write_processing_facts

    request = replace(flow.request, method=method, body=b"query" if method == "POST" else b"",
                      content_type="text/plain" if method == "POST" else None)
    snapshot = flow.environment.snapshot
    (snapshot.source / "router.py").write_text('''
from site_package_sdk import DefaultSiteScript
def select(url, function_name, kwargs):
    if function_name == "render":
        return DefaultSiteScript().render(url, kwargs["capture"])
    return DefaultSiteScript().process_url(kwargs["request"])
''')
    throttle = PostgresApexThrottle(engine=flow.sessions.kw["bind"], windows=((60, 100),))
    flow.environment.reserve_http = lambda url, deadline: throttle.reserve(
        extract_apex_domain(url), cost=request_cost_for_url(url), deadline_monotonic=deadline,
    )
    bodies, diagnostics = [], []
    kind, model = ("get", GetCapture) if method == "GET" else ("post", PostCapture)
    # A later failed observation must never relabel this retained success.
    operation, _ = flow.operation(periodic=True)
    with operation as context:
        old = context.archive.store(response(flow, b"previous full entity", method=method))

    def redirect(request):
        bodies.append(gzip.compress(f"redirect hop {len(bodies) + 1}".encode()))
        return httpx.Response(
            301, headers={"Location": "/again", "Content-Encoding": "gzip", "Content-Type": "text/html; charset=UTF-8"},
            stream=httpx.ByteStream(bodies[-1]),
        )

    with httpx.Client(transport=httpx.MockTransport(redirect), follow_redirects=True, max_redirects=2) as raw:
        flow.environment.http = DirectHttpClient(raw)
        for attempt in (1, 2):
            observations = CallObservations()
            with flow.sessions() as db:
                baseline = db.execute(select(*FETCH_FACTS).where(GetUrlState.url_id == request.url_id)).one()
            # A new resident Cell for the second attempt exercises process restart.
            with closing(PackageRuntime(
                lambda package_id: snapshot, environment_factory=lambda source, runtime: flow.environment,
                failure_handler=lambda *args: diagnostics.append(args), startup_timeout=10,
            )) as runtime:
                result = runtime.call(0, "router", "process_url", {"request": request},
                                      url=request.url, observations=observations)
                assert result == ProcessUrlResult.failed("runtime_error", reason_code="too_many_redirects")
                assert observations.failure_count_owned and not observations.host_failure
                assert observations.committed_fetch_observation is None
                assert observations.host_phases == {}  # No page analysis/learning.
                assert (observations.fetch_failure is not None) == (method == "GET")
                with flow.sessions.begin() as db:
                    assert write_processing_facts(
                        db, request, baseline, status="failed", observations=observations,
                        error_kind=GetUrlErrorKind.RUNTIME_ERROR,
                    ) is None
                with flow.sessions() as db:
                    captures = db.scalars(select(model).order_by(model.id)).all()
                    assert len(captures) == attempt + 1
                    assert db.get(model, old.capture.id).error_kind is None
                    assert read_selection_bytes(capture_selection(
                        db, capture_kind=kind, capture_id=old.capture.id,
                    ), storage=flow.storage) == b"previous full entity"
                    failed = [c for c in captures if c.error_kind is not None]
                    assert len(failed) == attempt and len({c.id for c in failed}) == attempt
                    for capture in failed:
                        assert capture.http_status == 301 and capture.error_kind == GetUrlErrorKind.RUNTIME_ERROR
                        assert "maximum allowed redirects" in capture.error_message
                        assert capture.final_url_override == "https://receipt.example/again"
                        selected = capture_selection(db, capture_kind=kind, capture_id=capture.id)
                        assert selected.response_content_encoding == "gzip"
                        assert selected.artifact.id == 0
                        assert read_selection_bytes(selected, storage=flow.storage) == b""
                        if method == "POST":
                            assert flow.storage.get_bytes(selected.request_artifact.id, selected.request_artifact.size_bytes) == b"query"
                    capture_id = failed[-1].id
                    apex = db.get(ApexDomain, request.apex_domain_id)
                    assert apex.failure_count == attempt and apex.success_count == 0
                    assert db.scalar(select(func.count()).select_from(AuthoringWorkflow)) == 0
                    state = db.get(GetUrlState, request.url_id)
                    assert state.processing_completed_count == 0
                    if method == "GET":
                        assert state.last_fetch_attempted_at is not None
                        assert state.last_fetch_success_at is None
                        assert state.last_processing_error_kind == GetUrlErrorKind.RUNTIME_ERROR
                rendered = runtime.call(0, "router", "render", {"capture": CaptureRef(kind, capture_id)}, url=request.url)
                assert rendered.status_code == 502
            assert len(bodies) == attempt * 3 and diagnostics == []
            with flow.sessions() as db:
                assert db.get(ApexDomain, request.apex_domain_id).failure_count == attempt


def test_default_parser_error_preserves_raw_archive_and_prior_stages_through_cell(flow, monkeypatch):
    snapshot = flow.environment.snapshot
    (snapshot.source / "router.py").write_text('''
from site_package_sdk import DefaultSiteScript, db
def select(url, function_name, kwargs):
    db.execute("INSERT INTO receipt_effects VALUES ('before parsing')")
    return DefaultSiteScript().process_url(kwargs["request"])
''')
    def broken_parser(html):
        with flow.sessions() as db:
            assert db.scalar(text("SELECT count(*) FROM get_captures")) == 1
        raise AssertionError("unknown parser defect")

    monkeypatch.setattr("aichiver.crawl.analysis.discovery.parse_html", broken_parser)
    raw = gzip.compress(b'<html><a href="/next">Next</a></html>')
    monkeypatch.setattr(flow.environment.http, "request", lambda request: HttpResult(response(flow, raw)))
    observations = CallObservations()
    diagnostics = []
    with closing(PackageRuntime(
        lambda package_id: snapshot, environment_factory=lambda source, runtime: flow.environment,
        failure_handler=lambda *args: diagnostics.append(args), startup_timeout=10,
    )) as runtime, pytest.raises(HostProcessingError, match="unknown parser defect") as caught:
        runtime.call(0, "router", "process_url", {"request": flow.request},
                     url=flow.request.url, observations=observations)

    assert isinstance(caught.value.__cause__, AssertionError)
    assert not diagnostics and observations.failure_count_owned and observations.host_failure
    assert observations.host_phases["decode"]["wall_seconds"] >= 0
    assert observations.committed_fetch_observation is not None
    from aichiver.crawl.processing import write_processing_facts
    with flow.sessions.begin() as db:
        assert write_processing_facts(
            db, flow.request, None, status="failed", observations=observations,
            error_kind=GetUrlErrorKind.RUNTIME_ERROR,
        ) is None
    with flow.sessions() as db:
        captures = db.scalars(select(GetCapture)).all()
        assert len(captures) == 1 and captures[0].error_kind == GetUrlErrorKind.RUNTIME_ERROR
        selected = capture_selection(db, capture_kind="get", capture_id=captures[0].id)
        assert selected.response_content_encoding == "gzip"
        assert read_selection_bytes(selected, storage=flow.storage) == raw
        apex = db.get(ApexDomain, flow.request.apex_domain_id)
        assert apex.failure_count == 0 and apex.success_count == 0
        state = db.get(GetUrlState, flow.request.url_id)
        assert state.processing_completed_count == 0 and state.last_processing_error_kind == GetUrlErrorKind.RUNTIME_ERROR
        assert db.scalar(text("SELECT count(*) FROM receipt_effects")) == 1


@pytest.mark.parametrize("element", ['a href="/target"', 'img src="/target.png"'])
def test_host_loop_deadline_preserves_capture_without_package_diagnosis(flow, monkeypatch, element):
    from aichiver.crawl.analysis import discovery
    from aichiver.packages.contracts import PackageCallTimedOut

    snapshot = flow.environment.snapshot
    (snapshot.source / "router.py").write_text('''
from site_package_sdk import DefaultSiteScript, db
def select(url, function_name, kwargs):
    if function_name == "can_admit_url":
        return True
    db.execute("INSERT INTO receipt_effects VALUES ('before host')")
    return DefaultSiteScript().process_url(kwargs["request"])
''')
    raw = gzip.compress(f'<html><{element}><{element}></html>'.encode())
    monkeypatch.setattr(flow.environment.http, "request", lambda request: HttpResult(response(flow, raw)))
    loop_name = "_discovered_references"
    original_loop = getattr(discovery, loop_name)
    original_identity = discovery.url_identity
    processed = []

    def expiring_loop(*args, **kwargs):
        cancellation = kwargs["check_cancelled"].__self__

        def expire_after_first(value):
            processed.append(value)
            result = original_identity(value)
            cancellation.deadline = 0  # Expire inside the loop without sleeping.
            return result

        with monkeypatch.context() as scoped:
            scoped.setattr(discovery, "url_identity", expire_after_first)
            return original_loop(*args, **kwargs)

    monkeypatch.setattr(discovery, loop_name, expiring_loop)
    observations, diagnostics = CallObservations(), []
    with closing(PackageRuntime(
        lambda package_id: snapshot, environment_factory=lambda source, runtime: flow.environment,
        failure_handler=lambda *args: diagnostics.append(args), startup_timeout=10,
    )) as runtime, pytest.raises(PackageCallTimedOut) as caught:
        runtime.call(0, "router", "process_url", {"request": flow.request},
                     url=flow.request.url, observations=observations)

    assert caught.value.failure_owner == "host"
    assert len(processed) == 1  # The next item must not consume more host budget.
    assert not diagnostics and observations.host_failure
    assert observations.host_phases["link_references"]["wall_seconds"] >= 0
    assert observations.committed_fetch_observation is not None
    with flow.sessions() as db:
        capture = db.scalar(select(GetCapture))
        assert db.scalar(select(func.count()).select_from(GetCapture)) == 1
        assert capture.error_kind == GetUrlErrorKind.TIMEOUT
        assert read_selection_bytes(
            capture_selection(db, capture_kind="get", capture_id=capture.id), storage=flow.storage,
        ) == raw
        apex = db.get(ApexDomain, flow.request.apex_domain_id)
        assert apex.failure_count == 0 and apex.success_count == 0
        assert db.scalar(text("SELECT count(*) FROM receipt_effects")) == 1
        assert db.scalar(text("SELECT count(*) FROM get_urls")) == 1


@pytest.mark.parametrize("archive_mode", ["none", "new", "reuse"])
def test_execution_timeout_preserves_this_attempt_and_counts_once(flow, archive_mode):
    from aichiver.packages.contracts import PackageCallTimedOut
    raw = b"raw timeout response"
    previous_id = None
    if archive_mode == "reuse":
        operation, _ = flow.operation()
        with operation as context:
            previous_id = context.archive.store(response(flow, raw)).capture.id
    snapshot = flow.environment.snapshot
    (snapshot.source / "router.py").write_text('''
import time
from site_package_sdk import archive, FetchedResponse

def select(url, function_name, kwargs):
    if function_name == "warm":
        return True
    request = kwargs["request"]
    if kwargs["archive_mode"] != "none":
        archive.store(FetchedResponse(request.url, "GET", None, None,
            b"raw timeout response", 200, "text/html", "https://receipt.example/final",
            content_encoding="gzip"), if_changed=True)
    time.sleep(10)
''')
    observations = CallObservations()
    diagnostics = []
    with closing(PackageRuntime(
        lambda package_id: snapshot, environment_factory=lambda source, runtime: flow.environment,
        failure_handler=lambda *args: diagnostics.append(args), startup_timeout=10,
    )) as runtime:
        assert runtime.call(0, "router", "warm", {})
        with pytest.raises(PackageCallTimedOut):
            runtime.call(0, "router", "process_url", {"request": flow.request, "archive_mode": archive_mode},
                         url=flow.request.url, timeout=0.5, observations=observations)
    assert observations.started and observations.failure_count_owned
    assert not diagnostics  # Timeout diagnostics are persisted separately from script repairs.
    with flow.sessions() as db:
        captures = db.scalars(select(GetCapture).order_by(GetCapture.id)).all()
        assert len(captures) == (2 if previous_id is not None else 1)
        failed = captures[-1]
        assert failed.error_kind == GetUrlErrorKind.TIMEOUT
        if previous_id is not None:
            assert captures[0].id == previous_id and captures[0].error_kind is None
        if archive_mode == "none":
            assert failed.artifact_id is None
        else:
            assert read_selection_bytes(capture_selection(db, capture_kind="get", capture_id=failed.id),
                                        storage=flow.storage) == raw
        assert db.get(ApexDomain, flow.request.apex_domain_id).failure_count == 1
