from __future__ import annotations

from unittest.mock import MagicMock

from threading import Event, Thread

import pytest
from sqlalchemy import text

from aichiver.crawl.learning import keyword_matcher
from aichiver.crawl.learning.keyword_matcher import TopicKeywordMatcherRuntime
from aichiver.crawl.learning.review import TopicReviewService
from aichiver.crawl.learning.term_mining import observe_terms
from aichiver.db.models import TopicTermCandidate
from aichiver.learning.topic.profile import TopicProfile, TopicSeedUrl


def test_review_publishes_the_committed_vocabulary(postgres_session_factory) -> None:
    with postgres_session_factory() as setup:
        candidate_id = _observe_candidate(setup)

    matcher = TopicKeywordMatcherRuntime(_profile(), postgres_session_factory)
    service = TopicReviewService(storage=MagicMock())
    matcher.refresh()
    assert matcher.snapshot().approved_terms == ("flood plain",)

    for approved, expected in (
        (True, ("flood plain", "watershed")),
        (True, ("flood plain", "watershed")),
        (False, ("flood plain",)),
    ):
        with postgres_session_factory() as api_db:
            service.record_term_candidate_decision(
                api_db,
                candidate_id=candidate_id,
                approved=approved,
                matcher=matcher,
            )
        assert matcher.snapshot().approved_terms == expected


def test_repeated_approval_refreshes_a_previously_loaded_candidate(
    postgres_session_factory,
) -> None:
    with postgres_session_factory() as setup:
        candidate_id = _observe_candidate(setup)

    service = TopicReviewService(storage=MagicMock())
    matcher = TopicKeywordMatcherRuntime(_profile(), postgres_session_factory)
    with postgres_session_factory() as stale_db:
        cached = stale_db.get(TopicTermCandidate, candidate_id)
        assert cached is not None
        assert cached.is_approved is None
        with postgres_session_factory() as current_db:
            service.record_term_candidate_decision(
                current_db,
                candidate_id=candidate_id,
                approved=True,
                matcher=matcher,
            )
        service.record_term_candidate_decision(
            stale_db,
            candidate_id=candidate_id,
            approved=True,
            matcher=matcher,
        )
        assert cached.is_approved is True


def test_invalid_approval_rolls_back_candidate_review(postgres_session_factory) -> None:
    with postgres_session_factory() as setup:
        candidate_id = _observe_candidate(setup)
    matcher = TopicKeywordMatcherRuntime(
        _profile(negative_terms=("watershed",)), postgres_session_factory
    )
    published = matcher.snapshot()

    with postgres_session_factory() as api_db:
        with pytest.raises(ValueError, match="overlap"):
            TopicReviewService(storage=MagicMock()).record_term_candidate_decision(
                api_db,
                candidate_id=candidate_id,
                approved=True,
                matcher=matcher,
            )
    assert matcher.snapshot() is published

    with postgres_session_factory() as readback:
        candidate = readback.get(TopicTermCandidate, candidate_id)
        assert candidate is not None
        assert candidate.is_approved is None
        assert candidate.reviewed_at is None


@pytest.mark.parametrize("committed", [True, False])
def test_uncertain_commit_publishes_the_database_outcome(
    postgres_session_factory, committed: bool
) -> None:
    with postgres_session_factory() as setup:
        candidate_id = _observe_candidate(setup)
    matcher = TopicKeywordMatcherRuntime(_profile(), postgres_session_factory)

    with postgres_session_factory() as api_db:
        commit = api_db.commit

        def lost_acknowledgement() -> None:
            if committed:
                commit()
            raise ConnectionError("acknowledgement lost")

        api_db.commit = lost_acknowledgement
        with pytest.raises(ConnectionError, match="acknowledgement lost"):
            TopicReviewService(storage=MagicMock()).record_term_candidate_decision(
                api_db,
                candidate_id=candidate_id,
                approved=True,
                matcher=matcher,
            )

    assert matcher.snapshot().approved_terms == (
        ("flood plain", "watershed") if committed else ("flood plain",)
    )


def test_concurrent_reviews_validate_one_at_a_time(postgres_session_factory) -> None:
    with postgres_session_factory() as setup:
        candidate_id = _observe_candidate(setup)

    reviewed = Event()
    failures: list[BaseException] = []

    def review() -> None:
        try:
            with postgres_session_factory() as api_db:
                TopicReviewService(storage=MagicMock()).record_term_candidate_decision(
                    api_db,
                    candidate_id=candidate_id,
                    approved=True,
                    matcher=TopicKeywordMatcherRuntime(_profile(), postgres_session_factory),
                )
        except BaseException as failure:
            failures.append(failure)
        reviewed.set()

    with postgres_session_factory() as other_review:
        other_review.execute(
            text("SELECT pg_advisory_xact_lock(:namespace, :identity)"),
            keyword_matcher._VOCABULARY_LOCK,
        )
        worker = Thread(target=review)
        worker.start()
        assert not reviewed.wait(0.3)
        other_review.rollback()
    worker.join(10)
    assert reviewed.is_set()
    assert failures == []


def _observe_candidate(db) -> int:
    observe_terms(db, "watershed river basin. " * 16, bucket="positive")
    db.commit()
    candidate = (
        db.query(TopicTermCandidate)
        .filter(TopicTermCandidate.term == "watershed")
        .one()
    )
    return int(candidate.id)


def _profile(*, negative_terms: tuple[str, ...] = ("casino",)) -> TopicProfile:
    return TopicProfile(
        canonical_name="River Archive",
        aliases=("River",),
        transliterations=(),
        negative_terms=negative_terms,
        seed_urls=(TopicSeedUrl("https://river.test/"),),
        approved_terms=("flood plain",),
    )
