"""Coordinator-owned keyword snapshots and their durable invalidation token."""

from __future__ import annotations

from collections.abc import Callable, Iterable
import hashlib
import json
from threading import Event, Lock, Thread, current_thread

from sqlalchemy.orm import Session

from aichiver.db.models import TopicKeywordMatcherState, TopicTermCandidate
from aichiver.integer_limits import (
    SIGNED_INT64_MAX,
    checked_nonnegative_signed_int64_sum,
)
from aichiver.keyword_matcher import (
    AtomicKeywordMatcher,
    KeywordMatcherSnapshot,
    MAX_MATCHER_TERMS,
)
from aichiver.learning.topic.profile import (
    TopicProfile,
    load_topic_profile,
)
from aichiver.settings import get_settings


TOPIC_KEYWORD_MATCHER_STATE_ID = 1
DEFAULT_MATCHER_POLL_INTERVAL_SECONDS = 5.0
MAX_MATCHER_POLL_INTERVAL_SECONDS = 300.0
MATCHER_CLOSE_TIMEOUT_SECONDS = 5.0


class TopicKeywordMatcherRuntime:
    """Own the coordinator's one atomic matcher and bounded refresh poller."""

    __slots__ = (
        "_base_profile",
        "_closed",
        "_generation",
        "_lifecycle_lock",
        "_matcher",
        "_poll_interval_seconds",
        "_refresh_lock",
        "_session_factory",
        "_stop",
        "_thread",
    )

    def __init__(
        self,
        base_profile: TopicProfile,
        *,
        session_factory: Callable[[], Session] | None = None,
        poll_interval_seconds: float = DEFAULT_MATCHER_POLL_INTERVAL_SECONDS,
    ) -> None:
        if not isinstance(base_profile, TopicProfile):
            raise TypeError("base_profile must be TopicProfile")
        if session_factory is not None and not callable(session_factory):
            raise TypeError("session_factory must be callable or None")
        if (
            isinstance(poll_interval_seconds, bool)
            or not isinstance(poll_interval_seconds, (int, float))
            or not 0 < poll_interval_seconds <= MAX_MATCHER_POLL_INTERVAL_SECONDS
        ):
            raise ValueError(
                "poll_interval_seconds must be greater than zero and at most "
                f"{MAX_MATCHER_POLL_INTERVAL_SECONDS}"
            )
        self._base_profile = base_profile
        self._matcher = AtomicKeywordMatcher(
            _matcher_snapshot(base_profile, dynamic_approved_terms=())
        )
        self._session_factory = session_factory
        self._poll_interval_seconds = float(poll_interval_seconds)
        self._refresh_lock = Lock()
        self._lifecycle_lock = Lock()
        self._stop = Event()
        self._thread: Thread | None = None
        self._generation: int | None = None
        self._closed = False

    def snapshot(self) -> KeywordMatcherSnapshot:
        """Return the last complete snapshot without I/O or refresh locking."""

        return self._matcher.snapshot()

    @property
    def generation(self) -> int | None:
        return self._generation

    def refresh(self, db: Session) -> KeywordMatcherSnapshot:
        """Load and atomically publish one complete durable generation."""

        _require_session(db)
        self._require_open()
        with self._refresh_lock:
            generation = _matcher_generation(db)
            snapshot = _snapshot_from_session(db, self._base_profile)
            self._matcher.replace(snapshot)
            self._generation = generation
            return snapshot

    def refresh_if_changed(self, db: Session) -> bool:
        """Publish only when the cheap durable generation token changed."""

        _require_session(db)
        self._require_open()
        with self._refresh_lock:
            generation = _matcher_generation(db)
            if generation == self._generation:
                return False
            snapshot = _snapshot_from_session(db, self._base_profile)
            self._matcher.replace(snapshot)
            self._generation = generation
            return True

    def start(self) -> None:
        """Start one daemon poller after coordinator composition succeeds."""

        with self._lifecycle_lock:
            if self._closed:
                raise RuntimeError("topic keyword matcher runtime is closed")
            if self._thread is not None:
                raise RuntimeError("topic keyword matcher poller is already started")
            if self._session_factory is None:
                raise RuntimeError("topic keyword matcher has no session factory")
            thread = Thread(
                target=self._poll,
                name="aichiver-topic-keyword-matcher",
                daemon=True,
            )
            self._thread = thread
            try:
                thread.start()
            except BaseException:
                self._thread = None
                raise

    def close(self) -> None:
        """Stop the poller without waiting on its polling interval."""

        with self._lifecycle_lock:
            thread = self._thread
            if self._closed and (thread is None or not thread.is_alive()):
                self._thread = None
                return
            self._closed = True
            self._stop.set()
        if thread is not None and thread is not current_thread():
            thread.join(MATCHER_CLOSE_TIMEOUT_SECONDS)
            if thread.is_alive():
                raise RuntimeError("topic keyword matcher poller did not stop")
        with self._lifecycle_lock:
            if self._thread is thread:
                self._thread = None

    def _poll(self) -> None:
        factory = self._session_factory
        assert factory is not None
        while not self._stop.wait(self._poll_interval_seconds):
            try:
                with factory() as db:
                    self.refresh_if_changed(db)
            except Exception:
                # A failed read can never replace the last complete snapshot.
                # The next bounded interval retries from a fresh Session.
                continue

    def _require_open(self) -> None:
        with self._lifecycle_lock:
            if self._closed:
                raise RuntimeError("topic keyword matcher runtime is closed")


def build_topic_keyword_matcher_runtime(
    *,
    profile: TopicProfile | None = None,
    session_factory: Callable[[], Session] | None = None,
    poll_interval_seconds: float = DEFAULT_MATCHER_POLL_INTERVAL_SECONDS,
) -> TopicKeywordMatcherRuntime:
    """Build the production matcher owner from the configured topic profile."""

    base_profile = profile or load_topic_profile(get_settings())
    return TopicKeywordMatcherRuntime(
        base_profile,
        session_factory=session_factory,
        poll_interval_seconds=poll_interval_seconds,
    )


def commit_topic_keyword_vocabulary(
    db: Session,
    *,
    approval_changed: bool,
    profile: TopicProfile | None = None,
) -> int:
    """Validate a pending review and commit its durable invalidation token."""

    _require_session(db)
    if type(approval_changed) is not bool:
        raise TypeError("approval_changed must be a boolean")
    if profile is not None and not isinstance(profile, TopicProfile):
        raise TypeError("profile must be TopicProfile or None")
    try:
        state = (
            db.query(TopicKeywordMatcherState)
            .filter(TopicKeywordMatcherState.id == TOPIC_KEYWORD_MATCHER_STATE_ID)
            .with_for_update()
            .one_or_none()
        )
        if state is None:
            raise RuntimeError("topic keyword matcher state row is unavailable")
        generation = _state_generation(state)
        db.flush()
        _snapshot_from_session(
            db,
            profile or load_topic_profile(get_settings()),
        )
        if approval_changed:
            state.generation = checked_nonnegative_signed_int64_sum(
                generation,
                1,
                label="topic keyword matcher generation",
            )
        db.commit()
        return int(state.generation)
    except Exception:
        db.rollback()
        raise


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
    return _matcher_snapshot(
        profile,
        dynamic_approved_terms=(str(row.term) for row in rows),
    )


def _matcher_generation(db: Session) -> int:
    state = (
        db.query(TopicKeywordMatcherState)
        .filter(TopicKeywordMatcherState.id == TOPIC_KEYWORD_MATCHER_STATE_ID)
        .one_or_none()
    )
    if state is None:
        raise RuntimeError("topic keyword matcher state row is unavailable")
    return _state_generation(state)


def _state_generation(state: TopicKeywordMatcherState) -> int:
    generation = state.generation
    if (
        isinstance(generation, bool)
        or not isinstance(generation, int)
        or not 0 <= generation <= SIGNED_INT64_MAX
    ):
        raise ValueError(
            "topic keyword matcher generation must be a non-negative BIGINT"
        )
    return generation


def _require_session(db: object) -> None:
    if not isinstance(db, Session) and not callable(getattr(db, "query", None)):
        raise TypeError("db must be a SQLAlchemy-compatible Session")


def _matcher_snapshot(
    profile: TopicProfile,
    *,
    dynamic_approved_terms: Iterable[str],
) -> KeywordMatcherSnapshot:
    dynamic = tuple(dynamic_approved_terms)
    provisional = KeywordMatcherSnapshot.from_terms(
        version="topic-keywords-building-v1",
        canonical_name=profile.canonical_name,
        aliases=profile.aliases,
        transliterations=profile.transliterations,
        approved_terms=(*profile.approved_terms, *dynamic),
        negative_terms=profile.negative_terms,
    )
    payload = json.dumps(
        {
            "primary": provisional.primary_terms,
            "approved": provisional.approved_terms,
            "negative": provisional.negative_terms,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()[:20]
    return KeywordMatcherSnapshot(
        version=f"topic-keywords-v1-{digest}",
        primary_terms=provisional.primary_terms,
        approved_terms=provisional.approved_terms,
        negative_terms=provisional.negative_terms,
    )


__all__ = [
    "TopicKeywordMatcherRuntime",
    "build_topic_keyword_matcher_runtime",
    "commit_topic_keyword_vocabulary",
]
