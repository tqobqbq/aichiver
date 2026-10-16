from __future__ import annotations

from unittest.mock import MagicMock

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from queue import Queue
from threading import Event
from time import monotonic
from types import SimpleNamespace

import pytest
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import IntegrityError

from site_package_sdk import FetchedResponse

from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.archive.writer import CaptureWriter
from aichiver.capture_identity import unpack_capture_id
from aichiver.crawl.learning import term_mining
from aichiver.crawl.learning.label_authority import PageLabelSource
from aichiver.crawl.learning.providers import (
    PageLabelChoice,
    PageLabelDecision,
    ProviderEvidence,
    ProviderProvenance,
)
from aichiver.crawl.learning.review import TopicReviewService
from aichiver.db.models import (
    Artifact,
    GetCapture,
    PostCapture,
    SiteAiPackage,
    TopicPageLabelRecord,
    TopicTermCandidate,
    TopicTermMiningState,
)
from aichiver.extract.document_text import mining_readable_text
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.topic.features import extract_page_features
from aichiver.learning.topic.term_mining import TermMiningParameters, decay_factor, exposure_increment
from aichiver.learning.topic.term_tokens import tokenize_text


_URL = "https://term-capture.example/article"
_BACKGROUND_BODY = (
    b"<main><p>CelestialRose follows ordinary characters through a detailed "
    b"story about friendship, journeys, and the changing seasons.</p>"
    b"<p>The observations describe several memorable scenes and provide "
    b"enough readable primary content for a careful review.</p></main>"
)
_TOPIC_BODY = _BACKGROUND_BODY.replace(
    b"<main>", b"<main><h1>Maria-sama ga Miteru</h1>"
)
_VOCABULARY = KeywordMatcherSnapshot.from_terms(
    version="test", canonical_name="Maria-sama ga Miteru",
)
_observe = partial(term_mining.observe_capture_terms, vocabulary=lambda: _VOCABULARY)


@pytest.fixture
def capture_storage(postgres_session, tmp_path):
    postgres_session.add(SiteAiPackage(id=0, is_active=True))
    postgres_session.commit()
    return LocalArtifactStorage(tmp_path / "artifacts", packfile_max_bytes=1 << 20)


@pytest.fixture
def writer(postgres_session, capture_storage):
    return _writer(postgres_session, capture_storage)


def _writer(db, storage, observer=_observe):
    return CaptureWriter(
        db,
        storage=storage,
        capture_observer=observer,
    )


def _input_units(body=_TOPIC_BODY):
    readable = mining_readable_text(body, "text/html", 200)
    assert readable
    return tokenize_text(readable).units


def _response(**changes):
    return replace(
        FetchedResponse(
            requested_url=_URL,
            request_method="GET",
            request_body=None,
            request_content_type=None,
            body=_TOPIC_BODY,
            status_code=200,
            content_type="text/html; charset=utf-8",
            final_url=_URL,
        ),
        **changes,
    )


def _statistics(db):
    """Snapshot real SQL values without depending on an ORM identity cache."""

    state = db.execute(select(TopicTermMiningState.__table__)).mappings().one_or_none()
    terms = db.execute(
        select(TopicTermCandidate.__table__).order_by(TopicTermCandidate.term)
    ).mappings().all()
    return None if state is None else dict(state), tuple(dict(row) for row in terms)


def _term(db, value="celestialrose"):
    return db.scalar(
        select(TopicTermCandidate)
        .where(TopicTermCandidate.term == value)
        .execution_options(populate_existing=True)
    )


def _label(db, capture, body, *, label, source):
    url_id = db.scalar(select(GetCapture.url_id).where(GetCapture.id == capture.id))
    features = extract_page_features(body.decode())
    return TopicReviewService(storage=MagicMock()).record_page_label(
        db,
        url_id=url_id,
        features=features,
        expected_capture_id=capture.id,
        decision=PageLabelDecision(
            label=label,
            confidence=0.9,
            provenance=ProviderProvenance(
                source=source,
                provider="operator-ui" if source is PageLabelSource.HUMAN else "test-llm",
                model=None if source is PageLabelSource.HUMAN else "test-model",
                prompt_version="page-label-rubric-v1",
            ),
            reason_codes=("reviewed",),
            evidence=(ProviderEvidence(
                code="primary_content",
                excerpt="CelestialRose follows ordinary characters through a detailed story.",
            ),),
        ),
    )


def test_new_get_capture_accumulates_real_text_once(postgres_session, writer):
    first = writer.write_if_changed(_response())
    assert first.created
    # Capture SAVEPOINT release and ordinary ORM flush must not acquire the
    # global statistics lock while the operation can still write more URLs.
    postgres_session.flush()
    assert _statistics(postgres_session) == (None, ())
    unchanged = writer.write_if_changed(_response(headers={"X-Transient": "new"}))
    assert not unchanged.created
    assert unchanged.capture == first.capture
    postgres_session.commit()

    state, terms = _statistics(postgres_session)
    assert state["input_units"] == _input_units()
    assert state["positive_total"] > 0
    assert state["background_total"] == 0
    assert terms
    candidate = _term(postgres_session)
    assert candidate.positive_weight > 0
    assert candidate.background_weight == 0
    before = _statistics(postgres_session)

    assert not writer.write_if_changed(_response()).created
    postgres_session.commit()
    assert _statistics(postgres_session) == before
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 1
    assert postgres_session.scalar(select(func.count(Artifact.id))) == 1


@pytest.mark.parametrize("changes, capture_kind", [
    ({"request_method": "POST", "request_body": b"query", "request_content_type": "text/plain"}, "post"),
    ({"status_code": 404}, "get"),
    ({"status_code": 503}, "get"),
    ({"status_code": 204}, "get"),
    ({"status_code": None}, "get"),
    ({"body": b""}, "get"),
    ({"body": b"\x89PNG\x00binary", "content_type": "image/png"}, "get"),
    ({"body": b"\x00binary", "content_type": "text/plain"}, "get"),
])
def test_ineligible_captures_are_archived_without_term_input(postgres_session, writer, changes, capture_kind):
    capture = writer.write(_response(**changes))
    assert capture.kind == capture_kind
    model = GetCapture if capture_kind == "get" else PostCapture
    assert postgres_session.get(model, capture.id) is not None
    postgres_session.commit()
    assert _statistics(postgres_session) == (None, ())


def test_unavailable_vocabulary_archives_without_term_input(postgres_session, capture_storage):
    observer = partial(term_mining.observe_capture_terms, vocabulary=lambda: None)

    assert _writer(postgres_session, capture_storage, observer).write_if_changed(_response()).created
    postgres_session.commit()

    assert _statistics(postgres_session) == (None, ())
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 1


@pytest.mark.parametrize("settlement", ["rollback", "close"])
@pytest.mark.parametrize("open_savepoints", [False, True])
def test_root_rollback_removes_capture_and_statistics_before_retry(
    postgres_session, writer, settlement, open_savepoints,
):
    assert writer.write_if_changed(_response()).created
    if open_savepoints:
        for term in (b"EnclosingBloom", b"InnermostBloom"):
            postgres_session.begin_nested()
            writer.write(_response(body=_TOPIC_BODY.replace(b"CelestialRose", term)))
    assert _statistics(postgres_session) == (None, ())
    getattr(postgres_session, settlement)()
    assert _statistics(postgres_session) == (None, ())
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 0

    assert writer.write_if_changed(_response()).created
    postgres_session.commit()
    state, _ = _statistics(postgres_session)
    assert state["input_units"] == _input_units()
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 1


@pytest.mark.parametrize("human_label, llm_label, initial_body, next_class", [
    (PageLabelChoice.STRONG, PageLabelChoice.IRRELEVANT, _BACKGROUND_BODY, "positive"),
    (PageLabelChoice.IRRELEVANT, PageLabelChoice.STRONG, _TOPIC_BODY, "background"),
])
def test_late_human_label_outweighs_later_llm_only_on_future_captures(
    postgres_session, writer, human_label, llm_label, initial_body, next_class,
):
    first = writer.write_if_changed(_response(body=initial_body))
    postgres_session.commit()
    before = _statistics(postgres_session)
    assert before[0][f"{next_class}_total"] == 0

    human = _label(
        postgres_session, first.capture, initial_body,
        label=human_label, source=PageLabelSource.HUMAN,
    )
    assert _statistics(postgres_session) == before
    llm = _label(
        postgres_session, first.capture, initial_body,
        label=llm_label, source=PageLabelSource.LLM,
    )
    assert human is not None and llm is not None and llm.id > human.id
    assert postgres_session.scalar(select(func.count(TopicPageLabelRecord.id))) == 2
    assert _statistics(postgres_session) == before
    assert not writer.write_if_changed(_response(body=initial_body)).created
    assert _statistics(postgres_session) == before

    changed_body = initial_body.replace(b"</main>", b"<p>A later observation adds details.</p></main>")
    assert writer.write_if_changed(_response(body=changed_body)).created
    postgres_session.commit()
    state, _ = _statistics(postgres_session)
    assert state[f"{next_class}_total"] > 0
    assert _term(postgres_session).positive_weight > 0
    assert _term(postgres_session).background_weight > 0


def test_weak_authoritative_label_skips_new_text_without_rewriting_old_contributions(postgres_session, writer):
    first = writer.write_if_changed(_response())
    postgres_session.commit()
    before = _statistics(postgres_session)
    _label(
        postgres_session, first.capture, _TOPIC_BODY,
        label=PageLabelChoice.WEAK, source=PageLabelSource.HUMAN,
    )
    assert writer.write_if_changed(_response(body=_TOPIC_BODY + b"<p>Changed body</p>")).created
    postgres_session.commit()
    assert _statistics(postgres_session) == before
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 2


def test_statistics_failure_rolls_back_the_same_capture_savepoint(postgres_session, writer, monkeypatch):
    observe = term_mining.observe_terms

    def fail_after_staging(db, text, **kwargs):
        assert observe(db, text, **kwargs) > 0
        assert _statistics(db) == (None, ())
        raise RuntimeError("term input failed")

    monkeypatch.setattr(term_mining, "observe_terms", fail_after_staging)
    with pytest.raises(RuntimeError, match="term input failed"):
        writer.write(_response())
    postgres_session.commit()
    assert _statistics(postgres_session) == (None, ())
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 0
    assert postgres_session.scalar(select(func.count(Artifact.id))) == 0
    assert postgres_session.get(SiteAiPackage, 0) is not None


@pytest.mark.parametrize("body, content_type", [
    (b"<Maria-sama ga Miteru>", "text/plain"),
    (b"<p>&lt;Maria-sama ga Miteru&gt;</p>", "text/html"),
])
def test_literal_topic_names_are_scored_as_extracted_text(postgres_session, writer, body, content_type):
    writer.write(_response(body=body, content_type=content_type))
    postgres_session.commit()
    state, _ = _statistics(postgres_session)
    assert state["positive_total"] > 0
    assert state["background_total"] == 0
    assert _term(postgres_session, "maria-sama ga miteru").positive_weight > 0


@pytest.mark.parametrize("failure", ["explicit_rollback", "orm_flush"])
def test_nested_rollback_discards_only_its_promoted_capture_input(postgres_session, writer, failure):
    writer.write(_response())
    rolled_back_body = _TOPIC_BODY.replace(b"CelestialRose", b"RolledBackBloom")
    exception = RuntimeError if failure == "explicit_rollback" else IntegrityError
    with pytest.raises(exception):
        with postgres_session.begin_nested():
            # The writer's own SAVEPOINT commits into this enclosing one.
            writer.write(_response(
                requested_url=_URL + "/rolled-back",
                final_url=_URL + "/rolled-back",
                body=rolled_back_body,
            ))
            if failure == "orm_flush":
                postgres_session.add(TopicTermCandidate(term=None))
                postgres_session.flush()
            else:
                raise RuntimeError("discard enclosing SAVEPOINT")
    assert _statistics(postgres_session) == (None, ())
    postgres_session.commit()
    state, _ = _statistics(postgres_session)
    assert state["input_units"] == _input_units()
    assert _term(postgres_session, "rolledbackbloom") is None
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 1


def test_successful_commit_does_not_replay_staged_input_on_session_reuse(postgres_session, writer):
    writer.write(_response())
    postgres_session.commit()
    before = _statistics(postgres_session)
    postgres_session.commit()
    assert _statistics(postgres_session) == before

    next_body = _TOPIC_BODY.replace(b"CelestialRose", b"SecondBloom")
    writer.write(_response(body=next_body))
    assert _statistics(postgres_session) == before
    postgres_session.commit()
    state, _ = _statistics(postgres_session)
    assert state["input_units"] == _input_units() + _input_units(next_body)
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 2


def test_session_commit_settles_open_savepoints_without_losing_or_replaying_input(postgres_session, writer):
    bodies = [
        _TOPIC_BODY.replace(b"CelestialRose", term)
        for term in (b"CelestialRose", b"EnclosingBloom", b"InnermostBloom")
    ]
    for index, body in enumerate(bodies):
        if index:
            postgres_session.begin_nested()
        writer.write(_response(body=body))
    assert _statistics(postgres_session) == (None, ())
    postgres_session.commit()

    state, _ = _statistics(postgres_session)
    assert state["input_units"] == sum(_input_units(body) for body in bodies)
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 3
    for term in ("celestialrose", "enclosingbloom", "innermostbloom"):
        assert _term(postgres_session, term).positive_weight > 0
    before = _statistics(postgres_session)
    postgres_session.commit()
    assert _statistics(postgres_session) == before


def test_root_orm_flush_failure_discards_pending_input_before_retry(postgres_session, writer):
    writer.write(_response())
    postgres_session.add(TopicTermCandidate(term=None))
    with pytest.raises(IntegrityError):
        postgres_session.commit()
    postgres_session.rollback()
    assert _statistics(postgres_session) == (None, ())
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 0

    writer.write(_response())
    postgres_session.commit()
    state, _ = _statistics(postgres_session)
    assert state["input_units"] == _input_units()
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 1


def test_failed_root_flush_requires_rollback_before_retry(postgres_session, writer, monkeypatch):
    apply_block = term_mining._apply_block

    def fail_after_sql(*args, **kwargs):
        apply_block(*args, **kwargs)
        assert _statistics(args[0])[0]["input_units"] > 0
        raise RuntimeError("statistics flush failed")

    monkeypatch.setattr(term_mining, "_apply_block", fail_after_sql)
    writer.write(_response())
    assert _statistics(postgres_session) == (None, ())
    with pytest.raises(RuntimeError, match="statistics flush failed"):
        postgres_session.commit()
    with pytest.raises(RuntimeError, match="(?i)roll ?back"):
        postgres_session.commit()
    postgres_session.rollback()
    assert _statistics(postgres_session) == (None, ())
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 0

    monkeypatch.setattr(term_mining, "_apply_block", apply_block)
    writer.write(_response())
    postgres_session.commit()
    state, _ = _statistics(postgres_session)
    assert state["input_units"] == _input_units()
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 1


def test_database_commit_failure_discards_capture_and_pending_input_before_retry(postgres_session, writer):
    writer.write(_response())
    assert _statistics(postgres_session) == (None, ())
    connection = postgres_session.connection()
    commit_attempts = []

    def fail_before_database_commit(db):
        # SQL has already applied the statistics, but the root transaction has
        # not reached DBAPI COMMIT. Both statistics and Capture must roll back.
        assert db.scalar(select(TopicTermMiningState.input_units)) == _input_units()
        assert db.scalar(select(func.count(GetCapture.id))) == 1
        commit_attempts.append(True)
        raise RuntimeError("database commit failed")

    event.listen(connection, "commit", fail_before_database_commit)
    try:
        with pytest.raises(RuntimeError, match="database commit failed"):
            postgres_session.commit()
    finally:
        event.remove(connection, "commit", fail_before_database_commit)
        postgres_session.rollback()

    assert commit_attempts == [True]
    assert _statistics(postgres_session) == (None, ())
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 0
    writer.write(_response())
    postgres_session.commit()
    state, _ = _statistics(postgres_session)
    assert state["input_units"] == _input_units()
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 1


@pytest.mark.parametrize("commit_api", ["transaction", "context"])
def test_root_commit_with_unsettled_savepoint_fails_closed(postgres_session, writer, commit_api):
    def leave_savepoint_open():
        writer.write(_response())
        postgres_session.begin_nested()
        writer.write(_response(body=_TOPIC_BODY + b"<p>Nested input</p>"))

    with pytest.raises(RuntimeError, match="(?i)savepoint"):
        if commit_api == "transaction":
            root = postgres_session.begin()
            leave_savepoint_open()
            root.commit()
        else:
            with postgres_session.begin():
                leave_savepoint_open()
    postgres_session.rollback()
    assert _statistics(postgres_session) == (None, ())
    assert postgres_session.scalar(select(func.count(GetCapture.id))) == 0


@pytest.mark.parametrize("shared_artifact", [True, False], ids=["shared_artifact", "distinct_artifacts"])
@pytest.mark.parametrize("same_second", [False, True], ids=["distinct_seconds", "same_second"])
def test_interleaved_multi_capture_transactions_flush_only_at_root_commit(
    postgres_session, postgres_session_factory, postgres_database_engine,
    capture_storage, shared_artifact, same_second, monkeypatch,
):
    # Exercise both independent Capture IDs and concurrent writes sharing the
    # same candidate seed, while keeping the database interleaving deterministic.
    capture_times = iter(
        datetime(2026, 9, 7, tzinfo=UTC) + timedelta(seconds=0 if same_second else index)
        for index in range(5)
    )
    monkeypatch.setattr(
        "aichiver.archive.writer.datetime",
        SimpleNamespace(now=lambda _: next(capture_times)),
    )
    first_url = _URL + "/a"
    second_url = _URL + "/b"
    second_body = _TOPIC_BODY if shared_artifact else _TOPIC_BODY + b"<!-- second representation -->"
    assert mining_readable_text(second_body, "text/html", 200) == mining_readable_text(
        _TOPIC_BODY, "text/html", 200,
    )
    # Seed URL and Artifact rows without observations. Reusing their bodies
    # lets both transactions reach the URL -> statistics lock order.
    seed_writer = _writer(postgres_session, capture_storage, observer=None)
    for url, body in ((first_url, _TOPIC_BODY), (second_url, second_body)):
        seed_writer.write(_response(requested_url=url, final_url=url, body=body))
    postgres_session.commit()
    assert _statistics(postgres_session) == (None, ())
    assert postgres_session.scalar(select(func.count(Artifact.id))) == (1 if shared_artifact else 2)
    postgres_session.rollback()

    first_written = Event()
    second_locked = Event()
    allow_second_commit = Event()
    process_ids = Queue()

    def first_transaction():
        with postgres_session_factory() as db:
            db.execute(text("SET LOCAL lock_timeout = '10s'"))
            process_ids.put(("first", db.scalar(text("SELECT pg_backend_pid()"))))
            capture_writer = _writer(db, capture_storage)
            first = capture_writer.write(_response(requested_url=first_url, final_url=first_url))
            first_written.set()
            assert second_locked.wait(timeout=10)
            second = capture_writer.write(_response(
                requested_url=second_url, final_url=second_url, body=second_body,
            ))
            db.commit()
            return first, second

    def second_transaction():
        with postgres_session_factory() as db:
            db.execute(text("SET LOCAL lock_timeout = '10s'"))
            process_ids.put(("second", db.scalar(text("SELECT pg_backend_pid()"))))
            assert first_written.wait(timeout=10)

            def observe_while_holding_second_url(session, **observation):
                second_locked.set()
                _observe(session, **observation)

            capture_writer = _writer(db, capture_storage, observe_while_holding_second_url)
            capture = capture_writer.write(_response(
                requested_url=second_url, final_url=second_url, body=second_body,
            ))
            assert allow_second_commit.wait(timeout=10)
            db.commit()
            return capture

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(first_transaction), pool.submit(second_transaction)]
        blocked_on_second = False
        try:
            pids = dict(process_ids.get(timeout=10) for _ in range(2))
            with postgres_database_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as check:
                deadline = monotonic() + 5
                while monotonic() < deadline and not any(future.done() for future in futures):
                    blocked_on_second = bool(check.scalar(
                        text("SELECT :second_pid = ANY(pg_blocking_pids(:first_pid))"),
                        {"first_pid": pids["first"], "second_pid": pids["second"]},
                    ))
                    if blocked_on_second:
                        break
                    allow_second_commit.wait(timeout=0.01)
        finally:
            allow_second_commit.set()
            first_written.set()
            second_locked.set()
        first_captures = futures[0].result(timeout=15)
        second_capture = futures[1].result(timeout=15)
    assert blocked_on_second, "the database must observe T1 waiting for T2's B lock"

    with postgres_session_factory() as db:
        state, _ = _statistics(db)
        units = _input_units()
        parameters = TermMiningParameters()
        assert state["input_units"] == 3 * units
        assert state["positive_total"] == pytest.approx(
            exposure_increment(3 * units, parameters.half_life_units)
        )
        assert state["background_total"] == 0
        readable = mining_readable_text(_TOPIC_BODY, "text/html", 200)
        positions = [
            occurrence.end_unit
            for occurrence in tokenize_text(readable).occurrences
            if occurrence.term == "celestialrose"
        ]
        expected_weight = sum(
            decay_factor((3 - batch) * units - position, parameters.half_life_units)
            for batch in range(3)
            for position in positions
        )
        assert _term(db).positive_weight == pytest.approx(expected_weight)
        assert db.scalar(select(func.count(GetCapture.id))) == 5
        assert all(db.get(GetCapture, capture.id) is not None for capture in (*first_captures, second_capture))
        if same_second:
            parts = [
                unpack_capture_id(capture_id)
                for capture_id in db.scalars(select(GetCapture.id).order_by(GetCapture.id))
            ]
            assert len({part.finished_project_second for part in parts}) == 1
            assert all(part.generator_slot == 0 for part in parts)
            assert [part.duration_tick for part in parts] == list(range(5))
