from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
import gzip
from threading import Barrier

import pytest
import httpx
from sqlalchemy import func, select

from site_package_sdk import ArchiveStoreResult, DefaultSiteScript, FetchedResponse, UrlKind
from tests.helpers.sdk_host import sdk_call

from aichiver.archive.writer import CaptureWriter
from aichiver.archive.replay.capture_lookup import ReplayStorageError
from aichiver.infra.http import DirectHttpClient
from aichiver.db.models import Artifact, GetCapture, PostCapture, SiteAiPackage
from aichiver.packages.context.archive import DirectArchive
from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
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
        with DirectHttpClient(raw).operation(None) as client:
            response = client.get("https://archive.example/resource")
    stored = archive.store(response, if_changed=True)
    replay = archive.read(url=response.requested_url, capture=stored.capture)
    assert response.headers["content-type"] == header
    assert response.content_type is None
    assert replay.body == body
    assert replay.content_type == "application/octet-stream"
    assert replay.status_code == 200
    assert archive.store(response, if_changed=True) == ArchiveStoreResult(stored.capture, created=False)


@pytest.mark.parametrize("header_lines, declared, rendered_type", [
    ([], None, "text/html"),
    (["unknown/unknown"], "unknown/unknown", "text/html"),
    (["*/*"], "*/*", "text/html"),
    (["text/html; charset=a; charset=b"], None, "text/html"),
    (["text/html; charset=Shift_JIS", "text/html"], 'text/html; charset="Shift_JIS"', 'text/html; charset="Shift_JIS"'),
    (["text/html", "text/html; charset=Shift_JIS"], "text/html", "text/html"),
    (["text/html; charset=Shift_JIS", "text/html; charset=Shift_JIS"], 'text/html; charset="Shift_JIS"', 'text/html; charset="Shift_JIS"'),
])
def test_http_page_kind_survives_archive_read_and_default_render(
    archive, postgres_session, header_lines, declared, rendered_type,
):
    body = '<html><head><meta charset="Shift_JIS"></head><body>日本語</body></html>'.encode("cp932")

    def respond(request):
        return httpx.Response(
            200, headers=[("Content-Type", value) for value in header_lines],
            stream=httpx.ByteStream(body), request=request,
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as raw:
        with DirectHttpClient(raw).operation(None) as client:
            response = client.get("https://archive.example/page")
    assert response.content_type == declared
    assert response.url_kind == UrlKind.PAGE
    assert response.effective_mime_type == "text/html"
    assert response.headers.get("content-type") == (", ".join(header_lines) if header_lines else None)

    stored = archive.store(response)
    postgres_session.expire_all()
    assert postgres_session.get(GetCapture, stored.capture.id).url_kind == UrlKind.PAGE
    saved = archive.read(url=response.requested_url, capture=stored.capture)
    assert saved.url_kind == UrlKind.PAGE
    assert saved.content_type == (declared or "application/octet-stream")
    assert saved.body == body
    with sdk_call({"archive.read": archive.read}):
        rendered = DefaultSiteScript().render(response.requested_url, stored.capture)
    assert rendered.media_type == rendered_type
    assert rendered.body == body
    assert rendered.status_code == 200


@pytest.mark.parametrize("content_type, body", [
    ("text/css", b'body{background:url("/image.png")}'),
    ("application/x-javascript", b'import "/dependency.js";'),
])
def test_duplicate_resource_content_type_is_preserved_through_archive_read(archive, content_type, body):
    def respond(request):
        return httpx.Response(
            200, headers=[("Content-Type", content_type), ("Content-Type", content_type)],
            stream=httpx.ByteStream(body), request=request,
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as raw:
        with DirectHttpClient(raw).operation(None) as client:
            response = client.get("https://archive.example/resource")
    assert response.url_kind == UrlKind.RESOURCE
    assert response.headers["content-type"] == f"{content_type}, {content_type}"
    stored = archive.store(response)
    archive._session.expire_all()
    saved = archive.read(url=response.requested_url, capture=stored.capture)
    assert saved.content_type == content_type
    assert saved.url_kind == UrlKind.RESOURCE
    assert saved.body == body


@pytest.mark.parametrize("payload", [b"", b"\x00\xffsource bytes\n"])
def test_artifact_readback_needs_no_capture_or_network(postgres_session, tmp_path, payload):
    storage = LocalArtifactStorage(tmp_path / "artifacts", packfile_max_bytes=1 << 20)
    archive = DirectArchive(postgres_session, storage=storage)
    first = archive.store_artifact(payload)
    repeated = archive.store_artifact(payload)
    postgres_session.flush()
    postgres_session.expire_all()

    assert archive.read_artifact(first) == payload
    assert first == repeated
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 0
    with pytest.raises(LookupError, match="does not exist"):
        archive.read_artifact(-1)


@pytest.mark.parametrize("damage", ["overwrite", "truncate", "delete"])
def test_artifact_reads_reject_corrupt_or_missing_retained_bytes(postgres_session, tmp_path, damage):
    storage = LocalArtifactStorage(tmp_path / "artifacts", packfile_max_bytes=1 << 20)
    archive = DirectArchive(postgres_session, storage=storage)
    payload = b"retained artifact bytes"
    artifact_id = archive.store_artifact(payload)
    postgres_session.commit()
    artifact = postgres_session.get(Artifact, artifact_id)
    path = storage.path(artifact.file_id)
    assert archive.read_artifact(artifact_id) == payload
    if damage == "delete":
        path.unlink()
    else:
        with path.open("r+b") as packfile:
            if damage == "overwrite":
                packfile.seek(artifact.offset)
                packfile.write(b"x" * len(payload))
            else:
                packfile.truncate(artifact.offset + len(payload) - 1)
    expected = "digest is invalid" if damage == "overwrite" else "payload is unavailable"
    with pytest.raises(ReplayStorageError, match=expected):
        archive.read_artifact(artifact_id)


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


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_url_kind_only_change_creates_a_capture(archive, postgres_session, method):
    response = _response(
        request_method=method,
        request_body=b"request" if method == "POST" else None,
        request_content_type="text/plain" if method == "POST" else None,
        url_kind=UrlKind.PAGE,
    )
    changed = replace(response, url_kind=UrlKind.RESOURCE)
    first = archive.store(response, if_changed=True)
    second = archive.store(changed, if_changed=True)
    repeated = archive.store(changed, if_changed=True)

    assert first.created and second.created
    assert first.capture != second.capture
    assert repeated == ArchiveStoreResult(second.capture, created=False)
    model = GetCapture if method == "GET" else PostCapture
    assert postgres_session.scalar(select(func.count(model.id))) == 2

    postgres_session.expire_all()
    first_saved = archive.read(url=response.requested_url, capture=first.capture)
    second_saved = archive.read(url=response.requested_url, capture=second.capture)
    assert first_saved.url_kind == UrlKind.PAGE
    assert second_saved.url_kind == UrlKind.RESOURCE
    assert first_saved.body == second_saved.body == response.body
    assert replace(first_saved, url_kind=UrlKind.RESOURCE) == second_saved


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
