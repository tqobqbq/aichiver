from __future__ import annotations

from datetime import UTC, datetime

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import pytest
from sqlalchemy import func, select

from aichiver.crawl.learning.term_mining import (
    _candidate_evidence,
    list_term_candidates,
    observe_terms,
)
from aichiver.db.models import TopicTermCandidate, TopicTermMiningState
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.topic.term_mining import TermMiningParameters


_VOCABULARY = KeywordMatcherSnapshot.from_terms(
    version="test", canonical_name="known-topic", negative_terms=("shopping",),
)


def _candidate(db, term):
    return db.scalar(
        select(TopicTermCandidate).where(TopicTermCandidate.term == term)
        .execution_options(populate_existing=True)
    )


def term_candidate_evidence(db, candidate):
    return _candidate_evidence(candidate, db.get(TopicTermMiningState, 1), TermMiningParameters())


def _snapshot(db):
    state = db.get(TopicTermMiningState, 1)
    rows = db.execute(
        select(
            TopicTermCandidate.id, TopicTermCandidate.term,
            TopicTermCandidate.positive_weight, TopicTermCandidate.background_weight,
            TopicTermCandidate.started_at_units, TopicTermCandidate.updated_at_units,
            TopicTermCandidate.expires_at_units,
        ).order_by(TopicTermCandidate.id)
    ).all()
    return (
        None if state is None else (
            state.input_units, state.positive_total, state.background_total,
            state.parameters_json,
        ),
        rows,
    )


def test_positive_and_background_share_exact_occurrence_counting(postgres_session) -> None:
    db = postgres_session
    params = TermMiningParameters(half_life_units=100)
    assert observe_terms(db, "Echo echo.\n", bucket="positive", parameters=params) == 8
    assert observe_terms(db, "ECHO.\n", bucket="background", parameters=params) == 4
    db.commit()
    evidence = term_candidate_evidence(db, _candidate(db, "echo"))
    assert evidence["positive_weight"] == pytest.approx(2 ** (-8 / 100) + 2 ** (-4 / 100))
    assert evidence["background_weight"] == pytest.approx(1)
    assert evidence["positive_exposure"] == pytest.approx(
        sum(2 ** (-(12 - end) / 100) for end in range(1, 9))
    )
    assert evidence["background_exposure"] == pytest.approx(
        sum(2 ** (-(12 - end) / 100) for end in range(9, 13))
    )


def test_candidates_are_current_views_without_recounting_captures(postgres_session) -> None:
    db = postgres_session
    observe_terms(
        db, "rosarium.\nknown-topic.\n" * 8 + "context words.\n" * 80, bucket="positive",
    )
    observe_terms(db, "shipping cart.\n" * 80, bucket="background")
    db.commit()
    before = _snapshot(db)
    first = list_term_candidates(db, vocabulary=_VOCABULARY, limit=1000)
    second = list_term_candidates(db, vocabulary=_VOCABULARY, limit=1000)
    assert first == second
    assert _snapshot(db) == before
    terms = {item["term"]: item for item in first}
    assert "rosarium" in terms
    assert "known-topic" not in terms
    assert "shipping" not in terms
    assert isinstance(terms["rosarium"]["id"], str)
    assert terms["rosarium"]["evidence"]["qualified"] is True
    assert terms["rosarium"]["reviewed_at"] is None
    assert set(terms["rosarium"]) == {"id", "term", "status", "evidence", "reviewed_at"}


def test_review_reads_only_the_singleton_statistics_clock(postgres_session) -> None:
    db = postgres_session
    observe_terms(
        db, "rosarium.\nknown-topic.\n" * 8 + "context words.\n" * 80, bucket="positive",
    )
    db.commit()
    candidates = list_term_candidates(db, vocabulary=_VOCABULARY, limit=1000)
    rosarium = _candidate(db, "rosarium")
    evidence = term_candidate_evidence(db, rosarium)
    clock = db.get(TopicTermMiningState, 1)
    db.add(TopicTermMiningState(
        id=2, input_units=clock.input_units * 3, positive_total=1.0,
        background_total=1e6, parameters_json=clock.parameters_json,
    ))
    db.commit()
    assert list_term_candidates(db, vocabulary=_VOCABULARY, limit=1000) == candidates
    assert term_candidate_evidence(db, rosarium) == evidence


def test_exposure_starts_when_term_enters_even_after_large_background(postgres_session) -> None:
    db = postgres_session
    observe_terms(db, "background.\n" * 80, bucket="background")
    observe_terms(db, "rosarium.\n" * 5, bucket="positive")
    db.commit()
    evidence = term_candidate_evidence(db, _candidate(db, "rosarium"))
    assert evidence["background_exposure"] == pytest.approx(0, abs=1e-12)
    assert evidence["rate_lift"] is None
    assert evidence["qualified"] is False


def test_expiry_deletes_cold_terms_without_revisiting_them(postgres_session) -> None:
    db = postgres_session
    params = TermMiningParameters(half_life_units=32)
    observe_terms(db, "ephemeral", bucket="positive", parameters=params)
    db.commit()
    first = _candidate(db, "ephemeral")
    first_id = first.id
    assert first.expires_at_units == 41
    observe_terms(db, "x" * 32, bucket="background", parameters=params)
    db.commit()
    assert _candidate(db, "ephemeral") is not None  # equality with epsilon is retained
    observe_terms(db, "x", bucket="background", parameters=params)
    db.commit()
    assert _candidate(db, "ephemeral") is None
    observe_terms(db, "ephemeral ephemeral", bucket="positive", parameters=params)
    db.commit()
    reentered = _candidate(db, "ephemeral")
    assert reentered.id != first_id
    assert reentered.started_at_units == 42
    evidence = term_candidate_evidence(db, reentered)
    assert evidence["background_exposure"] == pytest.approx(0, abs=1e-12)
    assert evidence["rate_lift"] is None


@pytest.mark.parametrize("approved", [True, False])
def test_reviews_survive_statistical_expiry(postgres_session, approved) -> None:
    db = postgres_session
    params = TermMiningParameters(half_life_units=32)
    observe_terms(db, "retained", bucket="positive", parameters=params)
    db.commit()
    candidate = _candidate(db, "retained")
    candidate.is_approved = approved
    candidate.reviewed_at = datetime(2026, 10, 4, tzinfo=UTC)
    db.flush()
    original_id = candidate.id
    observe_terms(db, "x" * 500, bucket="background", parameters=params)
    db.commit()
    current = _candidate(db, "retained")
    assert current.id == original_id
    assert current.is_approved is approved
    assert current.reviewed_at == datetime(2026, 10, 4, tzinfo=UTC)
    assert term_candidate_evidence(db, current)["positive_weight"] < params.prune_weight


def test_statistics_and_new_entries_roll_back_together(postgres_session_factory) -> None:
    with postgres_session_factory() as db:
        observe_terms(db, "rosarium rosarium", bucket="positive")
        db.flush()
        assert db.scalar(select(func.count()).select_from(TopicTermCandidate)) == 0
        db.rollback()
    with postgres_session_factory() as db:
        assert db.get(TopicTermMiningState, 1) is None
        assert db.scalar(select(func.count()).select_from(TopicTermCandidate)) == 0


def test_changed_semantics_cannot_mix_with_live_counts(postgres_session) -> None:
    db = postgres_session
    params = TermMiningParameters()
    observe_terms(db, "rosarium", bucket="positive", parameters=params)
    db.commit()
    before = _snapshot(db)
    observe_terms(
        db, "more text", bucket="background",
        parameters=replace(params, half_life_units=200_000),
    )
    with pytest.raises(ValueError, match="settings changed"):
        db.commit()
    db.rollback()
    assert _snapshot(db) == before


def test_block_boundary_does_not_lose_a_crossing_term(postgres_session) -> None:
    db = postgres_session
    text = "x" * 4090 + "\nrosarium\n"
    observe_terms(db, text, bucket="positive")
    db.commit()
    candidate = _candidate(db, "rosarium")
    assert candidate is not None
    evidence = term_candidate_evidence(db, candidate)
    assert evidence["positive_weight"] == pytest.approx(1)
    assert db.get(TopicTermMiningState, 1).input_units == 4098


def test_shared_clock_serializes_concurrent_counts(postgres_session_factory) -> None:
    barrier = Barrier(2)
    params = TermMiningParameters(half_life_units=256)

    def write():
        with postgres_session_factory.begin() as db:
            barrier.wait(timeout=10)
            observe_terms(db, "alpha.\n" * 10, bucket="positive", parameters=params)

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(write) for _ in range(2)]
        for future in futures:
            future.result(timeout=20)
    with postgres_session_factory() as db:
        state = db.get(TopicTermMiningState, 1)
        assert state.input_units == 100
        evidence = term_candidate_evidence(db, _candidate(db, "alpha"))
        assert evidence["positive_weight"] == pytest.approx(
            sum(2 ** (-(100 - end) / 256) for end in range(5, 101, 5))
        )
        assert db.scalar(
            select(func.count()).select_from(TopicTermCandidate)
            .where(TopicTermCandidate.term == "alpha")
        ) == 1


def test_nonword_input_does_not_create_a_statistics_clock(postgres_session) -> None:
    assert observe_terms(postgres_session, "🙂 …\n", bucket="positive") == 0
    postgres_session.commit()
    assert postgres_session.get(TopicTermMiningState, 1) is None


def test_default_expiry_retains_the_last_actual_threshold_tick(postgres_session) -> None:
    db = postgres_session
    observe_terms(db, "echo\n" + "x" * 17, bucket="positive")
    db.commit()
    first = _candidate(db, "echo")
    first_id = first.id
    assert first.expires_at_units == 100_004
    observe_terms(db, "x" * 99_983, bucket="background")
    db.commit()
    current = _candidate(db, "echo")
    assert current.id == first_id
    assert term_candidate_evidence(db, current)["positive_weight"] >= 0.5
    observe_terms(db, "x", bucket="background")
    db.commit()
    assert _candidate(db, "echo") is None


def test_rolled_back_input_does_not_bind_the_transaction_settings(postgres_session) -> None:
    db = postgres_session
    with db.begin():
        savepoint = db.begin_nested()
        observe_terms(db, "discarded", bucket="positive")
        savepoint.rollback()
        observe_terms(
            db, "retained", bucket="background",
            parameters=TermMiningParameters(half_life_units=128),
        )
    assert _candidate(db, "discarded") is None
    assert _candidate(db, "retained") is not None
    assert db.get(TopicTermMiningState, 1).parameters_json["half_life_units"] == 128


def test_first_observation_starts_a_manual_terms_exposure(postgres_session) -> None:
    db = postgres_session
    observe_terms(db, "background.\n" * 80, bucket="background")
    db.commit()
    before = db.get(TopicTermMiningState, 1).input_units
    db.add(TopicTermCandidate(term="rosarium", is_approved=True))
    db.commit()
    observe_terms(db, "rosarium", bucket="positive")
    db.commit()
    candidate = _candidate(db, "rosarium")
    assert candidate.started_at_units == before
    assert candidate.is_approved is True
    evidence = term_candidate_evidence(db, candidate)
    assert evidence["background_exposure"] == pytest.approx(0, abs=1e-12)
    assert evidence["positive_weight"] == 1


def test_reviewed_terms_keep_contributions_below_automatic_pruning_weight(postgres_session) -> None:
    db = postgres_session
    params = TermMiningParameters(half_life_units=1)
    db.add(TopicTermCandidate(term="rosarium", is_approved=True))
    db.commit()
    observe_terms(db, "rosarium\n" + "x" * 17, bucket="positive", parameters=params)
    db.commit()
    candidate = _candidate(db, "rosarium")
    assert candidate.is_approved is True
    assert term_candidate_evidence(db, candidate)["positive_weight"] == pytest.approx(2 ** -17)


def test_tracked_terms_beyond_discovery_bounds_share_position_weighting(postgres_session) -> None:
    db = postgres_session
    term = "the extraordinary celestial rose observatory society"
    text = f"{term}.\nC++\nrosarium\n"
    tracked = (term, "C++", "rosarium")
    units = observe_terms(db, text, bucket="positive", tracked_terms=tracked)
    assert observe_terms(db, text, bucket="background", tracked_terms=tracked) == units
    db.commit()
    assert db.get(TopicTermMiningState, 1).input_units == 2 * units
    for value in (term, "c++", "rosarium"):
        candidate = _candidate(db, value)
        assert candidate is not None
        evidence = term_candidate_evidence(db, candidate)
        assert evidence["positive_weight"] == pytest.approx(
            evidence["background_weight"] * 2 ** (-units / 100_000)
        )
    assert term_candidate_evidence(db, _candidate(db, "rosarium"))["background_weight"] == 1
