from __future__ import annotations

import json
from dataclasses import replace

import pytest
import regex

from aichiver.learning.topic.streaming_lexicon import LexiconParameters, StreamingLexicon


RELATED = (0.8, 0.15, 0.05)
UNRELATED = (0.02, 0.03, 0.95)


def test_word_learning_survives_zero_teacher_weight_without_invented_topic_evidence():
    lexicon = StreamingLexicon()
    for _ in range(4):
        lexicon.observe("Aurora expedition arrives.", RELATED, weight=0.0)
    assert "aurora" in lexicon.active_terms()
    row = next(row for row in lexicon.candidates() if row["term"] == "aurora")
    assert row["soft_support"] == row["independent_support"] == 0
    assert row["direct_score"] == 0


def test_repeated_navigation_is_one_observation_and_weak_is_related():
    lexicon = StreamingLexicon()
    lexicon.observe("Aurora " * 50, (0.0, 1.0, 0.0), labeled=True)
    state = lexicon.to_payload()["terms"]["aurora"]
    assert state["support"] == 1
    assert state["occurrences"] == 3
    assert state["labeled"] == (0.0, 1.0, 0.0)
    assert state["soft"] == (0.0, 0.0, 0.0)
    assert "aurora" not in lexicon.active_terms()


def test_fixed_sentence_fragments_need_new_boundary_evidence_to_become_words():
    lexicon = StreamingLexicon()
    for _ in range(5):
        lexicon.observe("aurora expedition arrives", RELATED)
    assert "aurora" in lexicon.active_terms()
    assert "aurora expedition" not in lexicon.active_terms()
    for text in ("aurora expedition departs", "aurora expedition returns"):
        lexicon.observe(text, RELATED)
    assert "aurora expedition" in lexicon.active_terms()


def test_multiple_line_breaks_keep_icu_and_original_span_offsets_aligned():
    lexicon = StreamingLexicon()
    for _ in range(4):
        lexicon.observe("\n\nAurora\n\nexpedition\n\nภาษาไทย", RELATED)
    assert "aurora" in lexicon.active_terms()
    assert "expedition" in lexicon.active_terms()
    assert all("\n" not in term for term in lexicon.active_terms())


@pytest.mark.parametrize("prefix", ["", "ខ្មែ ", "🦉 ខ្មែ "])
def test_khmer_conjunct_keeps_word_occurrences_and_following_boundaries_aligned(prefix):
    # Real archived-page reproducer: ICU 74 and newer regex Unicode rules split
    # this Khmer conjunct differently. A preceding conjunct must not shift the
    # coordinates of subsequent words either.
    lexicon = StreamingLexicon()
    lexicon.observe(prefix + "ខ្មែ", RELATED, labeled=True)
    state = lexicon.to_payload()["terms"]["ខ្មែ"]
    assert state["occurrences"] == (2 if prefix else 1)
    assert state["word_support"] == state["support"] == 1
    assert state["labeled"] == RELATED
    assert state["right"] == ({"ខ្": 1.0, "$": 1.0} if prefix else {"$": 1.0})


def test_word_after_khmer_conjunct_retains_its_exact_original_context():
    lexicon = StreamingLexicon()
    lexicon.observe("ខ្មែ aurora expedition!", RELATED)
    terms = lexicon.to_payload()["terms"]
    assert terms["aurora"]["left"] == {"មែ": 1.0}
    assert terms["aurora"]["right"] == {"e": 1.0}
    assert terms["expedition"]["left"] == {"a": 1.0}
    assert terms["expedition"]["right"] == {"!": 1.0}


@pytest.mark.parametrize("body, tail", [
    ("普通正文介绍相关事件。" * 500, "雾栈喵星引擎"),
    ("ข้อมูลทั่วไปเกี่ยวกับเหตุการณ์ " * 300, "แมวเมฆ"),
])
def test_bounded_raw_candidates_include_unknown_names_at_long_document_tail(body, tail):
    lexicon = StreamingLexicon()
    lexicon.observe(body + tail, RELATED)
    terms = lexicon.to_payload()["terms"]
    assert tail in terms
    assert len(terms) <= lexicon.parameters.max_observation_terms
    assert all(not regex.match(r"\p{M}", term) for term in terms)


def test_soft_statistics_and_independent_statistics_are_distinct_and_signed():
    lexicon = StreamingLexicon()
    for _ in range(5):
        lexicon.observe("Aurora northern expedition.", RELATED)
        lexicon.observe("Casino roulette betting.", UNRELATED)
    rows = {row["term"]: row for row in lexicon.candidates(100)}
    assert rows["aurora"]["direct_score"] > 0
    assert rows["casino"]["direct_score"] < 0
    assert rows["aurora"]["independent_support"] == 0
    lexicon.observe("Aurora northern expedition.", (1.0, 0.0, 0.0), labeled=True)
    row = next(row for row in lexicon.candidates(100) if row["term"] == "aurora")
    assert row["independent_support"] == 1


def test_propagation_reads_direct_scores_only_and_never_changes_evidence():
    lexicon = StreamingLexicon(anchor_scores={"seed": 2.0})
    for term in ("middle", "distant"):
        lexicon.review(term, "pin")
    payload = lexicon.to_payload()
    for state in payload["terms"].values():
        state["support"] = state["word_support"] = 10.0
    payload["terms"]["middle"]["neighbors"] = {"seed": 10.0, "distant": 10.0}
    payload["terms"]["distant"]["neighbors"] = {"middle": 10.0}
    lexicon = StreamingLexicon.from_payload(payload)
    before = lexicon.to_payload()
    scores = dict(lexicon.scores())
    assert scores["middle"] > 0
    assert scores["distant"] == 0
    assert dict(lexicon.scores()) == scores
    assert lexicon.to_payload() == before


def test_new_words_affect_next_prediction_and_fusion_preserves_strong_weak_ratio():
    lexicon = StreamingLexicon()
    base = (0.2, 0.3, 0.5)
    initial = lexicon.fuse(base, "aurora")
    for _ in range(5):
        lexicon.observe("Aurora northern expedition.", RELATED)
        lexicon.observe("Casino roulette betting.", UNRELATED)
    served = lexicon.fuse(base, "aurora")
    assert initial.probabilities == base
    assert served.probabilities[2] < base[2]
    assert served.probabilities[0] / served.probabilities[1] == pytest.approx(2 / 3)
    assert sum(served.probabilities) == pytest.approx(1)
    previous = lexicon.fusion_weight
    lexicon.update_fusion(served, (0.0, 0.0, 1.0))
    assert lexicon.fusion_weight < previous
    assert initial.probabilities == base


def test_candidate_active_and_manual_capacities_and_expiry_are_real():
    params = replace(LexiconParameters(), candidate_limit=20, candidate_bytes=8_000,
                     active_limit=2, active_bytes=40, decision_limit=1,
                     half_life_observations=2.0, enter_support=1.1, exit_support=0.7)
    lexicon = StreamingLexicon(params)
    lexicon.review("kept", "pin")
    with pytest.raises(ValueError, match="manual word decisions"):
        lexicon.review("other", "veto")
    lexicon.observe("transient", RELATED)
    for index in range(8):
        lexicon.observe(f"replacement{index} common stream vocabulary", UNRELATED)
        payload = lexicon.to_payload()
        assert len(payload["terms"]) <= params.candidate_limit
        assert len(lexicon.active_terms()) <= params.active_limit
        assert sum(len(term.encode()) + 1 for term in lexicon.active_terms()) <= params.active_bytes
        assert lexicon._state_bytes() <= params.candidate_bytes
    assert "transient" not in lexicon.to_payload()["terms"]
    assert "kept" in lexicon.active_terms()
    lexicon.review("kept", "veto")
    lexicon.observe("kept kept kept", RELATED)
    assert "kept" not in lexicon.to_payload()["terms"]
    assert lexicon.candidates()[0]["status"] == "veto"


def test_checkpoint_roundtrip_keeps_aggregates_without_sample_history():
    lexicon = StreamingLexicon()
    text = "Aurora expedition visits distant coastline."
    lexicon.observe(text, RELATED)
    lexicon.review("aurora", "pin")
    raw = json.dumps(lexicon.to_payload())
    restored = StreamingLexicon.from_payload(json.loads(raw))
    assert restored.to_payload() == lexicon.to_payload()
    assert text not in raw
    assert not ({"pages", "samples", "url_id", "feature_blob", "text"} & set(restored.to_payload()))
    restored.observe("Casino roulette betting", UNRELATED)
    lexicon.observe("Casino roulette betting", UNRELATED)
    assert restored.to_payload() == lexicon.to_payload()


def test_veto_capacity_failure_does_not_change_existing_decisions():
    lexicon = StreamingLexicon(replace(LexiconParameters(), decision_bytes=8))
    lexicon.review("alpha", "veto")
    before = lexicon.to_payload()
    with pytest.raises(ValueError, match="capacity"):
        lexicon.review("longerword", "veto")
    assert lexicon.to_payload() == before
