from __future__ import annotations

from dataclasses import FrozenInstanceError
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import xxhash
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker

import webarchiver.application.archive_service as archive_service_module
import webarchiver.script_runtime.context as context_module
import webarchiver.storage.factory as storage_factory
import webarchiver.storage.shared as shared_storage
from scripts.system.baseline_script_base import BaselineCrawlerScript
from scripts.system.script_base import ScriptBase
from webarchiver.application.script_execution import ScriptExecutionService
from webarchiver.application.script_execution_types import ScriptExecutionResult
from webarchiver.capture.base import CaptureResult
from webarchiver.capture.persistence import (
    CaptureIdentityMismatchError,
    CapturePersistenceError,
    CapturePersistenceIdentity,
    capture_is_persisted,
    capture_persistence_identity,
    first_changed_capture_identity,
    first_unpersisted_capture_identity,
    lock_captures,
)
from webarchiver.db.enums import CaptureStatus
from webarchiver.db.models import (
    ApexDomain,
    Artifact,
    ArtifactFile,
    ContentTypeCode,
    FullDomain,
    GetCapture,
    GetUrl,
    PostCapture,
    PostUrl,
    RequestBody,
    SchemeCode,
)
from webarchiver.db.session import Base
from webarchiver.script_runtime.binding import (
    CapturePersistenceUnitOfWork,
    CaptureSettlementReceipt,
    PLATFORM_STORE_RECEIPT,
    RecordedCapture,
    ScriptRuntime,
    StoredArtifactTrace,
    bind_runtime,
    capture_artifact_persistence_identities,
    commit_runtime_unit_of_work,
    current_runtime,
    verify_capture_settlement_relationships,
)
from webarchiver.script_runtime.context import ScriptContext
from webarchiver.storage.local_backend import LocalArtifactStorage
from webarchiver.worker.contracts import WorkerResult


@pytest.fixture()
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True, expire_on_commit=False)()
    yield session
    session.close()
    engine.dispose()


def _artifact(db, data: bytes, *, content_hash: str | None = None) -> Artifact:
    artifact_file = ArtifactFile(written_bytes=len(data))
    db.add(artifact_file)
    db.flush()
    row = Artifact(
        file_id=artifact_file.id,
        offset=0,
        size_bytes=len(data),
        content_hash=content_hash or xxhash.xxh3_128_hexdigest(data),
    )
    db.add(row)
    db.flush()
    return row


def _url_identity(db, *, method: str = "get") -> tuple[GetUrl | PostUrl, ContentTypeCode | None]:
    scheme = db.query(SchemeCode).filter_by(name="https").one_or_none()
    apex = db.query(ApexDomain).filter_by(apex_hostname="example.com").one_or_none()
    if scheme is None:
        scheme = SchemeCode(name="https")
        db.add(scheme)
    if apex is None:
        apex = ApexDomain(apex_hostname="example.com")
        db.add(apex)
    db.flush()
    domain = db.query(FullDomain).filter_by(apex_domain_id=apex.id).one_or_none()
    if domain is None:
        domain = FullDomain(apex_domain_id=apex.id)
        db.add(domain)
        db.flush()
    sequence = db.query(GetUrl if method == "get" else PostUrl).count() + 1
    if method == "get":
        row = GetUrl(
            full_domain_id=domain.id,
            scheme_code=scheme.id,
            path=f"/item/{sequence}?view=full",
            original_url=f"https://example.com/item/{sequence}?view=full",
        )
        request_type = None
    else:
        request_type = (
            db.query(ContentTypeCode).filter_by(name="application/json").one_or_none()
        )
        if request_type is None:
            request_type = ContentTypeCode(name="application/json")
            db.add(request_type)
            db.flush()
        row = PostUrl(
            full_domain_id=domain.id,
            scheme_code=scheme.id,
            path=f"/api/items/{sequence}",
            original_url=f"https://example.com/api/items/{sequence}",
            request_content_type_code=request_type.id,
        )
    db.add(row)
    db.flush()
    return row, request_type


def _get_bundle(
    db,
    *,
    status: CaptureStatus = CaptureStatus.COMPLETED,
    response: bool = True,
) -> tuple[GetCapture, GetUrl, Artifact | None, ContentTypeCode | None]:
    url, _ = _url_identity(db)
    artifact = _artifact(db, f"response:{url.id}".encode()) if response else None
    content_type = (
        db.query(ContentTypeCode).filter_by(name="text/html").one_or_none()
        if response
        else None
    )
    if response and content_type is None:
        content_type = ContentTypeCode(name="text/html")
        db.add(content_type)
        db.flush()
    now = datetime.now(UTC)
    capture = GetCapture(
        url_id=url.id,
        script_id=7,
        artifact_id=artifact.id if artifact else None,
        status=status,
        http_status=200 if response else 503,
        content_type_code=content_type.id if content_type else None,
        final_url=url.original_url,
        started_at=now,
        finished_at=now,
    )
    db.add(capture)
    db.flush()
    return capture, url, artifact, content_type


def _post_bundle(
    db,
) -> tuple[PostCapture, PostUrl, RequestBody, Artifact, Artifact, ContentTypeCode]:
    url, request_type = _url_identity(db, method="post")
    assert isinstance(url, PostUrl)
    assert request_type is not None
    request_artifact = _artifact(db, b'{"id":1}')
    response_artifact = _artifact(db, b'{"ok":true}')
    request_body = RequestBody(
        artifact_id=request_artifact.id,
        request_content_type_code=request_type.id,
    )
    db.add(request_body)
    db.flush()
    now = datetime.now(UTC)
    capture = PostCapture(
        url_id=url.id,
        script_id=7,
        request_body_id=request_body.id,
        response_artifact_id=response_artifact.id,
        status=CaptureStatus.COMPLETED,
        http_status=200,
        content_type_code=request_type.id,
        final_url=url.original_url,
        started_at=now,
        finished_at=now,
    )
    db.add(capture)
    db.flush()
    return (
        capture,
        url,
        request_body,
        request_artifact,
        response_artifact,
        request_type,
    )


def _runtime(db, *, script_path: str = "/tmp/capture.py") -> ScriptRuntime:
    return ScriptRuntime(
        db=db,
        script_id=7,
        script_path=script_path,
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=object(),
        rate_limiter=object(),
    )


def _local_runtime_capture(db, tmp_path, monkeypatch):
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    monkeypatch.setattr(shared_storage, "build_artifact_storage", lambda: storage)
    monkeypatch.setattr(storage_factory, "build_artifact_storage", lambda: storage)
    runtime = _runtime(db, script_path="/tmp/settlement.py")
    payload = b"exact settlement payload"
    url = "https://example.com/settlement"
    with bind_runtime(runtime):
        recorded = BaselineCrawlerScript().store_capture(
            ScriptContext(db=db, script_id=7),
            url,
            CaptureResult(
                request_url=url,
                final_url=url,
                status_code=200,
                content_type="text/html",
                raw_bytes=payload,
                metadata={},
            ),
        )
    return runtime, recorded, storage, payload


def test_get_capture_identity_round_trip_and_content_change(db) -> None:
    capture, url, _artifact_row, _content_type = _get_bundle(db)
    receipt = capture_persistence_identity(
        db,
        capture_kind="get",
        capture_id=capture.id,
    )

    assert capture_is_persisted(
        db,
        capture_kind="get",
        capture_id=capture.id,
        expected_url_id=url.id,
        expected_url=url.original_url,
    )
    assert first_changed_capture_identity(db, (receipt,)) is None

    capture.http_status = 201
    assert first_changed_capture_identity(db, (receipt,)) == receipt


def test_capture_expected_url_mismatch_is_distinct_from_missing_graph(db) -> None:
    capture, _url, _artifact_row, _content_type = _get_bundle(db)

    with pytest.raises(CaptureIdentityMismatchError, match="requested URL"):
        capture_is_persisted(
            db,
            capture_kind="get",
            capture_id=capture.id,
            expected_url="https://example.com/other",
        )
    assert not capture_is_persisted(db, capture_kind="get", capture_id=999)


@pytest.mark.parametrize(
    "mutation",
    ["unfinished", "missing_final_url", "deleted_url", "deleted_artifact", "missing_type"],
)
def test_get_capture_graph_must_be_complete(db, mutation) -> None:
    capture, url, artifact, content_type = _get_bundle(db)
    assert artifact is not None and content_type is not None
    if mutation == "unfinished":
        capture.finished_at = None
    elif mutation == "missing_final_url":
        capture.final_url = None
    elif mutation == "deleted_url":
        url.is_deleted = True
    elif mutation == "deleted_artifact":
        artifact.is_deleted = True
    else:
        db.delete(content_type)
    db.flush()

    assert not capture_is_persisted(
        db,
        capture_kind="get",
        capture_id=capture.id,
    )
    with pytest.raises(CapturePersistenceError, match="graph is incomplete"):
        capture_persistence_identity(
            db,
            capture_kind="get",
            capture_id=capture.id,
        )


def test_failed_capture_can_be_durable_without_response_artifact(db) -> None:
    capture, _url, _artifact_row, _content_type = _get_bundle(
        db,
        status=CaptureStatus.FAILED,
        response=False,
    )

    assert capture_is_persisted(
        db,
        capture_kind="get",
        capture_id=capture.id,
    )


def test_completed_capture_requires_response_artifact(db) -> None:
    capture, _url, _artifact_row, _content_type = _get_bundle(
        db,
        response=False,
    )

    assert not capture_is_persisted(
        db,
        capture_kind="get",
        capture_id=capture.id,
    )
    with pytest.raises(
        CapturePersistenceError,
        match="completed GET Capture has no response Artifact",
    ):
        capture_artifact_persistence_identities(
            db,
            capture_kind="get",
            capture_id=capture.id,
        )


def test_non_hex_artifact_identity_is_rejected(db) -> None:
    capture, _url, artifact, _content_type = _get_bundle(db)
    assert artifact is not None
    artifact.content_hash = "g" * 32
    db.flush()

    assert not capture_is_persisted(
        db,
        capture_kind="get",
        capture_id=capture.id,
    )


def test_post_capture_graph_covers_request_identity(db) -> None:
    capture, url, request, _request_artifact, _response_artifact, _request_type = (
        _post_bundle(db)
    )
    receipt = capture_persistence_identity(
        db,
        capture_kind="post",
        capture_id=capture.id,
    )
    assert capture_is_persisted(
        db,
        capture_kind="post",
        capture_id=capture.id,
        expected_url=url.original_url,
    )

    other_type = ContentTypeCode(name="application/x-www-form-urlencoded")
    db.add(other_type)
    db.flush()
    request.request_content_type_code = other_type.id

    assert not capture_is_persisted(
        db,
        capture_kind="post",
        capture_id=capture.id,
    )
    assert first_changed_capture_identity(db, (receipt,)) == receipt


@pytest.mark.parametrize("missing", ["request_body", "request_artifact", "response_artifact"])
def test_post_capture_rejects_missing_artifact_graph(db, missing) -> None:
    capture, _url, request, request_artifact, response_artifact, _request_type = (
        _post_bundle(db)
    )
    if missing == "request_body":
        db.delete(request)
    elif missing == "request_artifact":
        request_artifact.is_deleted = True
    else:
        response_artifact.is_deleted = True
    db.flush()

    assert not capture_is_persisted(
        db,
        capture_kind="post",
        capture_id=capture.id,
    )


def test_batch_verification_returns_first_incomplete_capture(db) -> None:
    first, _url, _artifact_row, _content_type = _get_bundle(db)
    second, _url, second_artifact, _content_type = _get_bundle(db)
    assert second_artifact is not None
    second_artifact.is_deleted = True

    assert first_unpersisted_capture_identity(
        db,
        (("get", first.id), ("get", second.id)),
        batch_size=1,
    ) == ("get", second.id)


def test_capture_locks_are_bounded_and_stably_ordered(db) -> None:
    first, _url, _artifact_row, _content_type = _get_bundle(db)
    second, _url, _artifact_row, _content_type = _get_bundle(db)

    rows = lock_captures(
        db,
        capture_kind="get",
        capture_ids=(second.id, first.id),
        max_rows=2,
        exclusive=True,
    )
    assert [row.id for row in rows] == [first.id, second.id]
    with pytest.raises(CapturePersistenceError, match="row limit"):
        lock_captures(
            db,
            capture_kind="get",
            capture_ids=(first.id, second.id),
            max_rows=1,
        )


def test_baseline_store_records_direct_capture_receipt_without_projection(
    db,
    tmp_path,
    monkeypatch,
) -> None:
    runtime, recorded, _storage, _payload = _local_runtime_capture(
        db,
        tmp_path,
        monkeypatch,
    )

    assert "replay_urlkey_capture_index" not in Base.metadata.tables
    assert recorded.persistence_receipt == PLATFORM_STORE_RECEIPT
    [receipt] = runtime.capture_settlement_receipts()
    assert receipt.capture.key == ("get", recorded.id)
    assert capture_is_persisted(
        db,
        capture_kind="get",
        capture_id=recorded.id,
    )


def test_direct_store_owns_get_url_success_and_failure_state(db, monkeypatch) -> None:
    monkeypatch.setattr(
        context_module,
        "store_artifact",
        lambda session, data, _content_type: _artifact(session, data),
    )
    script = BaselineCrawlerScript()
    context = ScriptContext(db=db, script_id=7)
    url = "https://example.com/direct-store"
    succeeded = script.store_capture(
        context,
        url,
        CaptureResult(
            request_url=url,
            final_url=url,
            status_code=200,
            content_type="application/octet-stream",
            raw_bytes=b"good",
            metadata={},
        ),
    )
    row = db.query(GetUrl).filter(GetUrl.original_url == url).one()
    first_success_at = row.last_success_at
    assert row.last_capture_id == succeeded.id
    assert first_success_at is not None

    failed = script.store_capture(
        context,
        url,
        CaptureResult(
            request_url=url,
            final_url=url,
            status_code=503,
            content_type="application/octet-stream",
            raw_bytes=b"unavailable",
            metadata={},
        ),
    )
    db.refresh(row)
    assert failed.id != succeeded.id
    assert row.last_capture_id == succeeded.id
    assert row.last_success_at == first_success_at
    assert row.last_http_status == 503
    assert row.last_error_kind == "http_503"
    assert row.consecutive_failures == 1


def test_runtime_rejects_capture_with_incomplete_direct_graph(db) -> None:
    capture = GetCapture(
        url_id=11,
        script_id=7,
        final_url="https://example.com/item",
        started_at=datetime.now(UTC),
    )
    db.add(capture)
    db.flush()
    runtime = _runtime(db)

    with pytest.raises(CapturePersistenceError, match="graph is incomplete"):
        runtime.record_platform_store(
            RecordedCapture(
                kind="get",
                id=capture.id,
                persistence_receipt=PLATFORM_STORE_RECEIPT,
            )
        )
    assert not runtime.persistence_uow.has_pending_platform_store


def test_root_settlement_flushes_autoflush_disabled_capture_change(
    db,
    tmp_path,
    monkeypatch,
) -> None:
    runtime, recorded, _storage, _payload = _local_runtime_capture(
        db,
        tmp_path,
        monkeypatch,
    )
    capture = db.get(GetCapture, recorded.id)
    db.autoflush = False
    capture.http_status = 201

    with pytest.raises(CapturePersistenceError, match="changed before settlement"):
        commit_runtime_unit_of_work(db, runtime)

    assert db.query(GetCapture).count() == 0


def test_root_settlement_refreshes_stale_identity_map_after_raw_sql_change(
    db,
    tmp_path,
    monkeypatch,
) -> None:
    runtime, recorded, _storage, _payload = _local_runtime_capture(
        db,
        tmp_path,
        monkeypatch,
    )
    capture = db.get(GetCapture, recorded.id)
    assert capture.http_status == 200
    db.execute(
        text("UPDATE get_captures SET http_status = 201 WHERE id = :capture_id"),
        {"capture_id": recorded.id},
    )
    assert capture.http_status == 200

    with pytest.raises(CapturePersistenceError, match="changed before settlement"):
        commit_runtime_unit_of_work(db, runtime)

    assert db.query(GetCapture).count() == 0


def test_root_settlement_rejects_same_size_pack_corruption(
    db,
    tmp_path,
    monkeypatch,
) -> None:
    runtime, _recorded, storage, payload = _local_runtime_capture(
        db,
        tmp_path,
        monkeypatch,
    )
    Path(storage.list_keys()[0]).write_bytes(b"x" * len(payload))

    with pytest.raises(
        shared_storage.ArtifactReuseIntegrityError,
        match="bytes changed",
    ):
        commit_runtime_unit_of_work(db, runtime)

    assert db.query(GetCapture).count() == 0
    assert db.query(Artifact).count() == 0


def test_capture_receipt_cannot_omit_artifact_dependencies(
    db,
    tmp_path,
    monkeypatch,
) -> None:
    runtime, _recorded, _storage, _payload = _local_runtime_capture(
        db,
        tmp_path,
        monkeypatch,
    )
    [receipt] = runtime.capture_settlement_receipts()
    forged = CaptureSettlementReceipt(receipt.capture, ())

    with pytest.raises(CapturePersistenceError, match="dependencies changed"):
        verify_capture_settlement_relationships(db, (forged,))


def test_root_commit_settles_custom_table_usage(db) -> None:
    runtime = _runtime(db)
    runtime.custom_table_uow.reserve_write(rows=2, bytes_=64)
    runtime.custom_table_uow.reserve_mutation(1)

    commit_runtime_unit_of_work(db, runtime)

    assert runtime.custom_table_uow.write_rows == 0
    assert runtime.custom_table_uow.write_bytes == 0
    assert runtime.custom_table_uow.mutation_rows == 0


def test_root_commit_preserves_commit_and_rollback_interrupts() -> None:
    class InterruptedDb:
        def rollback(self) -> None:
            raise SystemExit("rollback interrupted")

    runtime = _runtime(InterruptedDb())

    def interrupt_commit() -> None:
        raise KeyboardInterrupt("commit interrupted")

    with pytest.raises(BaseExceptionGroup) as caught:
        commit_runtime_unit_of_work(
            runtime.db,
            runtime,
            commit=interrupt_commit,
        )
    assert tuple(type(error) for error in caught.value.exceptions) == (
        KeyboardInterrupt,
        SystemExit,
    )


def test_in_process_execution_returns_primary_settlement_receipt(
    db,
    tmp_path,
    monkeypatch,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    monkeypatch.setattr(shared_storage, "build_artifact_storage", lambda: storage)
    monkeypatch.setattr(storage_factory, "build_artifact_storage", lambda: storage)
    runtime = _runtime(db, script_path="/tmp/result.py")
    runtime.url_pool = SimpleNamespace(flush=lambda _db: {}, clear=lambda: None)

    def capture_url(*, script_id: int, url: str, **_kwargs):
        return BaselineCrawlerScript().store_capture(
            ScriptContext(db=db, script_id=script_id),
            url,
            CaptureResult(
                request_url=url,
                final_url=url,
                status_code=200,
                content_type="text/html",
                raw_bytes=b"receipt payload",
                metadata={},
            ),
        )

    service = ScriptExecutionService(
        load_script_module_fn=lambda _path: SimpleNamespace(
            __file__="/tmp/result.py",
            capture_url=capture_url,
        )
    )
    service._runtime = MagicMock(return_value=runtime)
    result = service.execute_with_script(
        db,
        url="https://example.com/result",
        script_id=7,
        script_path="/tmp/result.py",
    )

    assert isinstance(result.settlement_receipt, CaptureSettlementReceipt)
    assert result.settlement_receipt.capture.key == ("get", result.capture_id)
    assert len(result.settlement_receipt.artifacts) == 1
    assert runtime.capture_settlement_receipts() == ()


def test_worker_parent_issues_primary_settlement_receipt_without_write(
    db,
    tmp_path,
    monkeypatch,
) -> None:
    runtime, recorded, _storage, _payload = _local_runtime_capture(
        db,
        tmp_path,
        monkeypatch,
    )
    commit_runtime_unit_of_work(db, runtime)
    statements: list[str] = []

    def record_statement(_connection, _cursor, statement, *_args) -> None:
        statements.append(str(statement))

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", record_statement)
    worker = MagicMock()
    worker.execute_capture.return_value = WorkerResult(
        ok=True,
        payload={
            "schema_version": 1,
            "capture": {"kind": "get", "id": recorded.id, "evidence": {}},
        },
    )
    service = ScriptExecutionService(worker_execution=worker)
    try:
        result = service.execute_with_script(
            db,
            url="https://example.com/settlement",
            script_id=7,
            script_path="/tmp/worker.py",
            use_worker=True,
        )
    finally:
        event.remove(engine, "before_cursor_execute", record_statement)

    assert isinstance(result.settlement_receipt, CaptureSettlementReceipt)
    assert result.settlement_receipt.capture.key == ("get", recorded.id)
    assert all(not statement.lstrip().upper().startswith("UPDATE") for statement in statements)
    db.rollback()


def test_recorded_and_persistence_identities_are_immutable() -> None:
    recorded = RecordedCapture(kind="get", id=17)
    identity = CapturePersistenceIdentity("get", 17, "0" * 64)

    with pytest.raises(FrozenInstanceError):
        recorded.id = 18  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        identity.capture_id = 18  # type: ignore[misc]


@pytest.mark.parametrize(
    ("field", "replacement"),
    [
        ("persistence_uow", CapturePersistenceUnitOfWork()),
        ("stored_artifacts", StoredArtifactTrace()),
    ],
)
def test_bound_runtime_rejects_replaced_root_proof_ledgers(
    db,
    field,
    replacement,
) -> None:
    runtime = _runtime(db)
    with bind_runtime(runtime):
        setattr(runtime, field, replacement)
        with pytest.raises(RuntimeError, match="identity changed after binding"):
            current_runtime()


def test_archive_and_baseline_have_no_projection_writer() -> None:
    assert not hasattr(archive_service_module, "capture_persistence_identity")
    assert not hasattr(BaselineCrawlerScript, "capture_persistence_identity")


def test_reused_capture_keeps_platform_store_receipt() -> None:
    recorded = ScriptBase()._record_reused_capture(
        7,
        SimpleNamespace(capture_id=23, action="reuse", reason="fresh"),
    )

    assert recorded.id == 23
    assert recorded.result["reused"] is True
    assert recorded.persistence_receipt == PLATFORM_STORE_RECEIPT


def test_script_execution_result_positional_trial_fields_remain_stable() -> None:
    result = ScriptExecutionResult(
        "/tmp/positional.py",
        23,
        "get",
        7,
        {"status": "ok"},
        True,
        11,
    )

    assert result.is_trial is True
    assert result.trial_run_id == 11
