from __future__ import annotations

import pytest

from aichiver.crawl.learning.providers import (
    MAX_EVIDENCE_EXCERPT_CHARS,
    PageLabelChoice,
    PageLabelDecision,
    PageLabelRequest,
    ProviderDecisionError,
    ProviderEvidence,
    ProviderProvenance,
    page_label_decision_from_payload,
    validate_page_label_decision,
)
from aichiver.db.enums import PageLabelSource, TopicPageLabel
from aichiver.learning.topic.features import extract_page_features

_READABLE = "<main><p>Rosarium topic evidence has enough stable readable words to review.</p></main>"
_LLM = ProviderProvenance(PageLabelSource.LLM, "openai", "gpt-example", "page-label-rubric-v1")
_VALID = {
    "label": "weak",
    "confidence": 0.7,
    "reason_codes": ["partly_relevant"],
    "evidence": [{"code": "primary_content", "excerpt": "Some   useful content."}],
}


def _request(text: str = _READABLE) -> PageLabelRequest:
    return PageLabelRequest(url_id=7, features=extract_page_features(text, approved_terms=("rosarium",)), evidence_complete=True)


def _parse(payload: dict[str, object], text: str = _READABLE) -> PageLabelDecision:
    return page_label_decision_from_payload(payload, provenance=_LLM, request=_request(text))


def test_decision_exposes_persistence_semantics() -> None:
    strong = PageLabelDecision(PageLabelChoice.STRONG, 0.9, _LLM, ("on_topic",), (ProviderEvidence("c", "e"),))
    abstain = PageLabelDecision(PageLabelChoice.ABSTAIN, 0.2, _LLM, ("insufficient_content",), ())

    assert (strong.should_persist, strong.persistent_label) == (True, TopicPageLabel.STRONG)
    assert (abstain.should_persist, abstain.persistent_label) == (False, None)


def test_provider_payload_excludes_identity_url_and_state() -> None:
    request = _request()
    payload = request.prompt_payload()

    assert request.has_sufficient_evidence is True
    assert not {"url_id", "url", "score", "indices"} & set(payload)
    assert payload["keyword_matches"] == [{"term": "rosarium", "kind": "approved", "occurrences": 1}]


def test_insufficient_page_evidence_can_only_abstain() -> None:
    request = _request("<p>tiny</p>")
    negative = PageLabelDecision(PageLabelChoice.IRRELEVANT, 0.8, _LLM, ("off_topic",), (ProviderEvidence("c", "e"),))
    abstain = PageLabelDecision(PageLabelChoice.ABSTAIN, 0.5, _LLM, ("insufficient_content",), ())

    with pytest.raises(ProviderDecisionError, match="requires abstain"):
        validate_page_label_decision(request, negative)
    assert validate_page_label_decision(request, abstain) is abstain


def test_llm_payload_is_parsed_strictly_once() -> None:
    parsed = _parse(_VALID)

    assert parsed.label is PageLabelChoice.WEAK
    assert parsed.evidence == (ProviderEvidence("primary_content", "Some useful content."),)


@pytest.mark.parametrize("change,match", [
    ({"extra": "x"}, "unknown extra"),
    ({"confidence": True}, "confidence"),
    ({"confidence": 0.0}, "positive confidence"),
    ({"reason_codes": ["Bad Code"]}, "reason_codes"),
    ({"reason_codes": ["same", "same"]}, "reason_codes"),
    ({"evidence": []}, "requires evidence"),
    ({"evidence": [{"code": "c", "excerpt": "x" * (MAX_EVIDENCE_EXCERPT_CHARS + 1)}]}, "bounded code"),
    ({"evidence": [{"code": "c", "excerpt": "t", "raw_dom": "x"}]}, "fields are invalid"),
    ({"label": "maybe"}, "label is invalid"),
])
def test_llm_payload_outside_the_contract_is_rejected(change: dict[str, object], match: str) -> None:
    with pytest.raises(ProviderDecisionError, match=match):
        _parse({**_VALID, **change})
