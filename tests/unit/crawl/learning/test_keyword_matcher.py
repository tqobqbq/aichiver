from __future__ import annotations

import pytest

from aichiver.crawl.learning.keyword_matcher import TopicKeywordMatcherRuntime
from aichiver.db.models import TopicTermCandidate
from aichiver.keyword_matcher import MAX_MATCHER_TERMS
from aichiver.learning.topic.profile import TopicProfile, TopicSeedUrl


def _profile() -> TopicProfile:
    return TopicProfile(
        canonical_name="River Archive",
        aliases=("River",),
        transliterations=(),
        negative_terms=("casino",),
        seed_urls=(TopicSeedUrl("https://river.test/"),),
        approved_terms=("flood plain",),
    )


def _runtime(*sessions: _Db) -> TopicKeywordMatcherRuntime:
    pending = list(sessions)
    return TopicKeywordMatcherRuntime(_profile(), lambda: pending.pop(0))


_READBACK = ["lock_timeout", "vocabulary_lock", ("terms", MAX_MATCHER_TERMS + 1), "rollback"]


def test_refresh_publishes_the_committed_vocabulary_atomically() -> None:
    db = _Db(
        rows=[
            TopicTermCandidate(id=2, term="Watershed", is_approved=True),
            TopicTermCandidate(id=3, term="ignored", is_approved=False),
        ],
    )
    runtime = _runtime(db)
    before = runtime.snapshot()

    after = runtime.refresh()

    assert after is runtime.snapshot()
    assert after.approved_terms == ("flood plain", "watershed")
    assert before.approved_terms == ("flood plain",)
    assert db.events == _READBACK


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
def test_invalid_vocabulary_keeps_the_previous_snapshot(
    rows: list[TopicTermCandidate],
    message: str,
) -> None:
    runtime = _runtime(_Db(rows=[]), _Db(rows=rows))
    runtime.refresh()
    before = runtime.snapshot()

    with pytest.raises(ValueError, match=message):
        runtime.refresh()

    assert runtime.snapshot() is before


def test_review_commit_validates_then_publishes_the_committed_vocabulary() -> None:
    runtime = _runtime()
    db = _Db(rows=[TopicTermCandidate(id=2, term="watershed", is_approved=True)])

    published = runtime.commit_review(db)

    assert db.events == [
        "vocabulary_lock",
        "flush",
        ("terms", MAX_MATCHER_TERMS + 1),
        "commit",
    ]
    assert published is runtime.snapshot()
    assert published.approved_terms == ("flood plain", "watershed")


def test_invalid_review_rolls_back_and_keeps_the_published_vocabulary() -> None:
    runtime = _runtime()
    before = runtime.snapshot()
    db = _Db(rows=[TopicTermCandidate(id=2, term="casino", is_approved=True)])

    with pytest.raises(ValueError, match="overlap"):
        runtime.commit_review(db)

    assert db.events[-1] == "rollback"
    assert runtime.snapshot() is before


@pytest.mark.parametrize(
    "committed, expected",
    [
        (True, ("flood plain", "watershed")),
        (False, ("flood plain",)),
    ],
)
def test_uncertain_commit_publishes_what_the_database_holds(
    committed: bool, expected: tuple[str, ...]
) -> None:
    review = [TopicTermCandidate(id=2, term="watershed", is_approved=True)]
    readback = _Db(rows=review if committed else [])
    runtime = _runtime(readback)
    db = _Db(rows=review, commit_failure=ConnectionError("acknowledgement lost"))

    with pytest.raises(ConnectionError, match="acknowledgement lost"):
        runtime.commit_review(db)

    assert db.events[-2:] == ["commit", "rollback"]
    assert readback.events == _READBACK
    assert runtime.snapshot().approved_terms == expected


def test_unreadable_outcome_keeps_the_last_snapshot() -> None:
    readback = _Db(rows=[], execute_failure=ConnectionError("database unavailable"))
    runtime = _runtime(readback)
    before = runtime.snapshot()
    db = _Db(
        rows=[TopicTermCandidate(id=2, term="watershed", is_approved=True)],
        commit_failure=ConnectionError("acknowledgement lost"),
    )

    with pytest.raises(ConnectionError, match="database unavailable"):
        runtime.commit_review(db)

    assert runtime.snapshot() is before


class _Query:
    def __init__(self, db: _Db) -> None:
        self._db = db
        self._limit: int | None = None

    def filter(self, *_args: object):
        return self

    def order_by(self, *_args: object):
        return self

    def limit(self, limit: int):
        self._limit = limit
        return self

    def all(self) -> list[TopicTermCandidate]:
        assert self._limit is not None
        self._db.events.append(("terms", self._limit))
        return [row for row in self._db.rows if row.is_approved is True][: self._limit]


class _Db:
    def __init__(
        self,
        *,
        rows: list[TopicTermCandidate],
        commit_failure: Exception | None = None,
        execute_failure: Exception | None = None,
    ) -> None:
        self.rows = rows
        self.commit_failure = commit_failure
        self.execute_failure = execute_failure
        self.events: list[object] = []

    def __enter__(self) -> _Db:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def execute(self, statement: object, _parameters: object = None) -> None:
        if self.execute_failure is not None:
            raise self.execute_failure
        if "lock_timeout" in str(statement):
            self.events.append("lock_timeout")
            return
        assert "pg_advisory_xact_lock" in str(statement)
        self.events.append("vocabulary_lock")

    def query(self, model: object) -> _Query:
        assert model is TopicTermCandidate
        return _Query(self)

    def flush(self) -> None:
        self.events.append("flush")

    def commit(self) -> None:
        self.events.append("commit")
        if self.commit_failure is not None:
            raise self.commit_failure

    def rollback(self) -> None:
        self.events.append("rollback")
