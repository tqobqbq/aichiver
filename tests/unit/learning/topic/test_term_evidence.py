from dataclasses import replace
from types import SimpleNamespace

import pytest

from aichiver.learning.topic.term_evidence import (
    EvidenceParameters,
    TermCandidateEvidence,
    matched_terms,
    term_spans,
)


def proposal(term, source="paired_quote", priority=0.9):
    return SimpleNamespace(term=term, source=source, priority=priority)


REFERENCE = ("ordinary page about weather",) * 1990 + ("ordinary page about a harbor",) * 10


def test_birth_page_does_not_validate_itself_and_single_site_boilerplate_is_rejected():
    model = TermCandidateEvidence(reference=REFERENCE)
    model.observe("星灯りの航路 の話", [proposal("星灯りの航路")], apex_key=1)
    born = model.evidence("星灯りの航路")
    assert born["discovery_positive_hits"] == 1
    assert born["positive_hits"] == born["positive_exposure"] == 0
    assert born["positive_hosts"] == 1

    # Repeating 10 times on the SAME host (BBS template / sidebar boilerplate) must NEVER validate!
    for i in range(10):
        model.observe(f"第{i}回 星灯りの航路 を読む", [], apex_key=1)
    row = model.evidence("星灯りの航路")
    assert row["positive_hits"] == 10
    assert row["positive_hosts"] == 1
    assert row["evidence_status"] == "pending"
    assert model.contrasting_terms() == ()


def test_dual_contrast_host_dispersion_coherence_and_branching_entropy():
    params = replace(
        EvidenceParameters(),
        min_positive_hosts=3,
        tier_a_min_positive_hosts=4,
        min_boundary_entropy=0.35,
    )
    model = TermCandidateEvidence(
        fixed=("primary_anchor", "generic_trap"),
        primary=("primary_anchor",),
        reference=REFERENCE,
        parameters=params,
        auditable_approved=("generic_trap",),
    )
    # 5 diverse positive hosts with varied left/right contexts around `nebula`, co-occurring with `primary_anchor`
    contexts = [
        ("about nebula guide primary_anchor", 101),
        ("read nebula story primary_anchor", 102),
        ("old nebula archive primary_anchor", 103),
        ("new nebula index primary_anchor", 104),
        ("fan nebula notes primary_anchor", 105),
    ]
    for idx, (text, host) in enumerate(contexts):
        props = [proposal(t) for t in ("nebula", "harbor", "weather")] if idx == 0 else []
        model.observe(f"{text} harbor weather generic_trap", props, is_positive=True, apex_key=host)

    # 15 hard-negative hosts containing `weather`, `harbor`, `generic_trap`, and `shopify_cart`, NOT `nebula`
    for h in range(200, 215):
        model.observe(
            "generic_trap weather harbor shopify_cart checkout page",
            [proposal("shopify_cart")],
            is_positive=False,
            apex_key=h,
        )

    assert "nebula" in dict(model.tier_a_terms())
    assert "weather" not in model.contrasting_terms()
    assert "harbor" not in model.contrasting_terms()
    assert "shopify_cart" in model.mined_negative_terms()
    # Base approved term `generic_trap` appeared on 5 pos vs 15 neg -> empirical precision downweighted < 1.0
    audited = model.audited_profile_weights()
    assert audited["generic_trap"] < 0.7


def test_online_background_reservoir_works_without_static_reference():
    params = replace(EvidenceParameters(), min_positive_hosts=2, min_bg_hosts=20, min_lift=5.0, min_boundary_entropy=0.2)
    model = TermCandidateEvidence(fixed=("anchor",), primary=("anchor",), parameters=params)
    # Before background reservoir populates, no term validates
    for h in range(1, 5):
        model.observe(f"p{h} rosarium_guild story{h} anchor", [proposal("rosarium_guild")] if h == 1 else [], apex_key=h)
    assert model.contrasting_terms() == ()

    # Feed 40 distinct background hosts
    for h in range(500, 540):
        model.observe_background(f"ordinary webpage {h} weather forecast news", apex_key=h)
    assert "rosarium_guild" in model.contrasting_terms()


def test_subsumption_drops_contained_fragments_on_same_hosts():
    params = replace(EvidenceParameters(), min_positive_hosts=2, min_boundary_entropy=0.0, min_coherence=0.0)
    model = TermCandidateEvidence(reference=REFERENCE, parameters=params)
    for h in range(1, 5):
        text = f"a{h} 小笠原祥子 b{h}"
        props = [proposal("小笠原祥子"), proposal("笠原祥")] if h == 1 else []
        model.observe(text, props, is_positive=True, apex_key=h)
    validated = set(model.contrasting_terms())
    assert "小笠原祥子" in validated
    assert "笠原祥" not in validated


def test_fixed_terms_and_fragments_of_primary_names_are_excluded_and_matches_are_exact():
    model = TermCandidateEvidence(["架空の物語", "星野灯"], ["架空の物語"])
    model.observe("架空の物語 星野灯 星野", [proposal(term) for term in ("架空", "架空の物語", "星野灯", "星野")])
    assert set(model.terms) == {"星野"}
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


def test_eviction_and_checkpoint_v3_round_trip():
    model = TermCandidateEvidence(reference=REFERENCE, parameters=replace(EvidenceParameters(), candidate_limit=1))
    model.observe("alpha", [proposal("alpha")], apex_key=1)
    model.observe("beta", [proposal("beta")], apex_key=2)
    assert set(model.terms) == {"beta"}
    model.observe("alpha", [proposal("alpha")], apex_key=3)
    assert set(model.terms) == {"alpha"}
    assert model.evidence("alpha")["positive_exposure"] == 0
    model.observe("alpha story", [], apex_key=4)
    model.observe("alpha notes", [], apex_key=5)
    payload = model.to_payload()
    assert payload["evictions"] == 2
    assert payload["version"] == 3
    restored = TermCandidateEvidence.from_payload(payload, REFERENCE)
    assert restored.to_payload() == payload
    assert restored.candidates() == model.candidates()


def test_manual_decisions_survive_limits_without_inventing_evidence():
    model = TermCandidateEvidence()
    model.observe("nebula", [proposal("nebula")])
    result = model.candidates({"lost word": "pin", "rejected": "veto"}, limit=0)
    assert result["candidate_total"] == 0
    assert result["pending_total"] == 1
    assert result["pending_items"] == []
    assert [row["term"] for row in result["items"]] == ["lost word", "rejected"]
    assert all(row["evidence_status"] == "unobserved" for row in result["items"])


@pytest.mark.parametrize("change", [{"hits": 1}, {"birth": 2}])
def test_checkpoint_rejects_impossible_evidence(change):
    model = TermCandidateEvidence()
    model.observe("nebula", [proposal("nebula")])
    payload = model.to_payload()
    payload["terms"]["nebula"].update(change)
    with pytest.raises(ValueError, match="window"):
        TermCandidateEvidence.from_payload(payload)
