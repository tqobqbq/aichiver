from datetime import UTC, datetime

import pytest
import xxhash
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from webarchiver.db.bootstrap import ensure_codebooks
from webarchiver.db.enums import CaptureStatus, ScriptStatus
from webarchiver.db.models import (
    Artifact,
    ArtifactFile,
    CrawlerScript,
    GetCapture,
    PostCapture,
    RequestBody,
)
from webarchiver.db.session import Base
from webarchiver.replay import capture_lookup
from webarchiver.request_identity import NormalizedRequestIdentity
from webarchiver.storage.shared import get_or_create_post_url, get_or_create_url


@pytest.fixture
def db() -> Session:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = Session(engine)
    ensure_codebooks(session)
    session.add(CrawlerScript(id=1, script_path="domain/test.py", status=ScriptStatus.ACTIVE, is_active=True))
    session.commit()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _artifact(db: Session, payload: bytes, *, offset: int) -> Artifact:
    file_row = db.get(ArtifactFile, 1)
    if file_row is None:
        file_row = ArtifactFile(id=1, written_bytes=10_000)
        db.add(file_row)
        db.flush()
    row = Artifact(
        file_id=1,
        offset=offset,
        size_bytes=len(payload),
        content_hash=xxhash.xxh3_128_hexdigest(payload),
        is_deleted=False,
    )
    db.add(row)
    db.flush()
    return row


def _get_capture(
    db: Session,
    url: str,
    *,
    capture_id: int,
    timestamp: int,
    payload: bytes,
    status: CaptureStatus = CaptureStatus.COMPLETED,
    http_status: int = 200,
    is_deleted: bool = False,
) -> GetCapture:
    url_row = get_or_create_url(db, url)
    artifact = _artifact(db, payload, offset=capture_id * 100)
    capture = GetCapture(
        id=capture_id,
        url_id=url_row.id,
        script_id=1,
        artifact_id=artifact.id,
        status=status,
        http_status=http_status,
        final_url=url,
        finished_at=datetime.fromtimestamp(timestamp, tz=UTC),
        is_deleted=is_deleted,
    )
    db.add(capture)
    db.commit()
    return capture


def test_nearest_get_uses_distance_then_older_then_smaller_id(db: Session) -> None:
    _get_capture(db, "https://example.com/page", capture_id=4, timestamp=110, payload=b"newer")
    _get_capture(db, "https://example.com/page", capture_id=3, timestamp=90, payload=b"older")
    _get_capture(db, "https://example.com/page", capture_id=2, timestamp=90, payload=b"older-same-second")

    selected = capture_lookup.nearest_get_capture(db, "https://example.com/page", 100)

    assert selected is not None
    assert selected.capture.id == 2
    assert selected.capture_second == 90
    assert selected.candidate_count == 3


def test_nearest_get_handles_targets_outside_history_and_http_error_responses(db: Session) -> None:
    first = _get_capture(
        db,
        "https://example.com/page",
        capture_id=1,
        timestamp=100,
        payload=b"first",
        http_status=503,
    )
    last = _get_capture(
        db,
        "https://example.com/page",
        capture_id=2,
        timestamp=200,
        payload=b"last",
    )

    assert capture_lookup.nearest_get_capture(db, "https://example.com/page", 1).capture.id == first.id
    assert capture_lookup.nearest_get_capture(db, "https://example.com/page", 999).capture.id == last.id
    assert capture_lookup.nearest_get_capture(db, "https://example.com/page", 100).capture.http_status == 503


def test_get_lookup_excludes_unsettled_deleted_and_artifactless_rows(db: Session) -> None:
    completed = _get_capture(db, "https://example.com/page", capture_id=1, timestamp=10, payload=b"ok")
    pending = _get_capture(
        db,
        "https://example.com/page",
        capture_id=2,
        timestamp=11,
        payload=b"pending",
        status=CaptureStatus.PENDING,
    )
    deleted = _get_capture(
        db,
        "https://example.com/page",
        capture_id=3,
        timestamp=12,
        payload=b"deleted",
        is_deleted=True,
    )
    artifact_deleted = _get_capture(
        db,
        "https://example.com/page",
        capture_id=4,
        timestamp=13,
        payload=b"artifact-deleted",
    )
    db.get(Artifact, artifact_deleted.artifact_id).is_deleted = True
    db.add(
        GetCapture(
            id=5,
            url_id=completed.url_id,
            script_id=1,
            artifact_id=None,
            status=CaptureStatus.COMPLETED,
            finished_at=datetime.fromtimestamp(12, tz=UTC),
            is_deleted=False,
        )
    )
    db.commit()

    records = capture_lookup.get_capture_records(db, "https://example.com/page")

    assert [item.capture.id for item in records] == [1]
    assert pending.status == CaptureStatus.PENDING
    assert deleted.is_deleted is True


def test_equivalent_idna_and_unicode_rows_are_merged_before_selection(db: Session) -> None:
    _get_capture(db, "https://xn--bcher-kva.example/%C3%BCber", capture_id=1, timestamp=10, payload=b"ascii")
    _get_capture(db, "https://bücher.example/über", capture_id=2, timestamp=20, payload=b"unicode")

    records = capture_lookup.get_capture_records(db, "https://bücher.example/über")

    assert {item.capture.id for item in records} == {1, 2}
    assert capture_lookup.nearest_get_capture(db, "https://bücher.example/über", 19).capture.id == 2


def test_post_lookup_requires_exact_content_type_and_verified_body_bytes(db: Session, monkeypatch) -> None:
    body = b'{"query":"alpha"}'
    response = b'{"result":1}'
    request_artifact = _artifact(db, body, offset=100)
    response_artifact = _artifact(db, response, offset=200)
    post_url = get_or_create_post_url(
        db,
        "https://example.com/search",
        request_content_type="application/json",
    )
    request_body = RequestBody(
        artifact_id=request_artifact.id,
        request_content_type_code=post_url.request_content_type_code,
    )
    db.add(request_body)
    db.flush()
    db.add(
        PostCapture(
            id=8,
            url_id=post_url.id,
            script_id=1,
            request_body_id=request_body.id,
            response_artifact_id=response_artifact.id,
            status=CaptureStatus.COMPLETED,
            http_status=201,
            final_url=post_url.original_url,
            finished_at=datetime.fromtimestamp(100, tz=UTC),
            is_deleted=False,
        )
    )
    db.commit()
    storage = type(
        "Storage",
        (),
        {
            "get_bytes": lambda _self, key: {
                request_artifact.storage_path: body,
                response_artifact.storage_path: response,
            }[key]
        },
    )()
    monkeypatch.setattr(capture_lookup, "build_artifact_storage", lambda: storage)

    selected = capture_lookup.nearest_post_capture(
        db,
        post_url.original_url,
        NormalizedRequestIdentity("application/json", body),
        100,
    )
    wrong_bytes = capture_lookup.nearest_post_capture(
        db,
        post_url.original_url,
        NormalizedRequestIdentity("application/json", b'{"query":"beta"}'),
        100,
    )
    wrong_type = capture_lookup.nearest_post_capture(
        db,
        post_url.original_url,
        NormalizedRequestIdentity("text/plain", body),
        100,
    )

    assert selected is not None
    assert selected.kind == "post"
    assert selected.capture.id == 8
    assert capture_lookup.read_selection_bytes(selected) == response
    assert wrong_bytes is None
    assert wrong_type is None


def test_request_hash_collision_is_rejected_by_byte_comparison(db: Session, monkeypatch) -> None:
    persisted = b"original"
    requested = b"collisio"
    artifact = _artifact(db, persisted, offset=100)
    monkeypatch.setattr(
        capture_lookup,
        "build_artifact_storage",
        lambda: type("Storage", (), {"get_bytes": lambda _self, _key: persisted})(),
    )
    monkeypatch.setattr(capture_lookup.xxhash, "xxh3_128_hexdigest", lambda _body: artifact.content_hash)

    assert capture_lookup._exact_request_artifact(db, requested) is None


def test_corrupt_request_artifact_is_a_local_storage_error(db: Session, monkeypatch) -> None:
    body = b"expected"
    _artifact(db, body, offset=100)
    monkeypatch.setattr(
        capture_lookup,
        "build_artifact_storage",
        lambda: type("Storage", (), {"get_bytes": lambda _self, _key: b"corrupt!"})(),
    )

    with pytest.raises(capture_lookup.ReplayStorageError, match="request body is corrupt"):
        capture_lookup._exact_request_artifact(db, body)
