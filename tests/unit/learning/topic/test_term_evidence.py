from dataclasses import replace
from types import SimpleNamespace

import pytest

from aichiver.learning.topic.term_evidence import EvidenceParameters, TermCandidateEvidence, matched_terms, term_spans


def proposal(term, source="quoted", priority=4):
    return SimpleNamespace(term=term, source=source, priority=priority)


REFERENCE = ("ordinary page about weather",) * 1990 + ("ordinary page about a harbor",) * 10


def test_birth_page_does_not_validate_itself_and_each_next_positive_counts_once():
    model = TermCandidateEvidence()
    model.observe("星灯りの航路", [proposal("星灯りの航路")])
    born = model.evidence("星灯りの航路")
    assert born["discovery_positive_hits"] == 1
    assert born["positive_hits"] == born["positive_exposure"] == 0
    assert born["positive_rate"] is None and born["lift"] is None
    model.observe("星灯りの航路 " * 20, [])
    assert model.evidence("星灯りの航路")["positive_hits"] == 1
    model.observe("something else", [])
    row = model.evidence("星灯りの航路")
    assert (row["positive_hits"], row["positive_exposure"], row["positive_rate"]) == (1, 2, .5)
    assert (row["reference_hits"], row["evidence_status"]) == (None, "pending")


def test_a_term_is_validated_by_its_lift_over_the_reference_pages():
    model = TermCandidateEvidence(reference=REFERENCE)
    model.observe("nebula harbor weather", [proposal(term) for term in ("nebula", "harbor", "weather")])
    model.observe("nebula harbor weather", [])
    assert model.candidates()["candidate_total"] == 0
    assert model.candidates()["pending_total"] == 3
    model.observe("nebula harbor weather", [])

    rows = {term: model.evidence(term) for term in ("nebula", "harbor", "weather")}
    assert [rows[term]["reference_hits"] for term in rows] == [0, 10, 13]  # counting stops once out of reach
    assert rows["nebula"]["lift"] > 100 > rows["harbor"]["lift"] > rows["weather"]["lift"]
    assert model.contrasting_terms() == ("nebula",)
    assert model.candidates()["evidence"] == {
        "kind": "later_positive_observations_against_reference_pages",
        "positive_observations": 3, "reference_pages": 2000, "min_positive_hits": 2, "min_lift": 100,
    }
    for _ in range(40):
        model.observe("another relevant page", [])
    assert model.contrasting_terms() == ()  # two hits in forty-two later positives is no longer a lift


def test_no_reference_pages_validate_no_term():
    model = TermCandidateEvidence()
    for _ in range(5):
        model.observe("nebula", [proposal("nebula")])
    assert model.evidence("nebula")["lift"] < 1 and model.contrasting_terms() == ()


def test_fixed_terms_and_fragments_of_primary_names_are_excluded_and_matches_are_exact():
    model = TermCandidateEvidence(["架空の物語", "星野灯"], ["架空の物語"])
    model.observe("架空の物語 星野灯 星野", [proposal(term) for term in ("架空", "架空の物語", "星野灯", "星野")])
    assert set(model.terms) == {"星野"}  # a fragment of another approved term stays a candidate
    assert matched_terms("cafés café", ["café", "caf", "afés"]) == {"café"}
    assert matched_terms("nai\u0308ve", ["nai", "nai\u0308ve"]) == {"nai\u0308ve"}


def test_latin_compounds_have_the_same_discovery_and_validation_boundaries():
    model = TermCandidateEvidence()
    model.observe("well-known don't", [proposal(t) for t in ("well", "known", "don", "t", "well-known", "don't")])
    assert set(model.terms) == {"well-known", "don't"}
    model.observe("well known don t", [])
    assert all(state.hits == 0 for state in model.terms.values())
    model.observe("well-known well-known don't", [])
    assert all(state.hits == 1 for state in model.terms.values())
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
    model = TermCandidateEvidence(reference=REFERENCE, parameters=replace(EvidenceParameters(), candidate_limit=1))
    model.observe("alpha", [proposal("alpha")])
    model.observe("beta", [proposal("beta")])
    assert set(model.terms) == {"beta"}
    model.observe("alpha", [proposal("alpha")])
    assert set(model.terms) == {"alpha"}
    assert model.evidence("alpha")["positive_exposure"] == 0
    model.observe("alpha", [])
    model.observe("alpha", [])
    payload = model.to_payload()
    assert payload["evictions"] == 2
    assert payload["terms"]["alpha"] == {"source": "quoted", "priority": 4, "birth": 3, "hits": 2, "reference_hits": 0}
    restored = TermCandidateEvidence.from_payload(payload, REFERENCE)
    assert restored.to_payload() == payload
    assert restored.candidates() == model.candidates()
    with pytest.raises(ValueError, match="another reference sample"):
        TermCandidateEvidence.from_payload(payload, REFERENCE[1:])


def test_manual_decisions_survive_limits_without_inventing_evidence():
    model = TermCandidateEvidence()
    model.observe("nebula", [proposal("nebula")])
    result = model.candidates({"lost word": "pin", "rejected": "veto"}, limit=0)
    assert result["candidate_total"] == 0
    assert result["pending_total"] == 1
    assert result["pending_items"] == []
    assert [row["term"] for row in result["items"]] == ["lost word", "rejected"]
    assert all(row["evidence_status"] == "unobserved" for row in result["items"])


@pytest.mark.parametrize("change", [{"hits": 1}, {"reference_hits": 0}, {"birth": 2}])
def test_checkpoint_rejects_impossible_evidence_and_does_not_mutate_model(change):
    model = TermCandidateEvidence()
    model.observe("nebula", [proposal("nebula")])
    payload = model.to_payload()
    payload["terms"]["nebula"].update(change)
    with pytest.raises(ValueError, match="window"):
        TermCandidateEvidence.from_payload(payload)
    assert model.evidence("nebula")["positive_hits"] == 0
