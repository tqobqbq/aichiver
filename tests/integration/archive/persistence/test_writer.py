from __future__ import annotations

import pytest
from sqlalchemy import select, text

from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.db.url_persistence import get_or_create_post_url, get_or_create_url
from aichiver.archive.artifacts.shared import store_artifact
from aichiver.archive.persistence import CAPTURE_MODELS, CapturePersistenceError, insert_capture
from aichiver.capture_identity import CAPTURE_DURATION_MAX, CaptureIdParts, unpack_capture_id
from aichiver.db.codebooks import content_type_code
from aichiver.db.models import GetCapture, PostCapture, SiteAiPackage
from aichiver.time import PROJECT_SECOND_MAX


@pytest.fixture
def committed_values(tmp_path, postgres_session_factory):
    """Commit shared references before testing Capture candidate contention."""

    storage = LocalArtifactStorage(tmp_path / "artifacts", packfile_max_bytes=1 << 20)
    rows = {}
    with postgres_session_factory.begin() as db:
        db.add(SiteAiPackage(id=0))
        db.flush()
        artifact = store_artifact(db, b"capture lock reference", storage=storage)
        text_plain = content_type_code(db, "text/plain")
        for kind in ("get", "post"):
            rows[kind] = []
            for index in range(2):
                address = f"https://example.test/candidate-lock/{kind}/{index}"
                url = (
                    get_or_create_url(db, address)
                    if kind == "get"
                    else get_or_create_post_url(db, address, request_content_type="text/plain")
                )
                values = {
                    "url_id": int(url.id),
                    "content_type_code": text_plain,
                    "http_status": 200,
                }
                if kind == "post":
                    values.update(request_artifact_id=int(artifact.id), response_artifact_id=int(artifact.id))
                else:
                    values["artifact_id"] = int(artifact.id)
                rows[kind].append(values)
    return rows


def _candidate_locks(db):
    # pg_locks exposes signed advisory keys as unsigned OIDs.
    return [tuple(row) for row in db.execute(text(
        "SELECT CASE WHEN classid::bigint >= 2147483648 "
        "THEN classid::bigint - 4294967296 ELSE classid::bigint END, objid::bigint "
        "FROM pg_catalog.pg_locks "
        "WHERE locktype = 'advisory' AND pid = pg_backend_pid() "
        "AND objsubid = 2 AND granted ORDER BY classid, objid"
    ))]


def _lock_key(seed, kind):
    kind_bit = 0 if kind == "get" else CAPTURE_DURATION_MAX + 1
    return -seed.finished_project_second - 1, kind_bit | seed.duration_tick


def _bound_lock_wait(db):
    # Keep a regression to blocking ON CONFLICT bounded while the owner remains
    # uncommitted. Success must not depend on a thread releasing that owner.
    db.execute(text("SET LOCAL lock_timeout = '500ms'"))
    db.execute(text("SET LOCAL statement_timeout = '2s'"))


@pytest.mark.parametrize("kind", ["get", "post"])
def test_uncommitted_candidate_is_skipped_without_waiting(
    postgres_session_factory, committed_values, kind,
):
    seed = CaptureIdParts(321, 0, 42)
    following = CaptureIdParts(321, 0, 43)
    model = GetCapture if kind == "get" else PostCapture
    with postgres_session_factory() as owner, postgres_session_factory() as contender:
        first = insert_capture(owner, seed=seed, model=CAPTURE_MODELS[kind][0], values=committed_values[kind][0])
        assert first == seed.capture_id
        _bound_lock_wait(contender)
        assert contender.get(model, first) is None

        # Different committed URLs keep the callers' row locks independent.
        second = insert_capture(contender, seed=seed, model=CAPTURE_MODELS[kind][0], values=committed_values[kind][1])
        assert unpack_capture_id(second) == following
        assert _candidate_locks(owner) == [_lock_key(seed, kind)]
        assert _candidate_locks(contender) == [_lock_key(following, kind)]
        contender.commit()
        owner.commit()

    with postgres_session_factory() as verify:
        assert list(verify.scalars(select(model.id).order_by(model.id))) == [
            seed.capture_id, following.capture_id,
        ]


@pytest.mark.parametrize("seed", [
    CaptureIdParts(0, 0, 0),
    CaptureIdParts(PROJECT_SECOND_MAX, 0, CAPTURE_DURATION_MAX),
], ids=["zero", "maximum"])
def test_get_and_post_arbitrate_the_same_numeric_id_independently(
    postgres_session_factory, committed_values, seed,
):
    with postgres_session_factory() as get_db, postgres_session_factory() as post_db:
        get_result = insert_capture(get_db, seed=seed, model=GetCapture, values=committed_values["get"][0])
        _bound_lock_wait(post_db)
        post_result = insert_capture(post_db, seed=seed, model=PostCapture, values=committed_values["post"][0])

        assert get_result == post_result == seed.capture_id
        assert _candidate_locks(get_db) == [_lock_key(seed, "get")]
        assert _candidate_locks(post_db) == [_lock_key(seed, "post")]
        post_db.commit()
        get_db.commit()

    with postgres_session_factory() as verify:
        assert verify.get(GetCapture, seed.capture_id) is not None
        assert verify.get(PostCapture, seed.capture_id) is not None


@pytest.mark.parametrize("kind", ["get", "post"])
def test_visible_collisions_acquire_only_the_final_candidate_lock(
    postgres_session_factory, committed_values, kind,
):
    seed = CaptureIdParts(100, 0, 42)
    with postgres_session_factory.begin() as setup:
        for offset in range(3):
            result = insert_capture(setup, seed=seed, model=CAPTURE_MODELS[kind][0], values=committed_values[kind][0])
            assert unpack_capture_id(result) == CaptureIdParts(100, 0, 42 + offset)

    with postgres_session_factory() as db:
        result = insert_capture(db, seed=seed, model=CAPTURE_MODELS[kind][0], values=committed_values[kind][1])
        assert unpack_capture_id(result) == CaptureIdParts(100, 0, 45)
        # CASE must skip lock acquisition for all three already-visible rows;
        # this connection must hold exactly one two-int advisory lock.
        assert _candidate_locks(db) == [_lock_key(unpack_capture_id(result), kind)]
        db.commit()


@pytest.mark.parametrize("kind", ["get", "post"])
def test_savepoint_rollback_releases_candidate_for_another_connection(
    postgres_session_factory, committed_values, kind,
):
    seed = CaptureIdParts(88, 0, 17)
    model = GetCapture if kind == "get" else PostCapture
    with postgres_session_factory() as owner, postgres_session_factory() as contender:
        owner.begin()
        savepoint = owner.begin_nested()
        result = insert_capture(owner, seed=seed, model=CAPTURE_MODELS[kind][0], values=committed_values[kind][0])
        assert unpack_capture_id(result) == seed
        assert _candidate_locks(owner) == [_lock_key(seed, kind)]

        savepoint.rollback()
        assert owner.in_transaction()
        assert owner.get(model, seed.capture_id) is None
        assert _candidate_locks(owner) == []

        _bound_lock_wait(contender)
        reused = insert_capture(contender, seed=seed, model=CAPTURE_MODELS[kind][0], values=committed_values[kind][1])
        assert unpack_capture_id(reused) == seed
        contender.commit()
        owner.rollback()


@pytest.mark.parametrize("kind", ["get", "post"])
def test_busy_maximum_duration_fails_without_carrying_into_slot_or_time(
    postgres_session_factory, committed_values, kind,
):
    seed = CaptureIdParts(PROJECT_SECOND_MAX, 0, CAPTURE_DURATION_MAX)
    model = GetCapture if kind == "get" else PostCapture
    with postgres_session_factory() as owner, postgres_session_factory() as contender:
        insert_capture(owner, seed=seed, model=CAPTURE_MODELS[kind][0], values=committed_values[kind][0])
        _bound_lock_wait(contender)

        with pytest.raises(CapturePersistenceError, match="duration field is exhausted"):
            insert_capture(contender, seed=seed, model=CAPTURE_MODELS[kind][0], values=committed_values[kind][1])

        assert _candidate_locks(contender) == []
        assert list(contender.scalars(select(model.id))) == []
        contender.rollback()
