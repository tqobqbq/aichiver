from __future__ import annotations

import pytest

from aichiver.application.learning.label_authority import PageLabel, PageLabelSource
from aichiver.application.learning.providers import (
    MAX_EVIDENCE_EXCERPT_CHARS,
    PageLabelChoice,
    PageLabelDecision,
    PageLabelProvider,
    PageLabelRequest,
    ProviderDecisionError,
    ProviderEvidence,
    ProviderProvenance,
    TermDecision,
    TermDecisionChoice,
    TermDecisionProvider,
    TermDecisionRequest,
    page_label_decision_from_payload,
    request_page_label,
    request_term_decision,
    term_decision_from_payload,
    validate_page_label_decision,
)
from aichiver.learning.topic.features import extract_page_features


def _page_request(text: str, *, complete: bool = True) -> PageLabelRequest:
    return PageLabelRequest(
        url_id=7,
        features=extract_page_features(text, approved_terms=("rosarium",)),
        evidence_complete=complete,
    )


def _human() -> ProviderProvenance:
    return ProviderProvenance(
        source=PageLabelSource.HUMAN,
        provider="operator-ui",
        model=None,
        prompt_version="page-label-rubric-v1",
    )


def _llm() -> ProviderProvenance:
    return ProviderProvenance(
        source=PageLabelSource.LLM,
        provider="openai",
        model="gpt-example",
        prompt_version="page-label-rubric-v1",
    )


def _evidence() -> tuple[ProviderEvidence, ...]:
    return (
        ProviderEvidence(
            code="primary_content",
            excerpt="A bounded excerpt supports the decision.",
        ),
    )


def test_page_decision_exposes_persistence_and_training_semantics() -> None:
    strong = PageLabelDecision(
        label=PageLabelChoice.STRONG,
        confidence=0.9,
        provenance=_human(),
        reason_codes=("on_topic",),
        evidence=_evidence(),
    )
    abstain = PageLabelDecision(
        label=PageLabelChoice.ABSTAIN,
        confidence=0.2,
        provenance=_llm(),
        reason_codes=("insufficient_content",),
        evidence=(),
    )

    assert strong.should_persist is True
    assert strong.persistent_label is PageLabel.STRONG
    assert strong.training_target == 1.0
    assert abstain.should_persist is False
    assert abstain.persistent_label is None
    assert abstain.training_target is None


def test_page_provider_request_payload_excludes_identity_url_and_state() -> None:
    request = _page_request(
        "<main><p>Rosarium topic evidence has enough stable readable words to review.</p></main>"
    )

    payload = request.prompt_payload()

    assert request.has_sufficient_evidence is True
    assert payload["readable_text"]
    assert "url_id" not in payload
    assert "url" not in payload
    assert "score" not in payload
    assert "indices" not in payload
    assert payload["keyword_matches"] == [
        {"term": "rosarium", "kind": "approved", "occurrences": 1}
    ]


def test_insufficient_page_evidence_can_only_abstain() -> None:
    request = _page_request("<p>tiny</p>")
    negative = PageLabelDecision(
        label=PageLabelChoice.IRRELEVANT,
        confidence=0.8,
        provenance=_llm(),
        reason_codes=("off_topic",),
        evidence=_evidence(),
    )
    abstain = PageLabelDecision(
        label=PageLabelChoice.ABSTAIN,
        confidence=0.5,
        provenance=_llm(),
        reason_codes=("insufficient_content",),
        evidence=(),
    )

    with pytest.raises(ProviderDecisionError, match="requires abstain"):
        validate_page_label_decision(request, negative)
    assert validate_page_label_decision(request, abstain) is abstain


def test_strict_page_payload_parser_rejects_unknowns_and_bad_scalars() -> None:
    valid = {
        "label": "weak",
        "confidence": 0.7,
        "reason_codes": ["partly_relevant"],
        "evidence": [
            {"code": "primary_content", "excerpt": "Some useful content."}
        ],
    }

    parsed = page_label_decision_from_payload(valid, provenance=_llm())
    assert parsed.label is PageLabelChoice.WEAK
    assert parsed.persistence_metadata()["model"] == "gpt-example"

    with pytest.raises(ProviderDecisionError, match="unknown extra"):
        page_label_decision_from_payload(
            {**valid, "extra": "not allowed"},
            provenance=_llm(),
        )
    with pytest.raises(ProviderDecisionError, match="confidence"):
        page_label_decision_from_payload(
            {**valid, "confidence": True},
            provenance=_llm(),
        )
    with pytest.raises(ProviderDecisionError, match="fields are invalid"):
        page_label_decision_from_payload(
            {
                **valid,
                "evidence": [
                    {
                        "code": "primary_content",
                        "excerpt": "text",
                        "raw_dom": "forbidden",
                    }
                ],
            },
            provenance=_llm(),
        )


def test_provider_metadata_and_evidence_are_strictly_bounded() -> None:
    with pytest.raises(ValueError, match="must claim an LLM model"):
        ProviderProvenance(
            source=PageLabelSource.LLM,
            provider="openai",
            model=None,
            prompt_version="v1",
        )
    with pytest.raises(ValueError, match="must not claim"):
        ProviderProvenance(
            source=PageLabelSource.HUMAN,
            provider="operator",
            model="spoofed-model",
            prompt_version="v1",
        )
    with pytest.raises(ValueError, match="character bound"):
        ProviderEvidence(
            code="primary_content",
            excerpt="x" * (MAX_EVIDENCE_EXCERPT_CHARS + 1),
        )


def test_page_provider_protocol_is_checked_without_synthesizing_failures() -> None:
    request = _page_request(
        "<p>one two three four five six seven stable words for review</p>"
    )

    class Provider:
        def label(self, observed: PageLabelRequest) -> PageLabelDecision:
            assert observed is request
            return PageLabelDecision(
                label=PageLabelChoice.WEAK,
                confidence=0.8,
                provenance=_llm(),
                reason_codes=("partly_relevant",),
                evidence=_evidence(),
            )

    class FailedProvider:
        def label(self, _observed: PageLabelRequest) -> PageLabelDecision:
            raise RuntimeError("provider unavailable")

    assert isinstance(Provider(), PageLabelProvider)
    assert request_page_label(Provider(), request).label is PageLabelChoice.WEAK
    with pytest.raises(RuntimeError, match="provider unavailable"):
        request_page_label(FailedProvider(), request)


def test_term_provider_contract_keeps_abstain_out_of_persistence() -> None:
    request = TermDecisionRequest(
        candidate_id=9,
        term="  Rosarium  ",
        evidence=_evidence(),
        evidence_complete=True,
    )
    payload = {
        "decision": "approve",
        "confidence": 0.9,
        "reason_codes": ["positive_lift"],
        "evidence": [
            {"code": "primary_content", "excerpt": "Observed across positive pages."}
        ],
    }
    decision = term_decision_from_payload(
        payload,
        provenance=_llm(),
        request=request,
    )

    assert request.term == "Rosarium"
    assert decision.decision is TermDecisionChoice.APPROVE
    assert decision.should_persist is True
    assert decision.is_approved is True

    abstain = TermDecision(
        decision=TermDecisionChoice.ABSTAIN,
        confidence=0.4,
        provenance=_llm(),
        reason_codes=("insufficient_corpus",),
        evidence=(),
    )
    assert abstain.should_persist is False
    assert abstain.is_approved is None


def test_term_provider_requires_evidence_and_implements_protocol() -> None:
    request = TermDecisionRequest(
        candidate_id=9,
        term="Rosarium",
        evidence=(),
        evidence_complete=False,
    )
    abstain = TermDecision(
        decision=TermDecisionChoice.ABSTAIN,
        confidence=0.1,
        provenance=_llm(),
        reason_codes=("insufficient_corpus",),
        evidence=(),
    )

    class Provider:
        def decide(self, observed: TermDecisionRequest) -> TermDecision:
            assert observed is request
            return abstain

    assert isinstance(Provider(), TermDecisionProvider)
    assert request_term_decision(Provider(), request) is abstain
