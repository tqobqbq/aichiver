"""Durability boundaries through the same SDK dispatch used by live Cells."""
from contextlib import closing
from dataclasses import replace

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import ProgrammingError

from site_package_sdk import FetchRequest, ProcessUrlRequest, ProcessUrlResult, UrlCandidate
from aichiver.archive.replay.capture_lookup import capture_selection, read_selection_bytes
from aichiver.db.models import ApexDomain, Artifact, GetCapture, GetUrl, PostCapture
from aichiver.packages.cell import RunCancellation
from aichiver.packages.contracts import CallObservations, Invocation, PackageCallCancelled, PackageCallFailed, PackageContractError
from aichiver.packages.rpc import RunScope
from aichiver.packages.runtime import PackageRuntime
from tests.integration.packages.test_failure_receipts import flow, response


def sdk(context):
    scope = RunScope(1, context, context.cancellation)
    return lambda method, *args, **kwargs: scope.call(method, args, kwargs, 1)


@pytest.mark.parametrize("same_apex", [False, True])
def test_child_failure_never_discards_committed_parent_or_owns_its_count(flow, same_apex):
    parent = response(flow, b"parent response already received")
    url = "https://receipt.example/child" if same_apex else "https://dependency.example/asset"
    child = replace(parent, requested_url=url, final_url=url, body=b"child bad payload")
    operation, observations = flow.operation()
    with pytest.raises(AssertionError, match="child parser"):
        with operation as context:
            call = sdk(context)
            saved = call("archive.store", parent)
            with flow.sessions() as db:
                assert db.get(GetCapture, saved.capture.id) is not None
            call("archive.stage_failure", FetchRequest(url), error_kind="runtime_error", response=child)
            assert not observations.failure_count_owned
            with flow.sessions() as db:
                assert db.scalar(select(func.count()).select_from(GetCapture)) == 2
            call("db.begin")
            call("db.execute", "INSERT INTO receipt_effects VALUES ('unfinished business')")
            raise AssertionError("child parser defect after parent archive")
    with flow.sessions() as db:
        captures = db.scalars(select(GetCapture)).all()
        assert len(captures) == 2
        assert db.get(GetCapture, saved.capture.id).error_kind.value == "runtime_error"
        bodies = {read_selection_bytes(capture_selection(db, capture_kind="get", capture_id=c.id), storage=flow.storage) for c in captures}
        assert bodies == {parent.body, child.body}
        counts = dict(db.execute(select(ApexDomain.apex_hostname, ApexDomain.failure_count)).all())
        assert counts == ({"receipt.example": 2} if same_apex else {"receipt.example": 1, "dependency.example": 1})
        assert db.scalar(text("SELECT count(*) FROM receipt_effects")) == 0
    assert observations.failure_count_owned


def test_completed_business_stage_survives_later_stage_rollback(flow):
    operation, _ = flow.operation(periodic=True)
    with pytest.raises(RuntimeError, match="later stage"):
        with operation as context:
            call = sdk(context)
            call("db.begin")
            call("db.execute", "INSERT INTO receipt_effects VALUES ('completed stage')")
            call("db.execute", "INSERT INTO receipt_effects VALUES ('same atomic stage')")
            call("db.commit")
            call("db.begin")
            call("db.execute", "INSERT INTO receipt_effects VALUES ('unfinished')")
            raise RuntimeError("later stage")
    with flow.sessions() as db:
        assert db.scalars(text("SELECT value FROM receipt_effects ORDER BY value")).all() == ["completed stage", "same atomic stage"]


def test_sql_failure_can_rollback_its_stage_and_continue_without_losing_archive(flow):
    operation, _ = flow.operation(periodic=True)
    with operation as context:
        call = sdk(context)
        saved = call("archive.store", response(flow, b"retained"))
        call("db.begin")
        call("db.execute", "INSERT INTO receipt_effects VALUES ('unfinished')")
        with pytest.raises(ProgrammingError):
            call("db.execute", "SELECT nonexistent_column FROM receipt_effects")
        call("db.rollback")
        call("db.execute", "INSERT INTO receipt_effects VALUES ('recovered')")
    with flow.sessions() as db:
        assert db.scalars(text("SELECT value FROM receipt_effects")).all() == ["recovered"]
        assert db.get(GetCapture, saved.capture.id) is not None


def test_archive_never_silently_commits_an_open_business_stage(flow):
    operation, _ = flow.operation(periodic=True)
    with operation as context:
        call = sdk(context)
        call("db.begin")
        call("db.execute", "INSERT INTO receipt_effects VALUES ('unfinished')")
        with pytest.raises(PackageContractError, match="SQL-only"):
            call("archive.store", response(flow))
        call("db.rollback")
    with flow.sessions() as db:
        assert db.scalar(text("SELECT count(*) FROM receipt_effects")) == 0
        assert db.scalar(select(func.count()).select_from(GetCapture)) == 0


def test_validation_discards_even_completed_sdk_and_business_stages(flow):
    operation, observations = flow.operation(commit=False)
    with operation as context:
        call = sdk(context)
        call("archive.store", response(flow, b"validation"))
        call("db.begin")
        call("db.execute", "INSERT INTO receipt_effects VALUES ('validation')")
        call("db.commit")
        call("archive.stage_failure", FetchRequest(flow.request.url), error_kind="timeout")
    with flow.sessions() as db:
        assert db.scalar(text("SELECT count(*) FROM receipt_effects")) == 0
        assert db.scalar(select(func.count()).select_from(GetCapture)) == 0
        assert db.scalar(select(func.count()).select_from(Artifact)) == 1
        assert db.get(ApexDomain, flow.request.apex_domain_id).failure_count == 0
    assert not observations.failure_count_owned


def test_later_cancellation_keeps_archive_but_rolls_back_current_business_stage(flow):
    operation, observations = flow.operation()
    with pytest.raises(PackageCallCancelled):
        with operation as context:
            call = sdk(context)
            saved = call("archive.store", response(flow, b"before cancel"))
            call("db.begin")
            call("db.execute", "INSERT INTO receipt_effects VALUES ('unfinished')")
            context.cancellation.stop(PackageCallCancelled("stop after archive"))
            call("db.commit")
    with flow.sessions() as db:
        assert db.get(GetCapture, saved.capture.id).error_kind is None
        assert db.scalar(text("SELECT count(*) FROM receipt_effects")) == 0
        assert db.get(ApexDomain, flow.request.apex_domain_id).failure_count == 0
    assert not observations.failure_count_owned


def test_failed_new_attempt_does_not_modify_reused_historical_capture(flow):
    original = response(flow, b"same body")
    with flow.operation()[0] as context:
        prior = sdk(context)("archive.store", original)
    operation, observations = flow.operation()
    with pytest.raises(RuntimeError, match="later failure"):
        with operation as context:
            reused = sdk(context)("archive.store", response(flow, b"same body"), if_changed=True)
            assert reused.capture == prior.capture and not reused.created
            raise RuntimeError("later failure")
    with flow.sessions() as db:
        captures = db.scalars(select(GetCapture).order_by(GetCapture.id)).all()
        assert len(captures) == 2
        assert db.get(GetCapture, prior.capture.id).error_kind is None
        assert sum(c.error_kind is not None for c in captures) == 1
        assert len({c.artifact_id for c in captures}) == 1
        assert db.get(ApexDomain, flow.request.apex_domain_id).failure_count == 1


def test_post_response_and_request_survive_later_failure_with_one_capture(flow):
    request = ProcessUrlRequest(flow.request.url, method="POST", body=b"query", content_type="text/plain",
                                url_id=flow.request.url_id, apex_domain_id=flow.request.apex_domain_id,
                                apex_hostname=flow.request.apex_hostname)
    observations = CallObservations()
    with pytest.raises(RuntimeError, match="POST processing"):
        with flow.environment.operation(Invocation(0, "router", "process_url", {"request": request}),
                                        RunCancellation(), lambda urls: [True] * len(urls), observations) as context:
            saved = sdk(context)("archive.store", response(flow, b"raw POST result", method="POST"))
            raise RuntimeError("POST processing")
    with flow.sessions() as db:
        assert db.scalar(select(func.count()).select_from(PostCapture)) == 1
        selection = capture_selection(db, capture_kind="post", capture_id=saved.capture.id)
        assert selection.capture.error_kind.value == "runtime_error"
        assert read_selection_bytes(selection, storage=flow.storage) == b"raw POST result"
        assert flow.storage.get_bytes(selection.request_artifact.id, selection.request_artifact.size_bytes) == b"query"
        assert db.get(ApexDomain, flow.request.apex_domain_id).failure_count == 1


def test_handled_child_failure_and_deferred_root_keep_parent_successful(flow):
    operation, observations = flow.operation()
    with operation as context:
        call = sdk(context)
        saved = call("archive.store", response(flow))
        call("archive.stage_failure", FetchRequest("https://dependency.example/missing"), error_kind="timeout")
        flow.environment.after_call(ProcessUrlResult.deferred("dependency_pending", retry_after_seconds=1))
    with flow.sessions() as db:
        assert db.get(GetCapture, saved.capture.id).error_kind is None
        assert db.get(ApexDomain, flow.request.apex_domain_id).failure_count == 0
        assert db.scalar(select(ApexDomain.failure_count).where(ApexDomain.apex_hostname == "dependency.example")) == 1
    assert not observations.failure_count_owned


def test_root_receipt_is_not_counted_again_after_child_and_later_exception(flow):
    operation, _ = flow.operation()
    with pytest.raises(RuntimeError, match="after receipts"):
        with operation as context:
            call = sdk(context)
            raw = response(flow)
            saved = call("archive.store", raw)
            call("archive.stage_failure", FetchRequest(flow.request.url), error_kind="content_decoding_error", response=raw)
            call("archive.stage_failure", FetchRequest("https://dependency.example/one"), error_kind="timeout")
            raise RuntimeError("after receipts")
    with flow.sessions() as db:
        assert db.scalar(select(func.count()).select_from(GetCapture)) == 2
        assert db.get(GetCapture, saved.capture.id).error_kind.value == "content_decoding_error"
        assert dict(db.execute(select(ApexDomain.apex_hostname, ApexDomain.failure_count)).all()) == {
            "receipt.example": 1, "dependency.example": 1,
        }


def test_prior_root_failure_does_not_suppress_a_later_root_attempt(flow):
    operation, _ = flow.operation()
    with pytest.raises(RuntimeError, match="second attempt"):
        with operation as context:
            call = sdk(context)
            call("archive.stage_failure", FetchRequest(flow.request.url), error_kind="timeout")
            saved = call("archive.store", response(flow, b"second attempt received"))
            raise RuntimeError("second attempt parser")
    with flow.sessions() as db:
        assert db.scalar(select(func.count()).select_from(GetCapture)) == 2
        assert db.get(GetCapture, saved.capture.id).error_kind.value == "runtime_error"
        assert db.get(ApexDomain, flow.request.apex_domain_id).failure_count == 2


def test_committed_discovered_urls_survive_later_failure(flow):
    operation, _ = flow.operation()
    with pytest.raises(RuntimeError, match="after discovery"):
        with operation as context:
            call = sdk(context)
            call("archive.store", response(flow))
            submitted = call("urls.submit", UrlCandidate("https://receipt.example/discovered"))
            raise RuntimeError("after discovery")
    with flow.sessions() as db:
        assert db.get(GetUrl, submitted.url_id) is not None


def test_sdk_transaction_context_rolls_back_only_failed_business_block_through_cell(flow):
    snapshot = flow.environment.snapshot
    (snapshot.source / "router.py").write_text('''
from site_package_sdk import FetchedResponse, archive, db

def select(url, function_name, kwargs):
    archive.store(FetchedResponse(
        requested_url=url, request_method="GET", request_body=None, request_content_type=None,
        body=b"cell original", status_code=200, content_type="text/plain", final_url=url,
    ))
    with db.transaction():
        db.execute("INSERT INTO receipt_effects VALUES ('entity')")
        db.execute("INSERT INTO receipt_effects VALUES ('progress')")
    try:
        with db.transaction():
            db.execute("INSERT INTO receipt_effects VALUES ('unfinished')")
            raise ValueError("business stage fails")
    except ValueError:
        assert db.scalar("SELECT count(*) FROM receipt_effects") == 2
    raise AssertionError("later cell error")
''')
    with closing(PackageRuntime(
        lambda package_id: snapshot, environment_factory=lambda source, runtime: flow.environment,
        startup_timeout=10,
    )) as runtime, pytest.raises(PackageCallFailed, match="later cell error"):
        runtime.call(0, "router", "process_url", {"request": flow.request}, url=flow.request.url)
    with flow.sessions() as db:
        assert db.scalars(text("SELECT value FROM receipt_effects ORDER BY value")).all() == ["entity", "progress"]
        assert db.scalar(select(func.count()).select_from(GetCapture)) == 1
        assert db.get(ApexDomain, flow.request.apex_domain_id).failure_count == 1


@pytest.mark.parametrize("fail", [False, True])
def test_lifecycle_business_blocks_never_commit_before_validation_or_activation(flow, monkeypatch, fail):
    snapshot = flow.environment.snapshot
    (snapshot.source / "router.py").write_text("def select(url, function_name, kwargs):\n    return True\n")
    (snapshot.source / "lifecycle.py").write_text('''
from site_package_sdk import db

def prepare():
    with db.transaction():
        db.execute("INSERT INTO receipt_effects VALUES ('prepare')")

def trial():
    assert db.scalar("SELECT count(*) FROM receipt_effects") == 1
    with db.transaction():
        db.execute("INSERT INTO receipt_effects VALUES ('trial')")
''')
    def activate(session, source, intent):
        assert session.scalar(text("SELECT count(*) FROM receipt_effects")) == 1
        session.execute(text("INSERT INTO receipt_effects VALUES ('activated')"))
        if fail:
            raise RuntimeError("activation failed")
    monkeypatch.setattr("aichiver.packages.environment._activate", activate)
    with closing(PackageRuntime(
        lambda package_id: snapshot, environment_factory=lambda source, runtime: flow.environment,
        startup_timeout=10,
    )) as runtime:
        runtime.validate(snapshot)
        with flow.sessions() as db:
            assert db.scalar(text("SELECT count(*) FROM receipt_effects")) == 0
        if fail:
            with pytest.raises(RuntimeError, match="activation failed"):
                runtime.prepare(snapshot, activation={"fail": fail})
        else:
            runtime.prepare(snapshot, activation={"fail": fail})
    with flow.sessions() as db:
        assert db.scalars(text("SELECT value FROM receipt_effects ORDER BY value")).all() == (
            [] if fail else ["activated", "prepare"]
        )
