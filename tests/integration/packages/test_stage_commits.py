"""Durability boundaries through the same SDK dispatch used by live Cells."""
from contextlib import closing
from dataclasses import replace

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import ProgrammingError

from site_package_sdk import FetchRequest, ProcessUrlRequest, ProcessUrlResult, UrlCandidate
from aichiver.archive.replay.capture_lookup import capture_selection, read_selection_bytes
from aichiver.artifact_locator import unpack_artifact_id
from aichiver.db.models import ApexDomain, Artifact, ArtifactFile, FullDomain, GetCapture, GetUrl, AuthoringWorkflow, PostCapture, SiteAccount
from aichiver.packages.cell import RunCancellation
from aichiver.packages.contracts import (
    CallObservations, HostProcessingError, Invocation, PackageCallCancelled,
    PackageCallFailed, PackageContractError,
)
from aichiver.packages.rpc import RunScope
from aichiver.packages.runtime import PackageRuntime
from tests.integration.packages.test_failure_receipts import flow as flow, response


def sdk(context):
    scope = RunScope(context, context.cancellation)
    return lambda method, *args, **kwargs: scope.call(method, args, kwargs)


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
    operation, observations = flow.operation(validation=True)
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


def test_resolve_apex_keeps_only_neutral_identity_after_validation_rollback(flow):
    operation, _ = flow.operation(validation=True)
    with operation as context:
        call = sdk(context)
        call("db.execute", "INSERT INTO receipt_effects VALUES ('validation')")
        apex_id = call("urls.resolve_apex", "https://WWW.Example.NET:8443/login?q=1")
        assert type(apex_id) is int
        assert call("urls.resolve_apex", "https://cdn.example.net/image.jpg") == apex_id
        call("auth.set_credentials", apex_id, username="candidate", password="not-committed")
        assert call("auth.get_credentials", apex_id)["username"] == "candidate"
        with flow.sessions() as db:
            apex = db.get(ApexDomain, apex_id)
            assert apex.apex_hostname == "example.net"
            assert apex.site_ai_package_id == 0
            assert db.scalar(text("SELECT count(*) FROM receipt_effects")) == 0
            assert db.get(SiteAccount, (apex_id, 0)) is None
    with flow.sessions() as db:
        assert db.get(ApexDomain, apex_id).apex_hostname == "example.net"
        assert db.get(SiteAccount, (apex_id, 0)) is None
        assert db.scalar(text("SELECT count(*) FROM receipt_effects")) == 0
        assert db.scalar(select(func.count()).select_from(FullDomain).where(FullDomain.apex_domain_id == apex_id)) == 0
        assert db.scalar(select(func.count()).select_from(GetUrl)) == 1
        assert db.scalar(select(func.count()).select_from(AuthoringWorkflow)) == 0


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


def test_repeated_lineage_read_cannot_bypass_the_sql_only_business_boundary(flow):
    snapshot = flow.environment.snapshot
    (snapshot.source / "router.py").write_text("def select(url, function_name, kwargs): return True\n")
    (snapshot.source / "frontend.py").write_text('''
from site_package_sdk import db, learning

def read():
    learning.status_lineage()
    with db.transaction():
        learning.status_lineage()
''')
    with closing(PackageRuntime(
        lambda package_id: snapshot, environment_factory=lambda source, runtime: flow.environment,
        startup_timeout=10,
    )) as runtime, pytest.raises(PackageContractError, match="SQL-only"):
        runtime.call(0, "frontend", "read", {})


def test_prepare_rejects_an_unfinished_business_block_before_host_activation(flow):
    snapshot = flow.environment.snapshot
    (snapshot.source / "router.py").write_text("def select(url, function_name, kwargs): return True\n")
    (snapshot.source / "lifecycle.py").write_text('''
from site_package_sdk import db, expose

def prepare():
    expose("db.begin")()
    db.execute("INSERT INTO receipt_effects VALUES ('unfinished')")
''')
    activated = []
    with closing(PackageRuntime(
        lambda package_id: snapshot, environment_factory=lambda source, runtime: flow.environment,
        startup_timeout=10,
    )) as runtime, pytest.raises(RuntimeError, match="transaction"):
        runtime.prepare(snapshot, before_commit=lambda session: activated.append(session))
    assert activated == []
    with flow.sessions() as db:
        assert db.scalar(text("SELECT count(*) FROM receipt_effects")) == 0


@pytest.mark.parametrize("fail", [False, True])
def test_lifecycle_business_blocks_never_commit_before_validation_or_activation(flow, fail):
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
    def activate(session):
        assert session.scalar(text("SELECT count(*) FROM receipt_effects")) == 1
        session.execute(text("INSERT INTO receipt_effects VALUES ('activated')"))
        if fail:
            raise RuntimeError("activation failed")
    with closing(PackageRuntime(
        lambda package_id: snapshot, environment_factory=lambda source, runtime: flow.environment,
        startup_timeout=10,
    )) as runtime:
        runtime.validate(snapshot)
        with flow.sessions() as db:
            assert db.scalar(text("SELECT count(*) FROM receipt_effects")) == 0
        if fail:
            with pytest.raises(RuntimeError, match="activation failed"):
                runtime.prepare(snapshot, before_commit=activate)
        else:
            runtime.prepare(snapshot, before_commit=activate)
    with flow.sessions() as db:
        assert db.scalars(text("SELECT value FROM receipt_effects ORDER BY value")).all() == (
            [] if fail else ["activated", "prepare"]
        )


def test_artifact_sdk_stage_survives_later_failure_and_verifies_reads(flow):
    snapshot = flow.environment.snapshot
    (snapshot.source / "router.py").write_text("def select(url, function_name, kwargs): return True\n")
    (snapshot.source / "frontend.py").write_text('''
from site_package_sdk import archive, db

def action(data):
    artifact_id = archive.store_artifact(data)
    with db.transaction():
        db.execute("INSERT INTO receipt_effects VALUES (:value)", {"value": str(artifact_id)})
        raise RuntimeError("after artifact stage")

def read(artifact_id):
    return archive.read_artifact(artifact_id)
''')
    body = b"durable artifact-only bytes"
    with closing(PackageRuntime(
        lambda package_id: snapshot, environment_factory=lambda source, runtime: flow.environment,
        startup_timeout=10,
    )) as runtime:
        with pytest.raises(PackageCallFailed, match="after artifact stage"):
            runtime.call(0, "frontend", "action", {"data": body})
        with flow.sessions() as db:
            artifact = db.scalars(select(Artifact).where(Artifact.id != 0)).one()
            artifact_id = artifact.id
            assert artifact.size_bytes == len(body)
            assert db.get(ArtifactFile, 0).written_bytes == 1 + len(body)
            assert db.scalar(text("SELECT count(*) FROM receipt_effects")) == 0
            assert db.scalar(select(func.count()).select_from(GetCapture)) == 0
            assert db.scalar(select(func.count()).select_from(PostCapture)) == 0
        assert runtime.call(0, "frontend", "read", {"artifact_id": artifact_id}) == body

        file_id, offset = unpack_artifact_id(artifact_id)
        with flow.storage.path(file_id).open("r+b") as packfile:
            packfile.seek(offset)
            assert packfile.read(1) == body[:1]
            packfile.seek(offset)
            packfile.write(b"!")
        with pytest.raises(PackageCallFailed, match="payload digest is invalid"):
            runtime.call(0, "frontend", "read", {"artifact_id": artifact_id})
    with flow.sessions() as db:
        assert db.get(Artifact, artifact_id) is not None
        assert db.scalar(select(func.count()).select_from(GetCapture)) == 0
        assert db.scalar(select(func.count()).select_from(PostCapture)) == 0


@pytest.mark.parametrize("fail", [False, True])
def test_artifact_sdk_lifecycle_stages_share_validation_and_activation_transaction(flow, fail):
    snapshot = flow.environment.snapshot
    (snapshot.source / "router.py").write_text("def select(url, function_name, kwargs): return True\n")
    (snapshot.source / "lifecycle.py").write_text('''
from site_package_sdk import archive, db

def prepare():
    artifact_id = archive.store_artifact(b"prepare artifact")
    with db.transaction():
        db.execute("INSERT INTO receipt_effects VALUES (:value)", {"value": str(artifact_id)})

def trial():
    artifact_id = int(db.scalar("SELECT value FROM receipt_effects"))
    assert archive.read_artifact(artifact_id) == b"prepare artifact"
    trial_artifact_id = archive.store_artifact(b"trial artifact")
    assert archive.read_artifact(trial_artifact_id) == b"trial artifact"
''')
    activated = []

    def activate(session):
        artifact_id = int(session.scalar(text("SELECT value FROM receipt_effects")))
        assert session.get(Artifact, artifact_id).size_bytes == len(b"prepare artifact")
        with flow.sessions() as db:
            assert db.scalar(select(func.count()).select_from(Artifact)) == 1
            assert db.get(ArtifactFile, 0).written_bytes == 1
            assert db.scalar(text("SELECT count(*) FROM receipt_effects")) == 0
        activated.append(artifact_id)
        if fail:
            raise RuntimeError("artifact activation failed")

    with closing(PackageRuntime(
        lambda package_id: snapshot, environment_factory=lambda source, runtime: flow.environment,
        startup_timeout=10,
    )) as runtime:
        report = runtime.validate(snapshot)
        assert report.sdk_calls["archive.store_artifact"] == 2
        assert report.sdk_calls["archive.read_artifact"] == 2
        with flow.sessions() as db:
            assert db.scalar(select(func.count()).select_from(Artifact)) == 1
            assert db.get(ArtifactFile, 0).written_bytes == 1
            assert db.scalar(text("SELECT count(*) FROM receipt_effects")) == 0
        if fail:
            with pytest.raises(HostProcessingError, match="artifact activation failed"):
                runtime.prepare(snapshot, before_commit=activate)
        else:
            runtime.prepare(snapshot, before_commit=activate)
    assert len(activated) == 1
    with flow.sessions() as db:
        assert db.scalar(select(func.count()).select_from(Artifact)) == (1 if fail else 2)
        assert db.get(ArtifactFile, 0).written_bytes == (1 if fail else 1 + len(b"prepare artifact"))
        assert db.scalars(text("SELECT value FROM receipt_effects")).all() == ([] if fail else [str(activated[0])])
        assert db.scalar(select(func.count()).select_from(GetCapture)) == 0
        assert db.scalar(select(func.count()).select_from(PostCapture)) == 0
        if not fail:
            artifact = db.get(Artifact, activated[0])
            assert flow.storage.get_bytes(artifact.id, artifact.size_bytes) == b"prepare artifact"


@pytest.mark.parametrize("fail", [False, True])
def test_artifact_sdk_admission_batch_commits_or_rolls_back_as_one_transaction(flow, fail):
    snapshot = flow.environment.snapshot
    (snapshot.source / "router.py").write_text('''
from site_package_sdk import archive, db

def select(url, function_name, kwargs):
    assert function_name == "can_admit_url"
    artifact_id = archive.store_artifact(url.encode())
    assert archive.read_artifact(artifact_id) == url.encode()
    with db.transaction():
        db.execute("INSERT INTO receipt_effects VALUES (:value)", {"value": url})
    if url.endswith("/fail"):
        raise RuntimeError("admission failed after artifact stages")
    return True
''')
    urls = ["https://receipt.example/first", "https://receipt.example/fail" if fail else "https://receipt.example/second"]
    with closing(PackageRuntime(
        lambda package_id: snapshot, environment_factory=lambda source, runtime: flow.environment,
        startup_timeout=10,
    )) as runtime:
        if fail:
            with pytest.raises(PackageCallFailed, match="admission failed after artifact stages"):
                runtime.call(0, "admission", "can_admit_url", {"urls": urls})
        else:
            assert runtime.call(0, "admission", "can_admit_url", {"urls": urls}) == [True, True]
    with flow.sessions() as db:
        artifacts = db.scalars(select(Artifact).where(Artifact.id != 0)).all()
        assert len(artifacts) == (0 if fail else 2)
        assert {flow.storage.get_bytes(artifact.id, artifact.size_bytes) for artifact in artifacts} == (
            set() if fail else {url.encode() for url in urls}
        )
        assert db.get(ArtifactFile, 0).written_bytes == (1 if fail else 1 + sum(len(url.encode()) for url in urls))
        assert db.scalars(text("SELECT value FROM receipt_effects ORDER BY value")).all() == ([] if fail else urls)
        assert db.scalar(select(func.count()).select_from(GetCapture)) == 0
        assert db.scalar(select(func.count()).select_from(PostCapture)) == 0
