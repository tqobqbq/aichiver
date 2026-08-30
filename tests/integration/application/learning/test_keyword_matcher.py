from __future__ import annotations

import pytest

from aichiver.application.learning.keyword_matcher import (
    TopicKeywordMatcherRuntime,
)
from aichiver.application.learning.label_authority import PageLabelSource
from aichiver.application.learning.providers import (
    ProviderEvidence,
    ProviderProvenance,
    TermDecision,
    TermDecisionChoice,
)
from aichiver.application.learning.review import TopicReviewService
from aichiver.db.models import TopicKeywordMatcherState, TopicTermCandidate
from aichiver.learning.topic.profile import TopicProfile


def test_api_decision_reaches_coordinator_through_durable_generation(
    postgres_session_factory,
) -> None:
    with postgres_session_factory.begin() as setup:
        setup.add(TopicKeywordMatcherState(id=1, generation=0))
        setup.add(
            TopicTermCandidate(
                id=1,
                term="watershed",
                is_approved=None,
                evidence_json={
                    "profile": "content-term-mining-v5",
                    "log_odds_z": 3.5,
                    "positive_doc_freq": 8,
                    "background_doc_freq": 1,
                },
            )
        )

    matcher = TopicKeywordMatcherRuntime(_profile())
    service = TopicReviewService()
    try:
        with postgres_session_factory() as coordinator_db:
            matcher.refresh(coordinator_db)
        assert matcher.generation == 0
        assert matcher.snapshot().approved_terms == ("flood plain",)

        with postgres_session_factory() as api_db:
            service.record_term_candidate_decision(
                api_db,
                candidate_id=1,
                decision=_decision(TermDecisionChoice.APPROVE),
            )

        with postgres_session_factory() as coordinator_db:
            assert matcher.refresh_if_changed(coordinator_db) is True
        assert matcher.generation == 1
        assert matcher.snapshot().approved_terms == (
            "flood plain",
            "watershed",
        )

        with postgres_session_factory() as api_db:
            service.record_term_candidate_decision(
                api_db,
                candidate_id=1,
                decision=_decision(TermDecisionChoice.APPROVE),
            )
        with postgres_session_factory() as coordinator_db:
            assert matcher.refresh_if_changed(coordinator_db) is False
        assert matcher.generation == 1

        with postgres_session_factory() as api_db:
            service.record_term_candidate_decision(
                api_db,
                candidate_id=1,
                decision=_decision(TermDecisionChoice.REJECT),
            )
        with postgres_session_factory() as coordinator_db:
            assert matcher.refresh_if_changed(coordinator_db) is True
        assert matcher.generation == 2
        assert matcher.snapshot().approved_terms == ("flood plain",)
    finally:
        matcher.close()


def test_invalid_approval_rolls_back_candidate_review_and_generation(
    postgres_session_factory,
) -> None:
    with postgres_session_factory.begin() as setup:
        setup.add(TopicKeywordMatcherState(id=1, generation=0))
        setup.add(
            TopicTermCandidate(
                id=1,
                term="shopping",
                is_approved=None,
                evidence_json={
                    "profile": "content-term-mining-v5",
                    "log_odds_z": 3.5,
                },
            )
        )

    with postgres_session_factory() as api_db:
        with pytest.raises(ValueError, match="overlap"):
            TopicReviewService().record_term_candidate_decision(
                api_db,
                candidate_id=1,
                decision=_decision(TermDecisionChoice.APPROVE),
            )

    with postgres_session_factory() as readback:
        candidate = readback.get(TopicTermCandidate, 1)
        state = readback.get(TopicKeywordMatcherState, 1)
        assert candidate is not None
        assert candidate.is_approved is None
        assert "last_review" not in (candidate.evidence_json or {})
        assert state is not None
        assert state.generation == 0


def _profile() -> TopicProfile:
    return TopicProfile(
        canonical_name="River Archive",
        aliases=("River",),
        transliterations=(),
        negative_terms=("casino",),
        seed_urls=(),
        approved_terms=("flood plain",),
    )


def _decision(choice: TermDecisionChoice) -> TermDecision:
    return TermDecision(
        decision=choice,
        confidence=0.9,
        provenance=ProviderProvenance(
            source=PageLabelSource.HUMAN,
            provider="operator-ui",
            model=None,
            prompt_version="term-decision-rubric-v1",
        ),
        reason_codes=("operator_review",),
        evidence=(
            ProviderEvidence(
                code="corpus_evidence",
                excerpt="Stable positive corpus evidence.",
            ),
        ),
    )
