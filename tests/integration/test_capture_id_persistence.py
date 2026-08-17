from __future__ import annotations

from datetime import timedelta
from ipaddress import ip_address
from threading import Barrier, Lock, Thread
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session, sessionmaker

from webarchiver.application.archive_capture import (
    ArchiveCaptureRequest,
    ArchiveCaptureService,
)
from webarchiver.capture.base import CaptureResult
from webarchiver.capture.persistence import (
    CaptureWriteIntent,
    capture_is_persisted,
    insert_capture,
)
from webarchiver.capture_identity import (
    CaptureIdParts,
    pack_capture_id,
    unpack_capture_id,
)
from webarchiver.db.codebooks import content_type_codes
from webarchiver.db.models import (
    Artifact,
    ArtifactFile,
    GetCapture,
    PostCapture,
    SiteAiPackage,
)
from webarchiver.site_ai.db_broker import PlatformResult
from webarchiver.site_ai.transaction_helper_store import PostgresTransactionHelperStore
from webarchiver.storage.local_backend import LocalArtifactStorage
from webarchiver.storage.shared import get_or_create_url, store_artifact
from webarchiver.time import PROJECT_EPOCH_UTC

pytestmark = pytest.mark.integration


class _SessionTransaction:
    """Run broker-style SQL on the integration test's existing transaction."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def helper_execute(
        self,
        statement: str,
        parameters: dict[str, object] | None = None,
        *,
        max_rows: int = 1,
    ) -> PlatformResult:
        result = self._db.connection().exec_driver_sql(statement, parameters or {})
        rows = tuple(tuple(row) for row in result.fetchmany(max_rows + 1))
        return PlatformResult(columns=tuple(result.keys()), rows=rows)


def test_real_postgres_accepts_zero_in_both_capture_namespaces(
    postgres_session: Session,
) -> None:
    postgres_session.add_all(
        (
            GetCapture(
                id=0,
                artifact_id=0,
                url_id=0,
                content_type_code=0,
            ),
            PostCapture(
                id=0,
                request_artifact_id=0,
                response_artifact_id=0,
                url_id=0,
                content_type_code=0,
            ),
        )
    )
    postgres_session.flush()

    assert postgres_session.get(GetCapture, 0) is not None
    assert postgres_session.get(PostCapture, 0) is not None


def test_real_postgres_collision_increments_only_duration_and_proves_graph(
    tmp_path,
    monkeypatch,
    postgres_session: Session,
) -> None:
    storage = LocalArtifactStorage(
        str(tmp_path / "artifacts"),
        packfile_max_bytes=1024 * 1024,
    )
    monkeypatch.setattr(
        "webarchiver.storage.shared.build_artifact_storage",
        lambda: storage,
    )
    monkeypatch.setattr(
        "webarchiver.capture.network_policy._resolve_host_addresses",
        lambda _host, _port: (ip_address("93.184.216.34"),),
    )
    postgres_session.add(SiteAiPackage(id=0, is_active=True))
    postgres_session.commit()

    readings = iter((1_000_000_000, 1_420_000_000) * 2)
    finished = PROJECT_EPOCH_UTC + timedelta(seconds=123, microseconds=999_999)
    service = ArchiveCaptureService(
        transport=lambda request, _scope: CaptureResult(
            request_url=request.url,
            final_url="HTTPS://EXAMPLE.TEST:443/archive",
            status_code=200,
            content_type="text/plain",
            raw_bytes=b"same response",
        ),
        monotonic_ns=lambda: next(readings),
        utc_now=lambda: finished,
    )
    scope = SimpleNamespace(
        assert_active=lambda: None, quarantine=lambda _cause=None: None
    )
    request = ArchiveCaptureRequest(url="https://example.test/archive")

    first = service.capture(postgres_session, request, execution_scope=scope)
    second = service.capture(postgres_session, request, execution_scope=scope)

    first_parts = unpack_capture_id(first.capture_id)
    second_parts = unpack_capture_id(second.capture_id)
    assert (
        first_parts.finished_project_second
        == second_parts.finished_project_second
        == 123
    )
    assert first_parts.generator_slot == second_parts.generator_slot == 0
    assert first_parts.duration_tick == 42
    assert second_parts.duration_tick == 43
    assert first.final_url == second.final_url == "https://example.test/archive"
    assert (
        first.finished_at
        == second.finished_at
        == PROJECT_EPOCH_UTC + timedelta(seconds=123)
    )
    assert first.persistence_receipt.result.collision_count == 0
    assert second.persistence_receipt.result.collision_count == 1

    raw_store = PostgresTransactionHelperStore(
        _SessionTransaction(postgres_session),  # type: ignore[arg-type]
        apex_domain_id=1,
        storage_factory=lambda: storage,
        packfile_max_bytes=1024 * 1024,
        multipart_boundary="integration-boundary",
    )
    raw_store._assert_capture_graph(
        table="get_captures",
        capture_id=first.capture_id,
        expected_url=request.url,
        url_id=first.url_id,
        response_artifact_id=first.artifact_id,
        request_artifact_id=None,
        content_type_id=first.persistence_receipt.intent.content_type_code,
        http_status=first.http_status,
        final_url_override=first.persistence_receipt.intent.final_url_override,
    )

    postgres_session.commit()

    # Capture FKs are intentionally absent, so PostgreSQL accepts this missing
    # proxy reference; the application graph proof must still reject it.
    orphan_id = pack_capture_id(124, 0, 42)
    postgres_session.add(
        GetCapture(
            id=orphan_id,
            artifact_id=first.artifact_id,
            url_id=first.url_id,
            content_type_code=first.persistence_receipt.intent.content_type_code,
            proxy_endpoint_id=32_767,
            http_status=200,
        )
    )
    postgres_session.flush()
    assert not capture_is_persisted(
        postgres_session,
        capture_kind="get",
        capture_id=orphan_id,
    )

    response_artifact = postgres_session.get(Artifact, first.artifact_id)
    assert response_artifact is not None
    artifact_file = postgres_session.get(ArtifactFile, response_artifact.file_id)
    assert artifact_file is not None
    artifact_file.written_bytes = (
        response_artifact.offset + response_artifact.size_bytes - 1
    )
    postgres_session.flush()
    with pytest.raises(RuntimeError, match="Capture graph is incomplete"):
        raw_store._assert_capture_graph(
            table="get_captures",
            capture_id=first.capture_id,
            expected_url=request.url,
            url_id=first.url_id,
            response_artifact_id=first.artifact_id,
            request_artifact_id=None,
            content_type_id=first.persistence_receipt.intent.content_type_code,
            http_status=first.http_status,
            final_url_override=first.persistence_receipt.intent.final_url_override,
        )


def test_two_postgres_transactions_coordinate_the_same_candidate_with_the_pk(
    tmp_path,
    monkeypatch,
    postgres_session_factory: sessionmaker[Session],
) -> None:
    storage = LocalArtifactStorage(
        str(tmp_path / "artifacts"),
        packfile_max_bytes=1024 * 1024,
    )
    monkeypatch.setattr(
        "webarchiver.storage.shared.build_artifact_storage",
        lambda: storage,
    )
    with postgres_session_factory() as setup:
        setup.add(SiteAiPackage(id=0, is_active=True))
        setup.flush()
        url = get_or_create_url(setup, "https://example.test/concurrent")
        artifact = store_artifact(setup, b"concurrent", "text/plain")
        content_type_id = content_type_codes.get_or_create(setup, "text/plain")
        setup.flush()
        intent = CaptureWriteIntent(
            capture_kind="get",
            url_id=int(url.id),
            response_artifact_id=int(artifact.id),
            content_type_code=content_type_id,
            http_status=200,
        )
        setup.commit()

    seed = CaptureIdParts(321, 0, 42)
    start = Barrier(2)
    result_lock = Lock()
    results = []
    failures: list[BaseException] = []

    def write() -> None:
        try:
            with postgres_session_factory() as db:
                start.wait(timeout=5)
                result = insert_capture(db, seed=seed, intent=intent)
                db.commit()
                with result_lock:
                    results.append(result)
        except BaseException as failure:  # surfaced below with its original type
            with result_lock:
                failures.append(failure)

    workers = [Thread(target=write, daemon=True) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=10)

    assert not any(worker.is_alive() for worker in workers)
    assert failures == []
    assert len(results) == 2
    assert {result.parts.duration_tick for result in results} == {42, 43}
    assert {result.collision_count for result in results} == {0, 1}
    assert {
        (result.parts.finished_project_second, result.parts.generator_slot)
        for result in results
    } == {(321, 0)}

    with postgres_session_factory() as verify:
        stored_ids = {
            int(value)
            for (value,) in verify.query(GetCapture.id)
            .filter(GetCapture.id.in_([result.capture_id for result in results]))
            .all()
        }
    assert stored_ids == {result.capture_id for result in results}
