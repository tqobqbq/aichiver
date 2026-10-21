from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import gzip
from threading import Barrier

import pytest
from sqlalchemy import func, select, text

from site_package_sdk import FetchedResponse

from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.archive.replay import capture_lookup
from aichiver.archive.writer import CaptureWriter
from aichiver.db.models import GetCapture, GetUrl, SiteAiPackage
from aichiver.packages.context.archive import DirectArchive


def _response(**changes):
    return replace(
        FetchedResponse(
            requested_url="https://observer.example/article",
            request_method="GET",
            request_body=None,
            request_content_type=None,
            body=b"current text",
            content_type="text/plain",
            status_code=200,
            final_url="https://observer.example/article",
        ),
        **changes,
    )


def _increment(db, *, url_id, body, content_type, status_code):
    assert db.in_nested_transaction()
    assert db.scalar(select(GetCapture.id).where(GetCapture.url_id == url_id).limit(1)) is not None
    db.execute(text("UPDATE observer_counter SET amount = amount + 1"))


def _count(db):
    return db.scalar(text("SELECT amount FROM observer_counter"))


@pytest.fixture
def observer_storage(postgres_session, tmp_path):
    postgres_session.add(SiteAiPackage(id=0))
    postgres_session.execute(text("CREATE TABLE observer_counter (amount INTEGER NOT NULL)"))
    postgres_session.execute(text("INSERT INTO observer_counter VALUES (0)"))
    postgres_session.commit()
    return LocalArtifactStorage(tmp_path / "artifacts", packfile_max_bytes=1 << 20)


def _archive(db, storage, observer=_increment):
    return DirectArchive(
        db,

        storage=storage,
        capture_observer=observer,
    )


def test_only_new_gets_with_known_status_notify_the_observer(postgres_session, observer_storage):
    archive = _archive(postgres_session, observer_storage)
    first = archive.store(_response(), if_changed=True)
    same = archive.store(_response(headers={"X-Transient": "changed"}), if_changed=True)
    archive.store(_response(
        request_method="POST", request_body=b"query", request_content_type="text/plain"
    )).capture
    archive.store(_response(status_code=None)).capture

    assert first.created and not same.created
    assert same.capture == first.capture
    assert _count(postgres_session) == 1
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 2


def test_changed_and_unconditional_captures_each_supply_one_observation(postgres_session, observer_storage):
    archive = _archive(postgres_session, observer_storage)
    archive.store(_response(), if_changed=True)
    archive.store(_response(body=b"new text"), if_changed=True)
    archive.store(_response(body=b"new text")).capture
    assert _count(postgres_session) == 3
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 3


def test_observer_receives_entity_content_in_the_same_session(postgres_session, observer_storage):
    received = []

    def observe(db, *, url_id, body, content_type, status_code):
        assert db is postgres_session
        assert db.in_nested_transaction()
        capture_id = db.scalar(select(GetCapture.id).where(GetCapture.url_id == url_id))
        selection = capture_lookup.capture_selection(db, capture_kind="get", capture_id=capture_id)
        assert selection is not None
        assert capture_lookup.read_selection_bytes(selection, storage=observer_storage) == body
        assert selection.response_content_type == content_type
        assert selection.capture.http_status == status_code
        received.append((body, content_type, status_code))
        _increment(db, url_id=url_id, body=body, content_type=content_type, status_code=status_code)

    archive = _archive(postgres_session, observer_storage, observe)
    archive.store(_response(
        body=b"--wire-boundary\r\nContent-Type: text/plain\r\n\r\ntext\r\n--wire-boundary--\r\n",
        content_type="multipart/mixed; boundary=wire-boundary",
    )).capture
    assert len(received) == 1
    assert b"wire-boundary" in received[0][0]
    assert received[0][1:] == ('multipart/mixed; boundary="wire-boundary"', 200)
    assert _count(postgres_session) == 1


def test_observer_decodes_copies_and_skips_invalid_encoding(postgres_session, observer_storage):
    bodies = []
    archive = _archive(postgres_session, observer_storage, lambda db, **values: bodies.append(values["body"]))
    original = b"page text"
    entity = gzip.compress(original)
    first = archive.store(_response(body=entity, content_encoding="gzip"))
    second = archive.store(_response(body=original, content_encoding="gzip"))
    assert bodies == [original]
    assert archive.read(url="https://observer.example/article", capture=first.capture).body == entity
    assert archive.read(url="https://observer.example/article", capture=second.capture).body == original


def test_observer_failure_rolls_back_capture_and_its_statistics(postgres_session, observer_storage):
    def fail(db, **observation):
        _increment(db, **observation)
        raise RuntimeError("observer failed")

    archive = _archive(postgres_session, observer_storage, fail)
    # The caller's earlier work remains outside the Capture savepoint.
    postgres_session.execute(text("UPDATE observer_counter SET amount = 5"))
    with pytest.raises(RuntimeError, match="observer failed"):
        archive.store(_response()).capture
    assert _count(postgres_session) == 5
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 0
    assert postgres_session.scalar(select(func.count(GetUrl.id))) == 0
    postgres_session.commit()
    assert _count(postgres_session) == 5


def test_root_rollback_and_retry_leave_one_committed_observation(postgres_session, observer_storage):
    archive = _archive(postgres_session, observer_storage)
    assert archive.store(_response(), if_changed=True).created
    assert _count(postgres_session) == 1
    postgres_session.rollback()
    assert _count(postgres_session) == 0
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 0

    assert archive.store(_response(), if_changed=True).created
    assert not archive.store(_response(), if_changed=True).created
    postgres_session.commit()
    assert _count(postgres_session) == 1
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 1


def test_concurrent_repeated_capture_contributes_once(postgres_session_factory, observer_storage):
    barrier = Barrier(2)

    def store():
        with postgres_session_factory() as db:
            writer = CaptureWriter(
                db,
                        storage=observer_storage,
                capture_observer=_increment,
            )
            barrier.wait(timeout=5)
            stored = writer.store(_response(), if_changed=True)
            db.commit()
            return stored

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(store) for _ in range(2)]
        results = [future.result(timeout=15) for future in futures]
    assert sorted(result.created for result in results) == [False, True]
    assert results[0].capture == results[1].capture
    with postgres_session_factory() as db:
        assert _count(db) == 1
        assert db.scalar(select(func.count(GetCapture.id))) == 1
