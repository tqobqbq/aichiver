from __future__ import annotations

from dataclasses import replace

import pytest

from aichiver.crawl.learning.providers import (
    PageLabelChoice, PageLabelDecision, PageLabelRequest, ProviderDecisionError,
    ProviderProvenance, page_label_decision_from_payload, page_label_output_schema,
    validate_page_label_decision,
)
from aichiver.db.enums import PageDiscoveryLabel, PageLabelSource, TopicPageLabel
from aichiver.learning.topic.features import extract_page_features

_READABLE = "<main><p>Rosarium topic evidence has enough stable readable words to review.</p></main>"
_LLM = ProviderProvenance(PageLabelSource.LLM, "codex", "fixed-model", "page-label-rubric-v2")
_VALID = {"direct": "weak", "discovery": "useful"}


def _request(text: str = _READABLE) -> PageLabelRequest:
    return PageLabelRequest(url_id=7, features=extract_page_features(text, approved_terms=("rosarium",)))


def _parse(payload: dict[str, object]) -> PageLabelDecision:
    return page_label_decision_from_payload(payload, provenance=_LLM, request=_request())


def test_two_independent_labels_expose_persistence_semantics() -> None:
    strong = _parse({"direct": "strong", "discovery": "unknown"})
    unknown = _parse({"direct": "abstain", "discovery": "unknown"})
    directory = _parse({"direct": "abstain", "discovery": "useful"})
    assert (strong.should_persist, strong.persistent_label) == (True, TopicPageLabel.STRONG)
    assert (unknown.should_persist, unknown.persistent_label) == (False, None)
    assert (directory.should_persist, directory.persistent_label) == (True, None)
    assert directory.discovery is PageDiscoveryLabel.USEFUL


def test_provider_gets_only_extracted_text_and_clipping_flag() -> None:
    request = _request('<h1>Rosarium</h1><p>Useful article with enough words for topic review.</p>'
                       '<a href="https://private.example/secret">More topic articles</a>')
    payload = request.prompt_payload()
    assert set(payload) == {"text", "truncated"}
    assert "<a> More topic articles </a>" in payload["text"]
    assert "private.example" not in payload["text"]
    assert payload["truncated"] is False


def test_insufficient_evidence_cannot_become_negative_gold() -> None:
    request = _request("<p>tiny</p>")
    with pytest.raises(ProviderDecisionError, match="requires abstain"):
        validate_page_label_decision(request, _parse({"direct": "irrelevant", "discovery": "not_useful"}))
    abstain = _parse({"direct": "abstain", "discovery": "unknown"})
    assert validate_page_label_decision(request, abstain) is abstain


def test_output_contract_requires_only_two_enums() -> None:
    parsed = _parse(_VALID)
    assert parsed.label is PageLabelChoice.WEAK
    assert parsed.discovery is PageDiscoveryLabel.USEFUL
    assert parsed.evidence == parsed.reason_codes == ()
    assert set(page_label_output_schema()["properties"]) == {"direct", "discovery"}


@pytest.mark.parametrize("payload", [
    {"direct": "maybe", "discovery": "useful"},
    {"direct": "weak", "discovery": 1},
    {"direct": "weak"},
    {**_VALID, "confidence": .9},
    {**_VALID, "evidence": []},
])
def test_invalid_or_verbose_output_is_rejected(payload) -> None:
    with pytest.raises(ProviderDecisionError):
        _parse(payload)


def test_clipped_absence_is_unknown_but_positive_evidence_is_usable() -> None:
    request = _request()
    request = replace(request, features=replace(request.features, label_text_truncated=True))
    negative = page_label_decision_from_payload(
        {"direct": "irrelevant", "discovery": "not_useful"}, provenance=_LLM, request=request,
    )
    positive = page_label_decision_from_payload(_VALID, provenance=_LLM, request=request)
    assert not negative.should_persist
    assert positive.label is PageLabelChoice.WEAK
    assert positive.discovery is PageDiscoveryLabel.USEFUL
