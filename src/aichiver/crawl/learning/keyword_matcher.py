"""The serve process's keyword matcher over the reviewed topic vocabulary."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from threading import Lock

from sqlalchemy import text
from sqlalchemy.orm import Session

from aichiver.db.models import TopicTermCandidate
from aichiver.keyword_matcher import (
    AtomicKeywordMatcher,
    KeywordMatcherSnapshot,
    MAX_MATCHER_TERMS,
)
from aichiver.learning.topic.profile import TopicProfile


# Serializes term reviews so the committed approved set always forms a valid
# snapshot, even when concurrent reviews are individually valid.
_VOCABULARY_LOCK = {"namespace": 0x41494348, "identity": 0x564F4342}


class TopicKeywordMatcherRuntime:
    """Publish complete snapshots; readers never lock or wait on I/O."""

    __slots__ = ("_base_profile", "_matcher", "_refresh_lock", "_sessions")

    def __init__(
        self,
        base_profile: TopicProfile,
        sessions: Callable[[], Session],
    ) -> None:
        self._base_profile = base_profile
        self._sessions = sessions
        self._matcher = AtomicKeywordMatcher(_matcher_snapshot(base_profile, ()))
        self._refresh_lock = Lock()

    def snapshot(self) -> KeywordMatcherSnapshot:
        return self._matcher.snapshot()

    def refresh(self) -> KeywordMatcherSnapshot:
        """Publish the committed vocabulary; a failed load keeps the last snapshot."""

        with self._refresh_lock:
            return self._publish_committed()

    def commit_review(self, db: Session) -> KeywordMatcherSnapshot:
        """Commit a pending review only if the whole vocabulary stays matchable.

        The snapshot that validated the review is the one published. Holding
        the publication lock across COMMIT publishes reviews in commit order.
        A COMMIT that raises may still have succeeded, so the vocabulary is
        then read back before the error propagates.
        """

        with self._refresh_lock:
            try:
                _lock_vocabulary(db)
                db.flush()
                snapshot = _snapshot_from_session(db, self._base_profile)
            except Exception:
                db.rollback()
                raise
            try:
                db.commit()
            except Exception:
                db.rollback()
                self._publish_committed()
                raise
            self._matcher.replace(snapshot)
            return snapshot

    def _publish_committed(self) -> KeywordMatcherSnapshot:
        with self._sessions() as db:
            # The vocabulary lock waits out an in-flight review COMMIT.
            db.execute(text("SET LOCAL lock_timeout = '5s'"))
            _lock_vocabulary(db)
            snapshot = _snapshot_from_session(db, self._base_profile)
            db.rollback()
        self._matcher.replace(snapshot)
        return snapshot


def _lock_vocabulary(db: Session) -> None:
    db.execute(
        text("SELECT pg_advisory_xact_lock(:namespace, :identity)"),
        _VOCABULARY_LOCK,
    )


def _snapshot_from_session(
    db: Session,
    profile: TopicProfile,
) -> KeywordMatcherSnapshot:
    rows = (
        db.query(TopicTermCandidate)
        .filter(TopicTermCandidate.is_approved.is_(True))
        .order_by(TopicTermCandidate.term.asc(), TopicTermCandidate.id.asc())
        .limit(MAX_MATCHER_TERMS + 1)
        .all()
    )
    if len(rows) > MAX_MATCHER_TERMS:
        raise ValueError(
            f"approved matcher vocabulary exceeds {MAX_MATCHER_TERMS} rows"
        )
    return _matcher_snapshot(profile, (str(row.term) for row in rows))


def _matcher_snapshot(
    profile: TopicProfile,
    dynamic_approved_terms: Iterable[str],
) -> KeywordMatcherSnapshot:
    return KeywordMatcherSnapshot.from_terms(
        version="topic-keywords-v1",
        canonical_name=profile.canonical_name,
        aliases=profile.aliases,
        transliterations=profile.transliterations,
        approved_terms=(*profile.approved_terms, *dynamic_approved_terms),
        negative_terms=profile.negative_terms,
    )


__all__ = [
    "TopicKeywordMatcherRuntime",
]
