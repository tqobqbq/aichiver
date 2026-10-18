from __future__ import annotations

from aichiver.learning.discovery.features import FeatureNamespace, feature_namespace
from aichiver.learning.discovery.link_features import (
    MAX_HTML_LINK_FEATURES,
    extract_html_link_features,
    link_feature_index,
)
from aichiver.learning.feature_keys import decode_feature_key
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.parsing.links import extract_document_references


def _link(html: str):
    return extract_document_references("https://example.com/", html).html_links[0]


def test_link_features_are_unicode_whitespace_and_url_invariant() -> None:
    first = _link(
        '<main><p>Before <a href="/one">ＲＩＶＥＲ topic</a> after</p></main>'
    )
    second = _link(
        '<main><p>  Before\n<a href="/two">river TOPIC</a>\t after </p></main>'
    )
    matcher = KeywordMatcherSnapshot(
        version="terms-1",
        primary_terms=("river topic",),
    )

    assert extract_html_link_features(
        first,
        source_direct_score=21,
        matcher=matcher,
    ) == extract_html_link_features(
        second,
        source_direct_score=40,
        matcher=matcher,
    )


def test_source_page_direct_value_is_only_one_coarse_bucket_feature() -> None:
    evidence = _link('<main><a href="/story">topic</a></main>')

    low_a = extract_html_link_features(evidence, source_direct_score=-200)
    low_b = extract_html_link_features(evidence, source_direct_score=20)
    medium = extract_html_link_features(evidence, source_direct_score=21)
    high_a = extract_html_link_features(evidence, source_direct_score=81)
    high_b = extract_html_link_features(evidence, source_direct_score=500)

    assert low_a == low_b
    assert high_a == high_b
    assert low_a != medium != high_a
    changed = set(low_a.indices).symmetric_difference(medium.indices)
    assert len(changed) == 2
    assert {feature_namespace(index) for index in changed} == {
        FeatureNamespace.STRUCTURE
    }


def test_link_feature_vector_is_bounded_and_uses_expected_channels() -> None:
    repeated = "河流主题" * 500
    evidence = _link(
        f'<main><p>{repeated}<a href="/story">{repeated}</a>{repeated}</p></main>'
    )
    matcher = KeywordMatcherSnapshot(
        version="terms-1",
        approved_terms=("河流", "主题"),
    )

    vector = extract_html_link_features(
        evidence,
        source_direct_score=50,
        matcher=matcher,
    )

    assert tuple(sorted(set(vector.indices))) == vector.indices
    assert len(vector.indices) <= MAX_HTML_LINK_FEATURES
    assert {feature_namespace(index) for index in vector.indices}.issuperset(
        {
            FeatureNamespace.STRUCTURE,
            FeatureNamespace.ANCHOR,
            FeatureNamespace.CONTEXT,
            FeatureNamespace.LEXICON,
            FeatureNamespace.INTERACTION,
        }
    )


def test_link_feature_identity_is_reversible_and_collision_free() -> None:
    index = link_feature_index(FeatureNamespace.ANCHOR, "word:river")
    decoded = decode_feature_key(index)

    assert decoded is not None
    assert decoded.channel == int(FeatureNamespace.ANCHOR)
    assert decoded.value == "word:river"
    assert index != link_feature_index(FeatureNamespace.ANCHOR, "word:stream")


def test_dynamic_name_is_added_as_neutral_evidence_on_the_next_extraction() -> None:
    evidence = _link('<main><a href="/story">福沢祐巳の紹介</a></main>')
    old = KeywordMatcherSnapshot(version="old")
    new = KeywordMatcherSnapshot(version="new", domain_terms=("福沢祐巳",))
    served = extract_html_link_features(evidence, matcher=old)
    updated = extract_html_link_features(evidence, matcher=new)
    base_words = {index for index in served.indices if decode_feature_key(index).value.startswith("word:")}

    assert base_words.issubset(updated.indices)
    assert link_feature_index(FeatureNamespace.ANCHOR, "domain:福沢祐巳") in updated.indices
    assert link_feature_index(FeatureNamespace.ANCHOR, "domain:福沢祐巳") not in served.indices
    assert extract_html_link_features(evidence, matcher=old) == served


def test_long_anchor_keeps_fallback_lengths_and_tail_content() -> None:
    text = "".join(chr(0x4e00 + offset) for offset in range(100)) + "福沢祐巳"
    evidence = _link(f'<main><a href="/story">{text}</a></main>')
    vector = extract_html_link_features(evidence)
    values = {
        decoded.value for index in vector.indices
        if (decoded := decode_feature_key(index)).channel == FeatureNamespace.ANCHOR
    }
    fallback = {value.removeprefix("ngram:") for value in values if value.startswith("ngram:")}

    assert {len(value) for value in fallback} == {2, 3, 4}
    assert any("祐巳" in value for value in values)
