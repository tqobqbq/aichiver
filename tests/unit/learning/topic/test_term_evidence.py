from dataclasses import replace
from types import SimpleNamespace

import pytest

from aichiver.learning.topic.term_evidence import EvidenceParameters, TermCandidateEvidence, matched_terms, term_spans


def proposal(term, source="quoted", priority=4):
    return SimpleNamespace(term=term, source=source, priority=priority)


def test_birth_page_does_not_validate_itself_and_each_next_label_counts_once():
    model = TermCandidateEvidence()
    model.observe("星灯りの航路", positive=True, proposals=[proposal("星灯りの航路")])
    born = model.evidence("星灯りの航路")
    assert born["discovery_positive_hits"] == 1
    assert born["positive_hits"] == born["positive_exposure"] == 0
    assert born["positive_rate"] is None
    model.observe("星灯りの航路 " * 20, positive=True, proposals=[])
    assert model.evidence("星灯りの航路")["positive_hits"] == 1
    model.observe("something else", positive=True, proposals=[])
    model.observe("星灯りの航路", positive=False, proposals=[])
    row = model.evidence("星灯りの航路")
    assert (row["positive_hits"], row["positive_exposure"], row["positive_rate"]) == (1, 2, .5)
    assert (row["negative_hits"], row["negative_exposure"], row["negative_rate"]) == (1, 1, 1.)


def test_positive_only_discovery_and_minimum_future_evidence_gate():
    model = TermCandidateEvidence()
    model.observe("background", positive=False, proposals=[proposal("background")])
    assert not model.terms
    model.observe("nebula", positive=True, proposals=[proposal("nebula")])
    for _ in range(20):
        model.observe("background", positive=False, proposals=[])
    model.observe("nebula", positive=True, proposals=[])
    assert model.candidates()["candidate_total"] == 0
    assert model.candidates()["pending_total"] == 1
    model.observe("nebula", positive=True, proposals=[])
    row = model.candidates()["items"][0]
    assert row["term"] == "nebula"
    assert row["contrast_margin"] > 0
    assert row["evidence_status"] == "contrasting"
    for _ in range(20):
        model.observe("nebula", positive=False, proposals=[])
    assert model.candidates()["candidate_total"] == 0


def test_fixed_fragments_excluded_and_exact_unicode_matches():
    model = TermCandidateEvidence(["架空の物語"])
    model.observe("架空の物語", positive=True, proposals=[proposal("架空"), proposal("架空の物語")])
    assert not model.terms
    assert matched_terms("cafés café", ["café", "caf", "afés"]) == {"café"}
    assert matched_terms("nai\u0308ve", ["nai", "nai\u0308ve"]) == {"nai\u0308ve"}


def test_latin_compounds_have_the_same_discovery_and_validation_boundaries():
    model = TermCandidateEvidence()
    model.observe("well-known don't", positive=True,
                  proposals=[proposal(t) for t in ("well", "known", "don", "t", "well-known", "don't")])
    assert set(model.terms) == {"well-known", "don't"}
    model.observe("well known don t", positive=True, proposals=[])
    assert all(state.hits == [0, 0] for state in model.terms.values())
    model.observe("well-known well-known don't", positive=False, proposals=[])
    assert all(state.hits == [0, 1] for state in model.terms.values())
    assert matched_terms("unknown well-known known", ["known"]) == {"known"}


def test_spans_preserve_unicode_boundaries_overlap_and_first_valid_occurrence():
    text = "𠀀︀𠀁𠀂 星星星 nai\u0308ve nai well-known known"
    terms = ["𠀀", "𠀀︀", "𠀁𠀂", "星星", "nai", "nai\u0308ve", "known"]
    expected = [
        ("𠀀︀", 0, 2), ("𠀁𠀂", 2, 4),
        ("星星", 5, 7), ("星星", 6, 8),
        ("nai", text.index(" nai ") + 1, text.index(" nai ") + 4),
        ("nai\u0308ve", 9, 15),
        ("known", len(text) - 5, len(text)),
    ]
    assert list(term_spans(text, iter(terms))) == expected
    assert list(term_spans(text, iter(terms), first_only=True)) == [
        span for span in expected if span != ("星星", 6, 8)
    ]


def test_no_substring_match_does_not_need_unicode_segmentation(monkeypatch):
    def unexpected(_text):
        raise AssertionError("absent terms need no boundary parsing")

    monkeypatch.setattr("aichiver.learning.topic.term_evidence._term_boundaries", unexpected)
    assert matched_terms("unrelated page 星の話", iter(["absent", "銀河"])) == set()
    assert list(term_spans("unrelated page", ())) == []


def test_eviction_reentry_resets_window_and_checkpoint_has_only_bounded_aggregates():
    model = TermCandidateEvidence(parameters=replace(EvidenceParameters(), candidate_limit=1))
    model.observe("alpha", positive=True, proposals=[proposal("alpha")])
    model.observe("beta", positive=True, proposals=[proposal("beta")])
    assert set(model.terms) == {"beta"}
    model.observe("alpha", positive=True, proposals=[proposal("alpha")])
    assert set(model.terms) == {"alpha"}
    assert model.evidence("alpha")["positive_exposure"] == 0
    payload = model.to_payload()
    assert payload["evictions"] == 2
    assert set(payload["terms"]["alpha"]) == {"source", "priority", "birth", "hits"}
    restored = TermCandidateEvidence.from_payload(payload)
    assert restored.to_payload() == payload
    assert restored.candidates() == model.candidates()


def test_manual_decisions_survive_limits_without_inventing_evidence():
    model = TermCandidateEvidence()
    model.observe("nebula", positive=True, proposals=[proposal("nebula")])
    result = model.candidates({"lost word": "pin", "rejected": "veto"}, limit=0)
    assert result["candidate_total"] == 0
    assert result["pending_total"] == 1
    assert result["pending_items"] == []
    assert [row["term"] for row in result["items"]] == ["lost word", "rejected"]
    assert all(row["evidence_status"] == "unobserved" for row in result["items"])


def test_checkpoint_rejects_impossible_hits_and_does_not_mutate_model():
    model = TermCandidateEvidence()
    model.observe("nebula", positive=True, proposals=[proposal("nebula")])
    payload = model.to_payload()
    payload["terms"]["nebula"]["hits"] = [1, 0]
    with pytest.raises(ValueError, match="window"):
        TermCandidateEvidence.from_payload(payload)
    assert model.evidence("nebula")["positive_hits"] == 0
