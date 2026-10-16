from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import pytest
from sqlalchemy import func, select

from site_package_sdk import ArchiveStoreResult, FetchedResponse

from aichiver.archive.writer import CaptureWriter
from aichiver.db.models import Artifact, GetCapture, PostCapture, SiteAiPackage
from aichiver.packages.context.archive import DirectArchive
from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.archive.artifacts.shared import store_artifact
from aichiver.request_identity import MULTIPART_BOUNDARY

pytestmark = pytest.mark.integration


class _NoHttp:
    def get(self, *_args, **_kwargs):
        raise AssertionError("stored responses must not trigger HTTP GET")

    def post(self, *_args, **_kwargs):
        raise AssertionError("stored responses must not trigger HTTP POST")


@pytest.fixture
def archive(postgres_session, tmp_path):
    storage = LocalArtifactStorage(tmp_path / "artifacts", packfile_max_bytes=1 << 20)
    postgres_session.add(SiteAiPackage(id=0, is_active=True))
    postgres_session.flush()
    return DirectArchive(
        postgres_session, http=_NoHttp(), storage=storage,
    )


def _response(**changes):
    original = FetchedResponse(
        requested_url="https://archive.example/resource", request_method="GET",
        request_body=None, request_content_type=None,
        body=b"stable", status_code=200, content_type="text/plain",
        final_url="https://archive.example/resource",
    )
    return replace(original, **changes)


@pytest.mark.parametrize("payload", [b"", b"\x00\xffsource bytes\n"])
def test_artifact_readback_needs_no_capture_or_network(postgres_session, tmp_path, payload):
    storage = LocalArtifactStorage(tmp_path / "artifacts", packfile_max_bytes=1 << 20)
    archive = DirectArchive(postgres_session, http=_NoHttp(), storage=storage)
    first = store_artifact(postgres_session, payload, storage=storage)
    repeated = store_artifact(postgres_session, payload, storage=storage)
    postgres_session.flush()
    postgres_session.expire_all()

    assert archive.read_artifact(first.id) == payload
    assert first.id == repeated.id
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 0
    with pytest.raises(LookupError, match="does not exist"):
        archive.read_artifact(-1)


@pytest.mark.parametrize("method, body, content_type", (
    ("GET", b"body", None),
    ("GET", b"", "text/plain"),
    ("PUT", b"", None),
))
def test_invalid_capture_request_is_rejected_before_http(archive, method, body, content_type):
    with pytest.raises(ValueError, match="GET without a body or a POST"):
        archive.capture("https://archive.example/", method=method, body=body, content_type=content_type)


def test_unchanged_capture_ignores_transient_response_metadata(archive, postgres_session):
    first = archive.store_response_if_changed(_response())
    repeated = archive.store_response_if_changed(_response(
        headers={"X-Transient": "different"},
        cookies=({"name": "session", "value": "different"},),
    ))
    assert first.created
    assert repeated == ArchiveStoreResult(first.capture, created=False)
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 1
    assert postgres_session.scalar(select(func.count(Artifact.id))) == 1


@pytest.mark.parametrize("changes", (
    {"body": b"changed"},
    {"status_code": 206},
    {"content_type": "text/html"},
    {"final_url": "https://cdn.archive.example/final"},
))
def test_changed_bytes_or_persisted_metadata_create_a_capture(archive, postgres_session, changes):
    first = archive.store_response_if_changed(_response())
    second = archive.store_response_if_changed(_response(**changes))
    assert first.created and second.created
    assert second.capture != first.capture
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 2


def test_changed_response_hashes_its_body_once(archive, monkeypatch):
    from aichiver.archive import writer
    from aichiver.archive.artifacts import shared

    first = archive.store_response_if_changed(_response())
    hashed = []
    content_key = writer.artifact_content_key

    def tracked_content_key(data):
        hashed.append(data)
        return content_key(data)

    monkeypatch.setattr(writer, "artifact_content_key", tracked_content_key)
    monkeypatch.setattr(shared, "artifact_content_key", tracked_content_key)
    second = archive.store_response_if_changed(_response(body=b"changed"))

    assert second.created and second.capture != first.capture
    assert hashed == [b"changed"]
    assert archive.read(url="https://archive.example/resource", capture=second.capture).body == b"changed"


def test_multipart_wire_boundaries_do_not_create_new_versions(archive):
    def response(boundary):
        return _response(
            body=(
                f"--{boundary}\r\n"
                'Content-Disposition: form-data; name="value"\r\n\r\n'
                f"stable\r\n--{boundary}--\r\n"
            ).encode(),
            content_type=f"multipart/form-data; boundary={boundary}",
        )
    first = archive.store_response_if_changed(response("wire-one"))
    second = archive.store_response_if_changed(response("wire-two"))
    assert second == ArchiveStoreResult(first.capture, created=False)
    replay = archive.read(url="https://archive.example/resource", capture=first.capture)
    assert MULTIPART_BOUNDARY.encode() in replay.body
    assert replay.content_type == f'multipart/form-data; boundary="{MULTIPART_BOUNDARY}"'


def test_post_deduplication_tracks_each_exact_request_identity(archive, postgres_session):
    response = _response(
        request_method="POST", request_body=b'{"id":1}',
        request_content_type="application/json",
    )
    first = archive.store_response_if_changed(response)
    another_request = archive.store_response_if_changed(replace(response, request_body=b'{"id":2}'))
    repeated = archive.store_response_if_changed(response)
    assert first.created and another_request.created
    assert first.capture != another_request.capture
    assert repeated == ArchiveStoreResult(first.capture, created=False)
    assert postgres_session.scalar(select(func.count(PostCapture.id))) == 2


def test_unconditional_write_and_conditional_write_use_the_same_normalization(archive, postgres_session):
    first = archive.store_response(_response())
    same = archive.store_response_if_changed(_response())
    assert same == ArchiveStoreResult(first, created=False)
    second = archive.store_response(_response())
    assert second != first
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 2


def test_concurrent_conditional_writes_create_one_capture(
    postgres_session_factory, tmp_path,
):
    with postgres_session_factory() as db:
        db.add(SiteAiPackage(id=0, is_active=True))
        db.commit()
    storage = LocalArtifactStorage(tmp_path / "artifacts", packfile_max_bytes=1 << 20)
    barrier = Barrier(2)

    def write():
        with postgres_session_factory() as db:
            writer = CaptureWriter(
                db, storage=storage,
            )
            barrier.wait(timeout=5)
            result = writer.write_if_changed(_response())
            db.commit()
            return result

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(write) for _ in range(2)]
        results = [future.result(timeout=10) for future in futures]
    assert sorted(result.created for result in results) == [False, True]
    assert results[0].capture == results[1].capture
    with postgres_session_factory() as db:
        assert db.scalar(select(func.count(GetCapture.id))) == 1
