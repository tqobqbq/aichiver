from __future__ import annotations

import pytest
from pydantic import ValidationError

from aichiver.crawl.learning.providers import (
    PageLabelChoice, PageLabelDecision, PageLabelRequest,
    ProviderProvenance, PageLabelOutput,
)
from aichiver.db.enums import PageDiscoveryLabel, PageLabelSource, TopicPageLabel
from tests.helpers.crawl import extract_page_features

_READABLE = "<main><p>Rosarium topic evidence has enough stable readable words to review.</p></main>"
_LLM = ProviderProvenance(PageLabelSource.LLM, "codex", "fixed-model", "page-label-rubric-v2")
_VALID = {"direct": "weak", "discovery": "useful"}


def _request(text: str = _READABLE) -> PageLabelRequest:
    return PageLabelRequest(url_id=7, features=extract_page_features(text, approved_terms=("rosarium",)))


def _parse(payload: dict[str, object]) -> PageLabelDecision:
    output = PageLabelOutput.model_validate(payload)
    return PageLabelDecision(label=output.direct, discovery=output.discovery, provenance=_LLM)


def test_two_independent_labels_expose_persistence_semantics() -> None:
    strong = _parse({"direct": "strong", "discovery": "unknown"})
    unknown = _parse({"direct": "abstain", "discovery": "unknown"})
    directory = _parse({"direct": "abstain", "discovery": "useful"})
    assert (strong.should_persist, strong.persistent_label) == (True, TopicPageLabel.STRONG)
    assert (unknown.should_persist, unknown.persistent_label) == (False, None)
    assert (directory.should_persist, directory.persistent_label) == (True, None)
    assert directory.discovery is PageDiscoveryLabel.USEFUL


def test_provider_gets_only_extracted_text() -> None:
    request = _request('<h1>Rosarium</h1><p>Useful article with enough words for topic review.</p>'
                       '<a href="https://private.example/secret">More topic articles</a>')
    payload = request.prompt_payload()
    assert set(payload) == {"text"}
    assert "<a> More topic articles </a>" in payload["text"]
    assert "private.example" not in payload["text"]
    assert request.skip_reason is None


def test_output_contract_requires_only_two_enums() -> None:
    parsed = _parse(_VALID)
    assert parsed.label is PageLabelChoice.WEAK
    assert parsed.discovery is PageDiscoveryLabel.USEFUL
    schema = PageLabelOutput.model_json_schema()
    assert set(schema["properties"]) == {"direct", "discovery"}
    assert "$defs" not in schema
    for name in ("direct", "discovery"):
        prop = schema["properties"][name]
        assert "$ref" not in prop
        assert prop["type"] == "string"
        assert "enum" in prop and "x-enum-labels" in prop


@pytest.mark.parametrize("payload", [
    {"direct": "maybe", "discovery": "useful"},
    {"direct": "weak", "discovery": 1},
    {"direct": "weak"},
    {**_VALID, "confidence": .9},
    {**_VALID, "evidence": []},
])
def test_invalid_or_verbose_output_is_rejected(payload) -> None:
    with pytest.raises(ValidationError):
        _parse(payload)


def test_full_evidence_negative_decision_is_preserved() -> None:
    negative = _parse({"direct": "irrelevant", "discovery": "not_useful"})
    positive = _parse(_VALID)
    assert negative.label is PageLabelChoice.IRRELEVANT
    assert negative.discovery is PageDiscoveryLabel.NOT_USEFUL
    assert positive.label is PageLabelChoice.WEAK
    assert positive.discovery is PageDiscoveryLabel.USEFUL
