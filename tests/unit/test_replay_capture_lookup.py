from datetime import UTC, datetime

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from webarchiver.artifact_identity import artifact_content_key
from webarchiver.db.models import (
    Artifact,
    ArtifactFile,
    ContentTypeCode,
    GetCapture,
    PostCapture,
    SiteAiPackage,
)
from webarchiver.replay import capture_lookup
from webarchiver.request_identity import NormalizedRequestIdentity
from webarchiver.storage.shared import get_or_create_post_url, get_or_create_url


@pytest.fixture
def db(postgres_database_engine: Engine) -> Session:
    with Session(postgres_database_engine) as session:
        session.add_all(
            [
                SiteAiPackage(id=0, is_active=True),
                ContentTypeCode(name="application/octet-stream"),
            ]
        )
        session.commit()
        yield session


def _artifact(db: Session, payload: bytes, *, offset: int) -> Artifact:
    file_row = db.get(ArtifactFile, 1)
    if file_row is None:
        file_row = ArtifactFile(id=1, written_bytes=10_000)
        db.add(file_row)
        db.flush()
    row = Artifact(
        file_id=1,
        offset=offset,
        content_key=artifact_content_key(payload),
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
    http_status: int = 200,
    is_deleted: bool = False,
) -> GetCapture:
    url_row = get_or_create_url(db, url)
    artifact = _artifact(db, payload, offset=capture_id * 100)
    finished_at = datetime.fromtimestamp(timestamp, tz=UTC)
    capture = GetCapture(
        id=capture_id,
        url_id=url_row.id,
        artifact_id=artifact.id,
        content_type_code=1,
        http_status=http_status,
        started_at=finished_at,
        finished_at=finished_at,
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


def test_response_content_type_preserves_persisted_boundary_marker(db: Session) -> None:
    content_type = ContentTypeCode(name="text/html; charset=utf-8; boundary")
    db.add(content_type)
    db.flush()
    capture = _get_capture(
        db,
        "https://example.com/framed",
        capture_id=1,
        timestamp=100,
        payload=b"framed",
    )
    capture.content_type_code = content_type.id
    db.commit()
    selection = capture_lookup.nearest_get_capture(
        db,
        "https://example.com/framed",
        100,
    )

    assert selection is not None
    assert capture_lookup.response_content_type(db, selection) == (
        "text/html; charset=utf-8; boundary"
    )


def test_get_lookup_excludes_deleted_capture_and_artifact_rows(db: Session) -> None:
    _get_capture(db, "https://example.com/page", capture_id=1, timestamp=10, payload=b"ok")
    deleted = _get_capture(
        db,
        "https://example.com/page",
        capture_id=2,
        timestamp=12,
        payload=b"deleted",
        is_deleted=True,
    )
    artifact_deleted = _get_capture(
        db,
        "https://example.com/page",
        capture_id=3,
        timestamp=13,
        payload=b"artifact-deleted",
    )
    db.get(Artifact, artifact_deleted.artifact_id).is_deleted = True
    db.commit()

    records = capture_lookup.get_capture_records(db, "https://example.com/page")

    assert [item.capture.id for item in records] == [1]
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
    captured_at = datetime.fromtimestamp(100, tz=UTC)
    db.add(
        PostCapture(
            id=8,
            url_id=post_url.id,
            request_artifact_id=request_artifact.id,
            response_artifact_id=response_artifact.id,
            content_type_code=1,
            http_status=201,
            started_at=captured_at,
            finished_at=captured_at,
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


def test_request_content_key_hit_is_reused_without_byte_comparison(db: Session, monkeypatch) -> None:
    persisted = b"original"
    requested = b"collisio"
    artifact = _artifact(db, persisted, offset=100)
    monkeypatch.setattr(
        capture_lookup,
        "build_artifact_storage",
        lambda: pytest.fail("content-key lookup must not read the packfile"),
    )
    monkeypatch.setattr(
        capture_lookup,
        "artifact_content_key",
        lambda _body: artifact.content_key,
    )

    assert capture_lookup._exact_request_artifact(db, requested) == artifact


def test_exact_request_artifact_does_not_revalidate_persisted_bytes(db: Session, monkeypatch) -> None:
    body = b"expected"
    artifact = _artifact(db, body, offset=100)
    monkeypatch.setattr(
        capture_lookup,
        "build_artifact_storage",
        lambda: pytest.fail("content-key lookup must not read the packfile"),
    )

    assert capture_lookup._exact_request_artifact(db, body) == artifact
