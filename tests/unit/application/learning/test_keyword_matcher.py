from __future__ import annotations

from threading import Event, Lock
from time import sleep

import pytest

from aichiver.application.learning.keyword_matcher import (
    TopicKeywordMatcherRuntime,
    commit_topic_keyword_vocabulary,
)
from aichiver.db.models import TopicKeywordMatcherState, TopicTermCandidate
from aichiver.integer_limits import SIGNED_INT64_MAX
from aichiver.keyword_matcher import MAX_MATCHER_TERMS
from aichiver.learning.topic.profile import TopicProfile


def _profile() -> TopicProfile:
    return TopicProfile(
        canonical_name="River Archive",
        aliases=("River",),
        transliterations=(),
        negative_terms=("casino",),
        seed_urls=(),
        approved_terms=("flood plain",),
    )


def test_initial_refresh_publishes_one_complete_durable_generation() -> None:
    runtime = TopicKeywordMatcherRuntime(_profile())
    before = runtime.snapshot()
    db = _Db(
        generation=3,
        rows=[
            TopicTermCandidate(id=2, term="Watershed", is_approved=True),
            TopicTermCandidate(id=3, term="ignored", is_approved=False),
        ],
    )

    after = runtime.refresh(db)

    assert after is runtime.snapshot()
    assert after is not before
    assert after.version != before.version
    assert after.approved_terms == ("flood plain", "watershed")
    assert before.approved_terms == ("flood plain",)
    assert runtime.generation == 3
    assert db.events == ["state", ("terms", MAX_MATCHER_TERMS + 1)]


def test_unchanged_generation_never_loads_the_vocabulary() -> None:
    runtime = TopicKeywordMatcherRuntime(_profile())
    db = _Db(generation=4, rows=[])
    runtime.refresh(db)
    db.events.clear()

    assert runtime.refresh_if_changed(db) is False
    assert db.events == ["state"]


def test_changed_generation_atomically_replaces_the_snapshot() -> None:
    runtime = TopicKeywordMatcherRuntime(_profile())
    db = _Db(generation=1, rows=[])
    runtime.refresh(db)
    before = runtime.snapshot()
    db.state.generation = 2
    db.rows.append(
        TopicTermCandidate(id=2, term="Watershed", is_approved=True)
    )

    assert runtime.refresh_if_changed(db) is True

    assert runtime.generation == 2
    assert runtime.snapshot() is not before
    assert runtime.snapshot().approved_terms == ("flood plain", "watershed")


@pytest.mark.parametrize(
    "rows, message",
    [
        (
            [TopicTermCandidate(id=2, term="casino", is_approved=True)],
            "overlap",
        ),
        (
            [
                TopicTermCandidate(
                    id=index + 1,
                    term=f"term-{index}",
                    is_approved=True,
                )
                for index in range(MAX_MATCHER_TERMS + 1)
            ],
            "exceeds",
        ),
    ],
)
def test_invalid_changed_generation_keeps_the_previous_snapshot(
    rows: list[TopicTermCandidate],
    message: str,
) -> None:
    runtime = TopicKeywordMatcherRuntime(_profile())
    db = _Db(generation=1, rows=[])
    runtime.refresh(db)
    before = runtime.snapshot()
    db.state.generation = 2
    db.rows = rows

    with pytest.raises(ValueError, match=message):
        runtime.refresh_if_changed(db)

    assert runtime.generation == 1
    assert runtime.snapshot() is before


def test_durable_writer_locks_validates_bumps_then_commits() -> None:
    db = _Db(
        generation=7,
        rows=[TopicTermCandidate(id=2, term="watershed", is_approved=True)],
    )

    generation = commit_topic_keyword_vocabulary(
        db,
        approval_changed=True,
        profile=_profile(),
    )

    assert generation == 8
    assert db.state.generation == 8
    assert db.events == [
        "state_for_update",
        "flush",
        ("terms", MAX_MATCHER_TERMS + 1),
        "commit",
    ]


def test_repeated_approval_commits_review_without_bumping_generation() -> None:
    db = _Db(
        generation=7,
        rows=[TopicTermCandidate(id=2, term="watershed", is_approved=True)],
    )

    generation = commit_topic_keyword_vocabulary(
        db,
        approval_changed=False,
        profile=_profile(),
    )

    assert generation == 7
    assert db.state.generation == 7
    assert db.events[-1] == "commit"


def test_invalid_vocabulary_rolls_back_without_bumping_generation() -> None:
    db = _Db(
        generation=7,
        rows=[TopicTermCandidate(id=2, term="casino", is_approved=True)],
    )

    with pytest.raises(ValueError, match="overlap"):
        commit_topic_keyword_vocabulary(
            db,
            approval_changed=True,
            profile=_profile(),
        )

    assert db.state.generation == 7
    assert db.events == [
        "state_for_update",
        "flush",
        ("terms", MAX_MATCHER_TERMS + 1),
        "rollback",
    ]


def test_generation_exhaustion_rolls_back() -> None:
    db = _Db(generation=SIGNED_INT64_MAX, rows=[])

    with pytest.raises(ValueError, match="exceeds"):
        commit_topic_keyword_vocabulary(
            db,
            approval_changed=True,
            profile=_profile(),
        )

    assert db.state.generation == SIGNED_INT64_MAX
    assert db.events[-1] == "rollback"


def test_commit_failure_rolls_back_and_never_publishes_in_api_process() -> None:
    db = _Db(
        generation=2,
        rows=[TopicTermCandidate(id=2, term="watershed", is_approved=True)],
        commit_failure=ConnectionError("commit failed"),
    )

    with pytest.raises(ConnectionError, match="commit failed"):
        commit_topic_keyword_vocabulary(
            db,
            approval_changed=True,
            profile=_profile(),
        )

    assert db.events[-2:] == ["commit", "rollback"]


def test_poller_retries_failure_and_close_stops_future_sessions() -> None:
    failed = Event()
    refreshed = Event()
    factory = _SessionFactory(failed=failed, refreshed=refreshed)
    runtime = TopicKeywordMatcherRuntime(
        _profile(),
        session_factory=factory,
        poll_interval_seconds=0.01,
    )

    runtime.start()
    assert failed.wait(1)
    assert refreshed.wait(1)
    runtime.close()

    calls_after_close = factory.calls
    sleep(0.03)
    assert factory.calls == calls_after_close
    assert runtime.snapshot().approved_terms == ("flood plain", "watershed")
    runtime.close()


class _Query:
    def __init__(self, db: _Db, model: object) -> None:
        self._db = db
        self._model = model
        self._for_update = False
        self._limit: int | None = None

    def filter(self, *_args: object):
        return self

    def with_for_update(self):
        self._for_update = True
        return self

    def order_by(self, *_args: object):
        return self

    def limit(self, limit: int):
        self._limit = limit
        return self

    def one_or_none(self):
        assert self._model is TopicKeywordMatcherState
        self._db.events.append(
            "state_for_update" if self._for_update else "state"
        )
        if self._db.state_failure is not None:
            raise self._db.state_failure
        return self._db.state

    def all(self) -> list[TopicTermCandidate]:
        assert self._model is TopicTermCandidate
        assert self._limit is not None
        self._db.events.append(("terms", self._limit))
        return [
            row for row in self._db.rows if row.is_approved is True
        ][: self._limit]


class _Db:
    def __init__(
        self,
        *,
        generation: int,
        rows: list[TopicTermCandidate],
        state_failure: Exception | None = None,
        commit_failure: Exception | None = None,
        on_exit: Event | None = None,
    ) -> None:
        self.state = TopicKeywordMatcherState(id=1, generation=generation)
        self.rows = rows
        self.state_failure = state_failure
        self.commit_failure = commit_failure
        self.on_exit = on_exit
        self.events: list[object] = []

    def __enter__(self):
        return self

    def __exit__(self, *_args: object) -> None:
        if self.on_exit is not None:
            self.on_exit.set()
        return None

    def query(self, model: object) -> _Query:
        return _Query(self, model)

    def flush(self) -> None:
        self.events.append("flush")

    def commit(self) -> None:
        self.events.append("commit")
        if self.commit_failure is not None:
            raise self.commit_failure

    def rollback(self) -> None:
        self.events.append("rollback")


class _SessionFactory:
    def __init__(self, *, failed: Event, refreshed: Event) -> None:
        self._failed = failed
        self._refreshed = refreshed
        self._lock = Lock()
        self.calls = 0

    def __call__(self) -> _Db:
        with self._lock:
            self.calls += 1
            call = self.calls
        if call == 1:
            self._failed.set()
            return _Db(
                generation=1,
                rows=[],
                state_failure=ConnectionError("database unavailable"),
            )
        return _Db(
            generation=1,
            rows=[
                TopicTermCandidate(
                    id=2,
                    term="watershed",
                    is_approved=True,
                )
            ],
            on_exit=self._refreshed,
        )
