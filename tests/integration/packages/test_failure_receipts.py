from __future__ import annotations

from contextlib import closing
import gzip
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import func, select, text

from site_package_sdk import FetchRequest, FetchedResponse, ProcessUrlRequest, ProcessUrlResult
from aichiver.api.archive.history import _history_item
from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.archive.replay.capture_lookup import capture_selection, read_selection_bytes
from aichiver.archive.replay.capture_lookup.models import ReplayStorageError
from aichiver.artifact_identity import artifact_content_key
from aichiver.db.enums import GetUrlErrorKind
from aichiver.db.models import ApexDomain, Artifact, ArtifactFile, GetCapture, PostCapture, SiteAiPackage
from aichiver.db.url_persistence import get_or_create_url
from aichiver.infra.browser import DirectBrowserClient
from aichiver.infra.http import DirectHttpClient
from aichiver.packages.cell import RunCancellation
from aichiver.packages.contracts import (
    CallObservations, Invocation, PackageCallFailed, PackageContractError, PackageSettlementFailed,
)
from aichiver.packages.environment import ProductionRunEnvironment
from aichiver.packages.layout import PackageLayout
from aichiver.packages.runtime import PackageRuntime
from aichiver.packages.source.contracts import RuntimeSnapshot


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
        page_rewards=lambda db, ids: (None,) * len(ids),
    )

    def operation(*, commit=True, periodic=False):
        invocation = Invocation(0, "periodic" if periodic else "router", "refresh" if periodic else "process_url",
                                {"apex_id": request.apex_domain_id} if periodic else {"request": request},
                                url=None if periodic else request.url, commit=commit)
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
    operation, observations = flow.operation(commit=False)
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
    monkeypatch.setattr(flow.environment.http, "get", lambda *args, **kwargs: response(flow, raw))
    observations = CallObservations()
    diagnostics = []
    with closing(PackageRuntime(
        lambda package_id: snapshot, environment_factory=lambda source, runtime: flow.environment,
        failure_handler=lambda *args: diagnostics.append(args), startup_timeout=10,
    )) as runtime, pytest.raises(AssertionError, match="unknown parser defect"):
        runtime.call(0, "router", "process_url", {"request": flow.request},
                     url=flow.request.url, observations=observations)

    assert len(diagnostics) == 1 and observations.failure_count_owned
    assert observations.committed_fetch_success is not None
    with flow.sessions() as db:
        captures = db.scalars(select(GetCapture)).all()
        assert len(captures) == 1 and captures[0].error_kind == GetUrlErrorKind.RUNTIME_ERROR
        selected = capture_selection(db, capture_kind="get", capture_id=captures[0].id)
        assert selected.response_content_encoding == "gzip"
        assert read_selection_bytes(selected, storage=flow.storage) == raw
        apex = db.get(ApexDomain, flow.request.apex_domain_id)
        assert apex.failure_count == 1 and apex.success_count == 0
        assert db.scalar(text("SELECT count(*) FROM receipt_effects")) == 1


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
    assert len(diagnostics) == 1
    with flow.sessions() as db:
        captures = db.scalars(select(GetCapture).order_by(GetCapture.id)).all()
        assert len(captures) == (2 if previous_id is not None else 1)
        failed = captures[-1]
        assert failed.error_kind == GetUrlErrorKind.RUNTIME_ERROR
        if previous_id is not None:
            assert captures[0].id == previous_id and captures[0].error_kind is None
        if archive_mode == "none":
            assert failed.artifact_id is None
        else:
            assert read_selection_bytes(capture_selection(db, capture_kind="get", capture_id=failed.id),
                                        storage=flow.storage) == raw
        assert db.get(ApexDomain, flow.request.apex_domain_id).failure_count == 1
