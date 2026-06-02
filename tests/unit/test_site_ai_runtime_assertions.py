from __future__ import annotations

import pytest

from webarchiver.site_ai.contracts import (
    ContractRoute,
    ExtractionContract,
    FieldSourceAssert,
    HtmlStructureAsserts,
    RecordSchemaContract,
    SemanticPolicyContract,
)
from webarchiver.site_ai.runtime_assertions import SiteAiAssertionError, assert_html_structure


def test_html_structure_assert_rejects_field_inside_forbidden_ancestor() -> None:
    contract = _contract(FieldSourceAssert(required=True, forbidden_ancestors=["nav"]))

    with pytest.raises(SiteAiAssertionError, match="forbidden ancestor"):
        assert_html_structure(
            "<main><article><h1>Title</h1></article><nav><p>Body text</p></nav></main>",
            {"source_url": "u", "body": "Body text", "_field_sources": {"body": "nav p"}},
            contract,
        )


def test_html_structure_assert_requires_allowed_ancestor() -> None:
    contract = _contract(FieldSourceAssert(required=True, allowed_ancestors=["article"]))

    with pytest.raises(SiteAiAssertionError, match="outside allowed ancestors"):
        assert_html_structure(
            "<main><section><p>Body text</p></section></main>",
            {"source_url": "u", "body": "Body text", "_field_sources": {"body": "section p"}},
            contract,
        )


def test_html_structure_assert_rejects_high_link_density() -> None:
    contract = _contract(FieldSourceAssert(required=True, allowed_ancestors=["article"], max_link_density=0.2))

    with pytest.raises(SiteAiAssertionError, match="link density"):
        assert_html_structure(
            "<main><article><p><a href='/a'>Body text mostly link</a></p></article></main>",
            {"source_url": "u", "body": "Body text mostly link", "_field_sources": {"body": "article p"}},
            contract,
        )


def _contract(field_assert: FieldSourceAssert) -> ExtractionContract:
    return ExtractionContract(
        routes=[ContractRoute(name="article", url_patterns=["*"], page_shape="article", extractor="scripts/crawler.py", renderer="templates/record.html")],
        record_schema=RecordSchemaContract(record_type="article", required_fields=["source_url", "body"], key_fields=["source_url"]),
        semantic_policy=SemanticPolicyContract(useful_data=["body"]),
        html_structure_asserts=HtmlStructureAsserts(page_required_selectors=["main"], field_asserts={"body": field_assert}),
    )
