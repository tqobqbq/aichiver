from __future__ import annotations

from dataclasses import replace

import pytest

from aichiver.crawl.learning.term_mining import (
    _candidate_evidence,
    _statistics_contract,
    _text_bucket,
)
from aichiver.db.enums import TopicPageLabel
from aichiver.db.models import TopicTermCandidate, TopicTermMiningState
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.topic.term_mining import TermMiningParameters
from aichiver.learning.topic.term_tokens import TokenizationParameters


_VOCABULARY = KeywordMatcherSnapshot.from_terms(
    version="test",
    canonical_name="marimite",
    aliases=("Maria-sama ga Miteru",),
    negative_terms=("shopping",),
    approved_terms=("lillian", "rosarium", "yamayurikai"),
)


@pytest.mark.parametrize(
    ("text", "label", "expected"),
    [
        ("ordinary unrelated text", TopicPageLabel.STRONG, "positive"),
        ("marimite", TopicPageLabel.IRRELEVANT, "background"),
        ("marimite", TopicPageLabel.WEAK, None),
        ("marimite", None, "positive"),
        ("<Maria-sama ga Miteru>", None, "positive"),
        ("ordinary unrelated text", None, "background"),
        ("lillian rosarium yamayurikai", None, None),
        ("marimite shopping", None, "background"),
    ],
)
def test_current_authority_precedes_weak_text_rules(text, label, expected) -> None:
    assert _text_bucket(text, _VOCABULARY, label) == expected


def test_projection_uses_entry_exposure_and_current_clock() -> None:
    params = TermMiningParameters(half_life_units=100, min_exposure_units=1)
    state = TopicTermMiningState(
        id=1, input_units=100, positive_total=80, background_total=90,
        parameters_json=_statistics_contract(params, TokenizationParameters()),
    )
    candidate = TopicTermCandidate(
        term="rosarium", positive_weight=8, background_weight=4,
        start_positive_total=40, start_background_total=20,
        started_at_units=50, updated_at_units=75, expires_at_units=400,
    )
    evidence = _candidate_evidence(candidate, state, params)
    assert evidence["positive_weight"] == pytest.approx(8 * 2 ** -0.25)
    assert evidence["background_weight"] == pytest.approx(4 * 2 ** -0.25)
    assert evidence["positive_exposure"] == pytest.approx(80 - 40 * 2 ** -0.5)
    assert evidence["background_exposure"] == pytest.approx(90 - 20 * 2 ** -0.5)
    assert "capture_id" not in evidence
    assert "run" not in evidence


@pytest.mark.parametrize("has_global_history", [False, True])
def test_unobserved_manual_term_has_no_invented_statistics(has_global_history) -> None:
    state = None if not has_global_history else TopicTermMiningState(
        id=1, input_units=1536, positive_total=1024, background_total=512,
        parameters_json=_statistics_contract(TermMiningParameters(), TokenizationParameters()),
    )
    evidence = _candidate_evidence(
        TopicTermCandidate(term="rosarium", updated_at_units=0), state, TermMiningParameters(),
    )
    assert evidence["positive_exposure"] == 0
    assert evidence["background_exposure"] == 0
    assert evidence["score"] is None
    assert evidence["positive_rate"] is None
    assert evidence["background_rate"] is None
    assert evidence["qualified"] is False


def test_statistical_contract_ignores_display_thresholds_but_binds_input_rules() -> None:
    params = TermMiningParameters()
    tokens = TokenizationParameters()
    contract = _statistics_contract(params, tokens)
    assert contract == _statistics_contract(replace(params, min_rate_lift=8), tokens)
    assert contract != _statistics_contract(replace(params, half_life_units=200_000), tokens)
    assert contract != _statistics_contract(replace(params, prune_weight=0.25), tokens)
    assert contract != _statistics_contract(
        params, replace(tokens, max_cjk_graphemes=tokens.max_cjk_graphemes + 1),
    )
