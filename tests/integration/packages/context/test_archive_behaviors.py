from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
import gzip
from threading import Barrier

import pytest
import httpx
from sqlalchemy import func, select

from site_package_sdk import ArchiveStoreResult, FetchedResponse

from aichiver.archive.writer import CaptureWriter
from aichiver.infra.http import DirectHttpClient
from aichiver.db.models import Artifact, GetCapture, PostCapture, SiteAiPackage
from aichiver.packages.context.archive import DirectArchive
from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.archive.artifacts.shared import store_artifact
from aichiver.http_content_encoding import ContentDecodingError

pytestmark = pytest.mark.integration


@pytest.fixture
def archive(postgres_session, tmp_path):
    storage = LocalArtifactStorage(tmp_path / "artifacts", packfile_max_bytes=1 << 20)
    postgres_session.add(SiteAiPackage(id=0))
    postgres_session.flush()
    return DirectArchive(
        postgres_session, storage=storage,
    )


def _response(**changes):
    original = FetchedResponse(
        requested_url="https://archive.example/resource", request_method="GET",
        request_body=None, request_content_type=None,
        body=b"stable", status_code=200, content_type="text/plain",
        final_url="https://archive.example/resource",
    )
    return replace(original, **changes)


def test_invalid_external_content_type_archives_exact_body_as_unknown(archive):
    header = "image/gif, image/gif"
    body = b"\x00\xfforiginal response\n"
    def respond(request):
        return httpx.Response(200, headers={"Content-Type": header}, stream=httpx.ByteStream(body), request=request)
    with httpx.Client(transport=httpx.MockTransport(respond)) as raw:
        response = DirectHttpClient(raw).get("https://archive.example/resource")
    stored = archive.store(response, if_changed=True)
    replay = archive.read(url=response.requested_url, capture=stored.capture)
    assert response.headers["content-type"] == header
    assert response.content_type is None
    assert replay.body == body
    assert replay.content_type == "application/octet-stream"
    assert replay.status_code == 200
    assert archive.store(response, if_changed=True) == ArchiveStoreResult(stored.capture, created=False)


@pytest.mark.parametrize("payload", [b"", b"\x00\xffsource bytes\n"])
def test_artifact_readback_needs_no_capture_or_network(postgres_session, tmp_path, payload):
    storage = LocalArtifactStorage(tmp_path / "artifacts", packfile_max_bytes=1 << 20)
    archive = DirectArchive(postgres_session, storage=storage)
    first = store_artifact(postgres_session, payload, storage=storage)
    repeated = store_artifact(postgres_session, payload, storage=storage)
    postgres_session.flush()
    postgres_session.expire_all()

    assert archive.read_artifact(first.id) == payload
    assert first.id == repeated.id
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 0
    with pytest.raises(LookupError, match="does not exist"):
        archive.read_artifact(-1)


def test_unchanged_capture_ignores_transient_response_metadata(archive, postgres_session):
    response = _response()
    first = archive.store(response, if_changed=True)
    repeated = archive.store(replace(
        response,
        headers={"X-Transient": "different"},
        cookies=({"name": "session", "value": "different"},),
        finished_at=response.finished_at + timedelta(seconds=60),
        elapsed_ns=123_456_789,
    ), if_changed=True)
    assert first.created
    assert repeated == ArchiveStoreResult(first.capture, created=False)
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 1
    assert postgres_session.scalar(select(func.count(Artifact.id))) == 1


@pytest.mark.parametrize("changes", (
    {"body": b"changed"},
    {"status_code": 206},
    {"content_type": "text/html"},
    {"content_encoding": "identity"},
    {"final_url": "https://cdn.archive.example/final"},
))
def test_changed_bytes_or_persisted_metadata_create_a_capture(archive, postgres_session, changes):
    first = archive.store(_response(), if_changed=True)
    second = archive.store(_response(**changes), if_changed=True)
    assert first.created and second.created
    assert second.capture != first.capture
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 2


def test_changed_response_hashes_its_body_once(archive, monkeypatch):
    from aichiver.archive import writer
    from aichiver.archive.artifacts import shared

    first = archive.store(_response(), if_changed=True)
    hashed = []
    content_key = writer.artifact_content_key

    def tracked_content_key(data):
        hashed.append(data)
        return content_key(data)

    monkeypatch.setattr(writer, "artifact_content_key", tracked_content_key)
    monkeypatch.setattr(shared, "artifact_content_key", tracked_content_key)
    second = archive.store(_response(body=b"changed"), if_changed=True)

    assert second.created and second.capture != first.capture
    assert hashed == [b"changed"]
    assert archive.read(url="https://archive.example/resource", capture=second.capture).body == b"changed"


def test_multipart_wire_boundaries_are_preserved_as_distinct_entities(archive):
    def response(boundary):
        return _response(
            body=(
                f"--{boundary}\r\n"
                'Content-Disposition: form-data; name="value"\r\n\r\n'
                f"stable\r\n--{boundary}--\r\n"
            ).encode(),
            content_type=f"multipart/form-data; boundary={boundary}",
        )
    first = archive.store(response("wire-one"), if_changed=True)
    second = archive.store(response("wire-two"), if_changed=True)
    assert second.created and second.capture != first.capture
    replay = archive.read(url="https://archive.example/resource", capture=first.capture)
    assert replay.body == response("wire-one").body
    assert replay.content_type == 'multipart/form-data; boundary="wire-one"'


@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize("valid", [False, True])
def test_encoded_entity_is_archived_exactly_and_only_decoded_on_request(archive, method, valid):
    original = b'<html><p>page</p></html>\x00\xff'
    entity = gzip.compress(original) if valid else original
    response = _response(
        request_method=method, request_body=b"query" if method == "POST" else None,
        request_content_type="text/plain" if method == "POST" else None,
        body=entity, content_type="text/html", content_encoding="gzip",
    )
    stored = archive.store(response, if_changed=True)
    archive._session.expire_all()
    saved = archive.read(url=response.requested_url, capture=stored.capture)
    assert saved.body == entity and saved.content_encoding == "gzip"
    assert saved.content_type == "text/html"
    assert archive.store(response, if_changed=True) == ArchiveStoreResult(stored.capture, created=False)
    if valid:
        assert saved.decoded_body() == original
    else:
        with pytest.raises(ContentDecodingError):
            saved.decoded_body()


def test_post_deduplication_tracks_each_exact_request_identity(archive, postgres_session):
    response = _response(
        request_method="POST", request_body=b'{"id":1}',
        request_content_type="application/json",
    )
    first = archive.store(response, if_changed=True)
    another_request = archive.store(replace(response, request_body=b'{"id":2}'), if_changed=True)
    repeated = archive.store(response, if_changed=True)
    assert first.created and another_request.created
    assert first.capture != another_request.capture
    assert repeated == ArchiveStoreResult(first.capture, created=False)
    assert postgres_session.scalar(select(func.count(PostCapture.id))) == 2


def test_unconditional_write_and_conditional_write_use_the_same_normalization(archive, postgres_session):
    first = archive.store(_response()).capture
    same = archive.store(_response(), if_changed=True)
    assert same == ArchiveStoreResult(first, created=False)
    second = archive.store(_response()).capture
    assert second != first
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 2


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_concurrent_conditional_writes_create_one_capture(
    postgres_session_factory, tmp_path, method,
):
    with postgres_session_factory() as db:
        db.add(SiteAiPackage(id=0))
        db.commit()
    storage = LocalArtifactStorage(tmp_path / "artifacts", packfile_max_bytes=1 << 20)
    barrier = Barrier(2)
    response = _response(
        request_method=method,
        request_body=b"request" if method == "POST" else None,
        request_content_type="text/plain" if method == "POST" else None,
    )

    def write():
        with postgres_session_factory() as db:
            writer = CaptureWriter(
                db, storage=storage,
            )
            barrier.wait(timeout=5)
            result = writer.store(response, if_changed=True)
            db.commit()
            return result

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(write) for _ in range(2)]
        results = [future.result(timeout=10) for future in futures]
    assert sorted(result.created for result in results) == [False, True]
    assert results[0].capture == results[1].capture
    with postgres_session_factory() as db:
        model = GetCapture if method == "GET" else PostCapture
        assert db.scalar(select(func.count(model.id))) == 1
