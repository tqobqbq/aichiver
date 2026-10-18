from __future__ import annotations

from datetime import timedelta
from threading import Barrier, Lock, Thread

import pytest
from sqlalchemy.orm import Session, sessionmaker

from site_package_sdk import FetchedResponse
from aichiver.archive.writer import CaptureWriter
from aichiver.archive.replay.capture_lookup import capture_selection, ReplayGraphError
from aichiver.archive.persistence import (
    CaptureWriteIntent,
    insert_capture,
)
from aichiver.capture_identity import (
    CaptureIdParts,
    pack_capture_id,
    unpack_capture_id,
)
from aichiver.db.codebooks import content_type_code
from aichiver.db.models import (
    Artifact,
    ArtifactFile,
    GetCapture,
    PostCapture,
    SiteAiPackage,
)
from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.db.url_persistence import get_or_create_url
from aichiver.archive.artifacts.shared import store_artifact
from aichiver.time import PROJECT_EPOCH_UTC

pytestmark = [
    pytest.mark.integration,
]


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
    postgres_session: Session,
) -> None:
    storage = LocalArtifactStorage(
        str(tmp_path / "artifacts"),
        packfile_max_bytes=1024 * 1024,
    )
    postgres_session.add(SiteAiPackage(id=0, is_active=True))
    postgres_session.commit()
    writer = CaptureWriter(postgres_session, storage=storage)
    response = FetchedResponse(
        requested_url="https://example.test/archive", request_method="GET",
        request_body=None, request_content_type=None,
        final_url="https://EXAMPLE.TEST:443/archive", status_code=200,
        content_type="text/plain", body=b"same response",
        finished_at=PROJECT_EPOCH_UTC + timedelta(seconds=123, microseconds=456),
        elapsed_ns=420_123_456,
    ).with_content(body=b"transformed response")
    first = writer.store(response).capture
    second = writer.store(response).capture
    first_parts = unpack_capture_id(first.id)
    second_parts = unpack_capture_id(second.id)
    assert first_parts.finished_project_second == second_parts.finished_project_second == 123
    assert first_parts.generator_slot == second_parts.generator_slot == 0
    assert (first_parts.duration_tick, second_parts.duration_tick) == (42, 43)
    first_row = postgres_session.get(GetCapture, first.id)
    second_row = postgres_session.get(GetCapture, second.id)
    assert first_row is not None and second_row is not None
    assert first_row.final_url_override is second_row.final_url_override is None
    assert first_row.url_id == second_row.url_id
    assert first_row.artifact_id == second_row.artifact_id
    selected = capture_selection(postgres_session, capture_kind="get", capture_id=first.id)
    assert selected.original_url == response.requested_url
    assert selected.url.id == first_row.url_id


    postgres_session.commit()

    # Capture FKs are intentionally absent, so PostgreSQL accepts a missing
    # Artifact reference; the application graph proof must still reject it.
    orphan_id = pack_capture_id(124, 0, 42)
    postgres_session.add(
        GetCapture(
            id=orphan_id,
            artifact_id=9_000_000_000_000_000_000,
            url_id=first_row.url_id,
            content_type_code=first_row.content_type_code,
            http_status=200,
        )
    )
    postgres_session.flush()
    with pytest.raises(ReplayGraphError):
        capture_selection(postgres_session, capture_kind="get", capture_id=orphan_id)


    response_artifact = postgres_session.get(Artifact, first_row.artifact_id)
    assert response_artifact is not None
    artifact_file = postgres_session.get(ArtifactFile, response_artifact.file_id)
    assert artifact_file is not None
    artifact_file.written_bytes = (
        response_artifact.offset + response_artifact.size_bytes - 1
    )
    postgres_session.flush()
    with pytest.raises(ReplayGraphError):
        capture_selection(postgres_session, capture_kind="get", capture_id=first.id)


def test_two_postgres_transactions_coordinate_the_same_candidate_with_the_pk(
    tmp_path,
    postgres_session_factory: sessionmaker[Session],
) -> None:
    storage = LocalArtifactStorage(
        str(tmp_path / "artifacts"),
        packfile_max_bytes=1024 * 1024,
    )
    with postgres_session_factory() as setup:
        setup.add(SiteAiPackage(id=0, is_active=True))
        setup.flush()
        url = get_or_create_url(setup, "https://example.test/concurrent")
        artifact = store_artifact(setup, b"concurrent", storage=storage)
        content_type_id = content_type_code(setup, "text/plain")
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
    assert {unpack_capture_id(result).duration_tick for result in results} == {42, 43}
    assert {
        (unpack_capture_id(result).finished_project_second, unpack_capture_id(result).generator_slot)
        for result in results
    } == {(321, 0)}

    with postgres_session_factory() as verify:
        stored_ids = {
            int(value)
            for (value,) in verify.query(GetCapture.id)
            .filter(GetCapture.id.in_(results))
            .all()
        }
    assert stored_ids == set(results)
