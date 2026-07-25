from __future__ import annotations

from dataclasses import FrozenInstanceError
from datetime import UTC, datetime
import hashlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

import webarchiver.application.archive_service as archive_service_module
import webarchiver.replay.urlkey_index as replay_index_module
import scripts.system.baseline_script_base as baseline_script_base_module
import webarchiver.storage.shared as shared_storage
import webarchiver.storage.factory as storage_factory
from scripts.system.baseline_script_base import BaselineCrawlerScript
from scripts.system.script_base import ScriptBase
from webarchiver.application.script_execution_types import ScriptExecutionResult
from webarchiver.application.script_execution import ScriptExecutionService
from webarchiver.capture.base import CaptureResult
from webarchiver.db.enums import CaptureStatus
from webarchiver.db.models import (
    Artifact,
    ArtifactFile,
    ContentTypeCode,
    GetCapture,
    GetUrl,
    PostCapture,
    ReplayUrlkeyCaptureIndex,
    RequestBody,
)
from webarchiver.db.session import Base
from webarchiver.replay.urlkey_index import (
    ReplayUrlkeyIndexPersistenceError,
    replay_urlkey_capture_index_is_persisted,
)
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


def _store_real_artifact(db, data: bytes, *, content_hash: str = "a" * 32) -> Artifact:
    artifact_file = ArtifactFile(written_bytes=len(data))
    db.add(artifact_file)
    db.flush()
    artifact = Artifact(
        file_id=artifact_file.id,
        offset=0,
        size_bytes=len(data),
        content_hash=content_hash,
    )
    db.add(artifact)
    db.flush()
    return artifact


def _store_payload_artifact(db, data: bytes) -> Artifact:
    content_hash = hashlib.blake2b(data, digest_size=16).hexdigest()
    existing = (
        db.query(Artifact)
        .filter(
            Artifact.size_bytes == len(data),
            Artifact.content_hash == content_hash,
        )
        .one_or_none()
    )
    return existing or _store_real_artifact(db, data, content_hash=content_hash)


def _seed_complete_replay_bundle(db):
    url = "https://example.com/item"
    url_row = shared_storage.get_or_create_url(db, url)
    artifact = _store_real_artifact(db, b"payload")
    content_type = ContentTypeCode(name="text/html; charset=utf-8")
    db.add(content_type)
    db.flush()
    capture = GetCapture(
        url_id=url_row.id,
        script_id=7,
        artifact_id=artifact.id,
        content_type_code=content_type.id,
        http_status=200,
        final_url=url,
        started_at=datetime.now(UTC),
        finished_at=datetime.now(UTC),
    )
    db.add(capture)
    db.flush()
    index_row = replay_index_module.upsert_replay_urlkey_capture_index(
        db,
        capture_kind="get",
        capture_id=capture.id,
    )
    db.commit()
    return capture, index_row, artifact, content_type


def _runtime_with_pending_capture(db, capture_id: int) -> ScriptRuntime:
    runtime = ScriptRuntime(
        db=db,
        script_id=7,
        script_path="/tmp/replay-proof.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=object(),
        rate_limiter=object(),
    )
    runtime.record_platform_store(
        RecordedCapture(
            kind="get",
            id=capture_id,
            persistence_receipt=PLATFORM_STORE_RECEIPT,
        )
    )
    return runtime


def _store_runtime_capture_with_local_pack(db, tmp_path, monkeypatch):
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    monkeypatch.setattr(shared_storage, "build_artifact_storage", lambda: storage)
    monkeypatch.setattr(storage_factory, "build_artifact_storage", lambda: storage)
    runtime = ScriptRuntime(
        db=db,
        script_id=7,
        script_path="/tmp/settlement-proof.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=object(),
        rate_limiter=object(),
    )
    payload = b"exact settlement payload"
    with bind_runtime(runtime):
        recorded = BaselineCrawlerScript().store_capture(
            ScriptContext(db=db, script_id=7),
            "https://example.com/settlement-proof",
            CaptureResult(
                request_url="https://example.com/settlement-proof",
                final_url="https://example.com/settlement-proof",
                status_code=200,
                content_type="text/html",
                raw_bytes=payload,
                metadata={},
            ),
        )
    return runtime, recorded, storage, payload


def test_standard_platform_store_performs_one_replay_upsert(db, monkeypatch) -> None:
    class Context:
        script_id = 7

        def __init__(self):
            self.db = db

        def get_or_create_url(self, url: str):
            return SimpleNamespace(id=11)

        def store_artifact(self, data: bytes, content_type: str | None):
            assert data == b"payload"
            return _store_real_artifact(db, data)

    actual_upsert = replay_index_module.upsert_replay_urlkey_capture_index
    calls: list[dict[str, object]] = []

    def counted_upsert(*args, **kwargs):
        calls.append(dict(kwargs))
        return actual_upsert(*args, **kwargs)

    monkeypatch.setattr(
        replay_index_module,
        "upsert_replay_urlkey_capture_index",
        counted_upsert,
    )
    capture_result = CaptureResult(
        request_url="https://example.com/item",
        final_url="https://example.com/item",
        status_code=200,
        content_type="application/octet-stream",
        raw_bytes=b"payload",
        metadata={},
    )

    recorded = BaselineCrawlerScript().store_capture(
        Context(),
        "https://example.com/item",
        capture_result,
    )
    assert recorded.persistence_receipt == PLATFORM_STORE_RECEIPT
    assert calls == [
        {"capture_kind": "get", "capture_id": recorded.id}
    ]
    assert db.query(ReplayUrlkeyCaptureIndex).count() == 1


def test_direct_store_owns_get_url_success_and_failure_state(db, monkeypatch) -> None:
    import webarchiver.script_runtime.context as context_module

    monkeypatch.setattr(
        context_module,
        "store_artifact",
        lambda session, data, _content_type: _store_payload_artifact(session, data),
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
    assert row.last_attempted_at == first_success_at
    assert row.last_http_status == 200
    assert row.last_error_kind is None
    assert row.consecutive_failures == 0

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
    assert row.last_attempted_at >= first_success_at
    assert row.last_http_status == 503
    assert row.last_error_kind == "http_503"
    assert row.consecutive_failures == 1
    assert db.query(ReplayUrlkeyCaptureIndex).count() == 2


def test_direct_store_failure_rolls_back_primitive_even_when_caller_catches(
    db,
    monkeypatch,
) -> None:
    import webarchiver.script_runtime.context as context_module

    url = "https://example.com/direct-store-rollback"
    existing_url = shared_storage.get_or_create_url(db, url)
    db.commit()
    monkeypatch.setattr(
        context_module,
        "store_artifact",
        lambda session, data, _content_type: _store_payload_artifact(session, data),
    )
    monkeypatch.setattr(
        replay_index_module,
        "upsert_replay_urlkey_capture_index",
        MagicMock(side_effect=SQLAlchemyError("index failed")),
    )
    runtime = ScriptRuntime(
        db=db,
        script_id=7,
        script_path="/tmp/direct-store.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=object(),
        rate_limiter=object(),
    )
    with bind_runtime(runtime):
        with pytest.raises(SQLAlchemyError, match="index failed"):
            BaselineCrawlerScript().store_capture(
                ScriptContext(db=db, script_id=7),
                url,
                CaptureResult(
                    request_url=url,
                    final_url=url,
                    status_code=200,
                    content_type="application/octet-stream",
                    raw_bytes=b"payload",
                    metadata={},
                ),
            )

    db.refresh(existing_url)
    assert existing_url.last_capture_id is None
    assert existing_url.last_attempted_at is None
    assert db.query(GetCapture).count() == 0
    assert db.query(ReplayUrlkeyCaptureIndex).count() == 0
    assert db.query(Artifact).count() == 0
    assert runtime.primary_capture() is None
    assert runtime.persistence_uow.has_pending_platform_store is False
    assert runtime.stored_artifacts.returned_ids == []


def test_standard_platform_store_rolls_back_capture_when_indexing_fails(
    db,
    monkeypatch,
) -> None:
    class Context:
        def __init__(self, db, script_id: int):
            self.db = db
            self.script_id = script_id

        def get_or_create_url(self, url: str):
            return SimpleNamespace(id=11)

        def store_artifact(self, data: bytes, content_type: str | None):
            return SimpleNamespace(id=13)

    class UrlPool:
        def clear(self) -> None:
            pass

    class Script(BaselineCrawlerScript):
        def fetch(self, url: str, *, db=None, **kwargs):
            return CaptureResult(
                request_url=url,
                final_url=url,
                status_code=200,
                content_type="application/octet-stream",
                raw_bytes=b"payload",
                metadata={},
            )

    monkeypatch.setattr(baseline_script_base_module, "ScriptContext", Context)
    monkeypatch.setattr(
        replay_index_module,
        "upsert_replay_urlkey_capture_index",
        MagicMock(side_effect=SQLAlchemyError("index failed")),
    )
    runtime = ScriptRuntime(
        db=db,
        script_id=7,
        script_path="/tmp/standard.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=UrlPool(),
        rate_limiter=object(),
    )

    with bind_runtime(runtime):
        with pytest.raises(SQLAlchemyError, match="index failed"):
            Script().standard_capture("https://example.com/item", script_id=7)

    assert db.query(GetCapture).count() == 0
    assert runtime.primary_capture() is None


def test_capture_fails_without_success_when_active_artifact_bytes_are_untrusted(
    db,
    tmp_path,
    monkeypatch,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    monkeypatch.setattr(shared_storage, "build_artifact_storage", lambda: storage)
    payload = b"capture payload"
    artifact = shared_storage.store_artifact(
        db,
        payload,
        "application/octet-stream",
    )
    db.commit()
    artifact_id = int(artifact.id)
    original_location = artifact.storage_path
    Path(storage.list_keys()[0]).write_bytes(b"x" * len(payload))

    class Context:
        def __init__(self, db, script_id: int):
            self.db = db
            self.script_id = script_id

        def get_or_create_url(self, _url: str):
            return SimpleNamespace(id=11)

        def store_artifact(self, data: bytes, content_type: str | None):
            return shared_storage.store_artifact(self.db, data, content_type)

    class UrlPool:
        def __init__(self) -> None:
            self.cleared = False

        def clear(self) -> None:
            self.cleared = True

    class Script(BaselineCrawlerScript):
        def fetch(self, url: str, *, db=None, **kwargs):
            return CaptureResult(
                request_url=url,
                final_url=url,
                status_code=200,
                content_type="application/octet-stream",
                raw_bytes=payload,
                metadata={},
            )

    monkeypatch.setattr(baseline_script_base_module, "ScriptContext", Context)
    url_pool = UrlPool()
    runtime = ScriptRuntime(
        db=db,
        script_id=7,
        script_path="/tmp/standard.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=url_pool,
        rate_limiter=object(),
    )

    with bind_runtime(runtime):
        with pytest.raises(
            shared_storage.ArtifactReuseIntegrityError,
            match="do not match",
        ):
            Script().standard_capture("https://example.com/item", script_id=7)

    persisted = db.get(Artifact, artifact_id)
    assert persisted is not None
    assert persisted.storage_path == original_location
    assert db.query(GetCapture).count() == 0
    assert db.query(ReplayUrlkeyCaptureIndex).count() == 0
    assert runtime.primary_capture() is None
    assert runtime.persistence_uow.has_pending_platform_store is False
    assert url_pool.cleared is True


def test_store_receipt_rejects_capture_without_replay(db) -> None:
    capture = GetCapture(
        url_id=11,
        script_id=7,
        final_url="https://example.com/item",
        started_at=datetime.now(UTC),
    )
    db.add(capture)
    db.flush()
    runtime = ScriptRuntime(
        db=db,
        script_id=7,
        script_path="/tmp/forged-store.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=object(),
        rate_limiter=object(),
    )
    with pytest.raises(
        ReplayUrlkeyIndexPersistenceError,
        match=r"could not issue an exact Capture\+Replay receipt",
    ):
        runtime.record_platform_store(
            RecordedCapture(
                kind="get",
                id=capture.id,
                persistence_receipt=PLATFORM_STORE_RECEIPT,
            )
        )
    db.rollback()
    assert db.query(GetCapture).count() == 0
    assert runtime.persistence_uow.has_pending_platform_store is False
    assert runtime.custom_table_uow.write_rows == 0
    assert runtime.custom_table_uow.write_bytes == 0
    assert runtime.custom_table_uow.mutation_rows == 0


def test_root_commit_settles_custom_table_usage(db) -> None:
    runtime = ScriptRuntime(
        db=db,
        script_id=7,
        script_path="/tmp/custom-table.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=object(),
        rate_limiter=object(),
    )
    runtime.custom_table_uow.reserve_write(rows=2, bytes_=64)
    runtime.custom_table_uow.reserve_mutation(1)

    commit_runtime_unit_of_work(db, runtime)

    assert runtime.custom_table_uow.write_rows == 0
    assert runtime.custom_table_uow.write_bytes == 0
    assert runtime.custom_table_uow.mutation_rows == 0


def test_root_commit_interrupt_rolls_back_before_clearing_receipts(db) -> None:
    shared_storage.get_or_create_url(db, "https://example.com/interrupted")
    runtime = ScriptRuntime(
        db=db,
        script_id=7,
        script_path="/tmp/interrupted.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=object(),
        rate_limiter=object(),
    )
    runtime.custom_table_uow.reserve_write(rows=1, bytes_=8)

    def interrupt_commit() -> None:
        raise KeyboardInterrupt("commit interrupted")

    with pytest.raises(KeyboardInterrupt, match="commit interrupted"):
        commit_runtime_unit_of_work(db, runtime, commit=interrupt_commit)

    assert db.query(GetUrl).count() == 0
    assert runtime.custom_table_uow.write_rows == 0
    assert runtime.custom_table_uow.write_bytes == 0


def test_root_commit_preserves_commit_and_rollback_base_exceptions() -> None:
    class InterruptedDb:
        def rollback(self) -> None:
            raise SystemExit("rollback interrupted")

    db = InterruptedDb()
    runtime = ScriptRuntime(
        db=db,
        script_id=7,
        script_path="/tmp/double-failure.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=object(),
        rate_limiter=object(),
    )

    def interrupt_commit() -> None:
        raise KeyboardInterrupt("commit interrupted")

    with pytest.raises(BaseExceptionGroup) as caught:
        commit_runtime_unit_of_work(db, runtime, commit=interrupt_commit)

    assert tuple(type(error) for error in caught.value.exceptions) == (
        KeyboardInterrupt,
        SystemExit,
    )


def test_root_settlement_flushes_autoflush_disabled_capture_and_replay_mutations(
    db,
    tmp_path,
    monkeypatch,
) -> None:
    runtime, recorded, _storage, _payload = _store_runtime_capture_with_local_pack(
        db,
        tmp_path,
        monkeypatch,
    )
    capture = db.get(GetCapture, recorded.id)
    index_row = (
        db.query(ReplayUrlkeyCaptureIndex)
        .filter_by(capture_kind="get", capture_id=recorded.id)
        .one()
    )
    db.autoflush = False
    capture.http_status = 201
    index_row.http_status = 201

    with pytest.raises(
        ReplayUrlkeyIndexPersistenceError,
        match="changed before settlement",
    ):
        commit_runtime_unit_of_work(db, runtime)

    assert db.query(GetCapture).count() == 0
    assert db.query(ReplayUrlkeyCaptureIndex).count() == 0


def test_root_settlement_refreshes_stale_identity_map_after_consistent_raw_sql_tamper(
    db,
    tmp_path,
    monkeypatch,
) -> None:
    runtime, recorded, _storage, _payload = _store_runtime_capture_with_local_pack(
        db,
        tmp_path,
        monkeypatch,
    )
    capture = db.get(GetCapture, recorded.id)
    index_row = (
        db.query(ReplayUrlkeyCaptureIndex)
        .filter_by(capture_kind="get", capture_id=recorded.id)
        .one()
    )
    assert capture.http_status == index_row.http_status == 200
    db.execute(
        text("UPDATE get_captures SET http_status = 201 WHERE id = :capture_id"),
        {"capture_id": recorded.id},
    )
    db.execute(
        text(
            "UPDATE replay_urlkey_capture_index SET http_status = 201 "
            "WHERE capture_kind = 'get' AND capture_id = :capture_id"
        ),
        {"capture_id": recorded.id},
    )
    # The deliberate stale cache demonstrates why ordinary ORM queries were
    # insufficient even though the two database rows are mutually consistent.
    assert capture.http_status == index_row.http_status == 200

    with pytest.raises(
        ReplayUrlkeyIndexPersistenceError,
        match="changed before settlement",
    ):
        commit_runtime_unit_of_work(db, runtime)

    assert db.query(GetCapture).count() == 0


def test_root_settlement_rejects_same_size_pack_corruption_after_store_proof(
    db,
    tmp_path,
    monkeypatch,
) -> None:
    runtime, _recorded, storage, payload = _store_runtime_capture_with_local_pack(
        db,
        tmp_path,
        monkeypatch,
    )
    packfile = Path(storage.list_keys()[0])
    packfile.write_bytes(b"x" * len(payload))

    with pytest.raises(
        shared_storage.ArtifactReuseIntegrityError,
        match="bytes changed",
    ):
        commit_runtime_unit_of_work(db, runtime)

    assert db.query(GetCapture).count() == 0
    assert db.query(Artifact).count() == 0


def test_capture_receipt_bytes_cannot_be_bypassed_by_clearing_artifact_trace(
    db,
    tmp_path,
    monkeypatch,
) -> None:
    runtime, _recorded, storage, payload = _store_runtime_capture_with_local_pack(
        db,
        tmp_path,
        monkeypatch,
    )
    runtime.stored_artifacts.clear()
    Path(storage.list_keys()[0]).write_bytes(b"x" * len(payload))

    with pytest.raises(
        shared_storage.ArtifactReuseIntegrityError,
        match="bytes changed",
    ):
        commit_runtime_unit_of_work(db, runtime)

    assert db.query(GetCapture).count() == 0
    assert db.query(Artifact).count() == 0


def test_capture_receipt_cannot_omit_derived_artifact_dependencies(
    db,
    tmp_path,
    monkeypatch,
) -> None:
    runtime, _recorded, _storage, _payload = _store_runtime_capture_with_local_pack(
        db,
        tmp_path,
        monkeypatch,
    )
    [receipt] = runtime.capture_settlement_receipts()
    forged = CaptureSettlementReceipt(receipt.capture, ())

    with pytest.raises(
        ReplayUrlkeyIndexPersistenceError,
        match="Artifact dependencies changed",
    ):
        verify_capture_settlement_relationships(db, (forged,))


@pytest.mark.parametrize("artifact_state", ["missing", "soft_deleted"])
def test_capture_artifact_receipt_rejects_unresolved_response_reference(
    db,
    artifact_state,
) -> None:
    artifact = _store_real_artifact(db, b"response")
    artifact_id = int(artifact.id)
    if artifact_state == "missing":
        db.delete(artifact)
        db.flush()
    else:
        artifact.is_deleted = True
    capture = GetCapture(
        url_id=11,
        script_id=7,
        artifact_id=artifact_id,
        status=CaptureStatus.FAILED,
    )
    db.add(capture)
    db.flush()

    with pytest.raises(
        ReplayUrlkeyIndexPersistenceError,
        match="missing active Artifact",
    ):
        capture_artifact_persistence_identities(
            db,
            capture_kind="get",
            capture_id=int(capture.id),
        )


def test_completed_get_capture_requires_response_artifact_receipt(db) -> None:
    capture = GetCapture(
        url_id=11,
        script_id=7,
        status=CaptureStatus.COMPLETED,
    )
    db.add(capture)
    db.flush()

    with pytest.raises(
        ReplayUrlkeyIndexPersistenceError,
        match="completed GET Capture has no response Artifact",
    ):
        capture_artifact_persistence_identities(
            db,
            capture_kind="get",
            capture_id=int(capture.id),
        )


def test_completed_post_capture_requires_response_artifact_receipt(db) -> None:
    content_type = ContentTypeCode(name="application/json")
    request_artifact = _store_real_artifact(db, b"{}")
    db.add(content_type)
    db.flush()
    request_body = RequestBody(
        artifact_id=int(request_artifact.id),
        request_content_type_code=int(content_type.id),
    )
    db.add(request_body)
    db.flush()
    capture = PostCapture(
        url_id=11,
        script_id=7,
        request_body_id=int(request_body.id),
        status=CaptureStatus.COMPLETED,
    )
    db.add(capture)
    db.flush()

    with pytest.raises(
        ReplayUrlkeyIndexPersistenceError,
        match="completed POST Capture has no response Artifact",
    ):
        capture_artifact_persistence_identities(
            db,
            capture_kind="post",
            capture_id=int(capture.id),
        )


@pytest.mark.parametrize(
    "request_state",
    ["missing_body", "missing_artifact", "soft_deleted_artifact"],
)
def test_post_capture_artifact_receipt_requires_complete_request_body_graph(
    db,
    request_state,
) -> None:
    content_type = ContentTypeCode(name="application/json")
    db.add(content_type)
    db.flush()
    request_body_id = 991
    if request_state != "missing_body":
        request_artifact = _store_real_artifact(db, b"{}")
        request_artifact_id = int(request_artifact.id)
        if request_state == "missing_artifact":
            db.delete(request_artifact)
            db.flush()
        elif request_state == "soft_deleted_artifact":
            request_artifact.is_deleted = True
        request_body = RequestBody(
            artifact_id=request_artifact_id,
            request_content_type_code=int(content_type.id),
        )
        db.add(request_body)
        db.flush()
        request_body_id = int(request_body.id)
    capture = PostCapture(
        url_id=11,
        script_id=7,
        request_body_id=request_body_id,
        status=CaptureStatus.FAILED,
    )
    db.add(capture)
    db.flush()

    message = (
        "no persisted RequestBody"
        if request_state == "missing_body"
        else "missing active Artifact"
    )
    with pytest.raises(ReplayUrlkeyIndexPersistenceError, match=message):
        capture_artifact_persistence_identities(
            db,
            capture_kind="post",
            capture_id=int(capture.id),
        )


def test_in_process_execution_returns_store_time_primary_settlement_receipt(
    db,
    tmp_path,
    monkeypatch,
) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    monkeypatch.setattr(shared_storage, "build_artifact_storage", lambda: storage)
    monkeypatch.setattr(storage_factory, "build_artifact_storage", lambda: storage)
    runtime = ScriptRuntime(
        db=db,
        script_id=7,
        script_path="/tmp/result-receipt.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=SimpleNamespace(
            flush=lambda _db: {},
            clear=lambda: None,
        ),
        rate_limiter=object(),
    )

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
            __file__="/tmp/result-receipt.py",
            capture_url=capture_url,
        )
    )
    service._runtime = MagicMock(return_value=runtime)

    result = service.execute_with_script(
        db,
        url="https://example.com/result-receipt",
        script_id=7,
        script_path="/tmp/result-receipt.py",
    )

    assert isinstance(result.settlement_receipt, CaptureSettlementReceipt)
    assert result.settlement_receipt.capture.key == ("get", result.capture_id)
    assert len(result.settlement_receipt.artifacts) == 1
    assert runtime.capture_settlement_receipts() == ()


def test_worker_parent_immediately_issues_and_proves_primary_settlement_receipt(
    db,
    tmp_path,
    monkeypatch,
) -> None:
    runtime, recorded, _storage, _payload = _store_runtime_capture_with_local_pack(
        db,
        tmp_path,
        monkeypatch,
    )
    commit_runtime_unit_of_work(db, runtime)
    statements: list[str] = []

    def record_statement(
        _connection,
        _cursor,
        statement,
        _parameters,
        _context,
        _executemany,
    ) -> None:
        statements.append(str(statement))

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", record_statement)
    worker = MagicMock()
    worker.execute_capture.return_value = WorkerResult(
        ok=True,
        payload={
            "schema_version": 1,
            "capture": {
                "kind": "get",
                "id": recorded.id,
                "evidence": {},
            },
        },
    )
    service = ScriptExecutionService(worker_execution=worker)

    try:
        result = service.execute_with_script(
            db,
            url="https://example.com/settlement-proof",
            script_id=7,
            script_path="/tmp/worker-receipt.py",
            use_worker=True,
        )
    finally:
        event.remove(engine, "before_cursor_execute", record_statement)

    assert isinstance(result.settlement_receipt, CaptureSettlementReceipt)
    assert result.settlement_receipt.capture.key == ("get", recorded.id)
    assert len(result.settlement_receipt.artifacts) == 1
    assert db.in_transaction() is True  # caller-owned read/batch transaction
    assert all("FOR UPDATE" not in statement.upper() for statement in statements)
    assert all(not statement.lstrip().upper().startswith("UPDATE") for statement in statements)
    db.rollback()


def test_root_uow_rejects_replay_row_with_wrong_urlkey_identity(db) -> None:
    capture, index_row, _artifact, _content_type = _seed_complete_replay_bundle(db)
    runtime = ScriptRuntime(
        db=db,
        script_id=7,
        script_path="/tmp/wrong-index.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=object(),
        rate_limiter=object(),
    )
    runtime.record_platform_store(
        RecordedCapture(
            kind="get",
            id=capture.id,
            persistence_receipt=PLATFORM_STORE_RECEIPT,
        )
    )
    index_row.urlkey = "com,wrong)/item"
    index_row.urlkey_hash_prefix = "0" * 16
    db.flush()
    assert replay_urlkey_capture_index_is_persisted(
        db,
        capture_kind="get",
        capture_id=capture.id,
    ) is False

    with pytest.raises(ReplayUrlkeyIndexPersistenceError, match="changed before settlement"):
        commit_runtime_unit_of_work(db, runtime)

    assert db.query(GetCapture).count() == 1


def test_recorded_capture_platform_identity_is_immutable() -> None:
    recorded = RecordedCapture(kind="get", id=17)

    with pytest.raises(FrozenInstanceError):
        recorded.id = 18  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        recorded.kind = "post"  # type: ignore[misc]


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
    runtime = ScriptRuntime(
        db=db,
        script_id=7,
        script_path="/tmp/ledger-identity.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=object(),
        rate_limiter=object(),
    )

    with bind_runtime(runtime):
        setattr(runtime, field, replacement)
        with pytest.raises(RuntimeError, match="identity changed after binding"):
            current_runtime()


def test_challenge_outcome_is_stored_as_challenged_capture(db) -> None:
    class Context:
        script_id = 7

        def __init__(self):
            self.db = db

        def get_or_create_url(self, _url: str):
            return SimpleNamespace(id=11)

        def store_artifact(self, _data: bytes, _content_type: str | None):
            return _store_real_artifact(db, _data)

    result = CaptureResult(
        request_url="https://example.com/challenge",
        final_url="https://example.com/challenge",
        status_code=200,
        content_type="text/html",
        raw_bytes=b"challenge",
        metadata={"escalation": {"outcome": "challenge"}},
    )

    recorded = BaselineCrawlerScript().store_capture(
        Context(),
        "https://example.com/challenge",
        result,
    )

    assert db.get(GetCapture, recorded.id).status == CaptureStatus.CHALLENGED


@pytest.mark.parametrize(
    ("field", "corrupt_value"),
    [
        ("digest", "0" * 32),
        ("mime", "application/json"),
    ],
)
def test_replay_metadata_tampering_fails_single_and_batch_uow_verification(
    db,
    field,
    corrupt_value,
) -> None:
    capture, index_row, _artifact, _content_type = _seed_complete_replay_bundle(db)
    runtime = _runtime_with_pending_capture(db, capture.id)
    setattr(index_row, field, corrupt_value)
    db.flush()

    assert replay_urlkey_capture_index_is_persisted(
        db,
        capture_kind="get",
        capture_id=capture.id,
    ) is False
    with pytest.raises(ReplayUrlkeyIndexPersistenceError, match="changed before settlement"):
        commit_runtime_unit_of_work(db, runtime)

    assert runtime.persistence_uow.has_pending_platform_store is False
    assert replay_urlkey_capture_index_is_persisted(
        db,
        capture_kind="get",
        capture_id=capture.id,
    ) is True


@pytest.mark.parametrize(
    "missing_metadata",
    ["artifact", "soft_deleted_artifact", "content_type"],
)
def test_nonempty_capture_metadata_reference_must_resolve_for_single_and_batch_uow(
    db,
    missing_metadata,
) -> None:
    capture, _index_row, artifact, content_type = _seed_complete_replay_bundle(db)
    runtime = _runtime_with_pending_capture(db, capture.id)
    if missing_metadata == "artifact":
        db.delete(artifact)
    elif missing_metadata == "soft_deleted_artifact":
        artifact.is_deleted = True
    else:
        db.delete(content_type)
    db.flush()

    assert replay_urlkey_capture_index_is_persisted(
        db,
        capture_kind="get",
        capture_id=capture.id,
    ) is False
    with pytest.raises(ReplayUrlkeyIndexPersistenceError, match="changed before settlement"):
        commit_runtime_unit_of_work(db, runtime)

    assert runtime.persistence_uow.has_pending_platform_store is False
    assert replay_urlkey_capture_index_is_persisted(
        db,
        capture_kind="get",
        capture_id=capture.id,
    ) is True


def test_non_hex_artifact_digest_fails_single_and_batch_uow_verification(db) -> None:
    capture, _index_row, artifact, _content_type = _seed_complete_replay_bundle(db)
    runtime = _runtime_with_pending_capture(db, capture.id)
    artifact.content_hash = "g" * 32
    db.flush()

    assert replay_urlkey_capture_index_is_persisted(
        db,
        capture_kind="get",
        capture_id=capture.id,
    ) is False
    with pytest.raises(ReplayUrlkeyIndexPersistenceError, match="changed before settlement"):
        commit_runtime_unit_of_work(db, runtime)

    assert runtime.persistence_uow.has_pending_platform_store is False
    assert replay_urlkey_capture_index_is_persisted(
        db,
        capture_kind="get",
        capture_id=capture.id,
    ) is True


def test_archive_has_no_outer_replay_fallback_writer() -> None:
    assert not hasattr(archive_service_module, "_index_capture_for_replay")
    assert not hasattr(
        archive_service_module,
        "upsert_replay_urlkey_capture_index",
    )


def test_reused_capture_keeps_platform_store_receipt() -> None:
    decision = SimpleNamespace(capture_id=23, action="reuse", reason="fresh")

    recorded = ScriptBase()._record_reused_capture(7, decision)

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
