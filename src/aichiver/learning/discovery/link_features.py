"""Reversible bounded features for one local HTML-link observation."""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Protocol

from aichiver.extract.primitives.lexical import (
    grapheme_clusters,
    lexical_words,
    normalize_text,
    word_phrases,
)
from aichiver.learning.discovery.features import FEATURE_INDEX_LIMIT, FeatureNamespace
from aichiver.learning.feature_keys import (
    FEATURE_KEY_MAX_VALUE_BYTES,
    HTML_LINK_FEATURE_FAMILY,
    encode_feature_key,
)
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.parsing.primitives.link_context import LinkDomContext


HTML_LINK_FEATURE_SCHEMA_VERSION = 2
MAX_FEATURE_TEXT_CHARS = 512

_NAMESPACE_BUDGET = {
    FeatureNamespace.STRUCTURE: 24,
    FeatureNamespace.ANCHOR: 48,
    FeatureNamespace.CONTEXT_LEFT: 32,
    FeatureNamespace.CONTEXT_RIGHT: 32,
    FeatureNamespace.CONTEXT: 64,
    FeatureNamespace.LEXICON: 24,
    FeatureNamespace.INTERACTION: 12,
}
MAX_HTML_LINK_FEATURES = sum(_NAMESPACE_BUDGET.values())

HTML_LINK_FEATURE_SCHEMA = MappingProxyType(
    {
        "version": HTML_LINK_FEATURE_SCHEMA_VERSION,
        "normalization": "nfkc-casefold-lexical-v1",
        "identity": "reversible-utf8-frame-v1",
        "feature_index_limit": FEATURE_INDEX_LIMIT,
        "max_feature_value_bytes": FEATURE_KEY_MAX_VALUE_BYTES,
        "max_feature_text_chars": MAX_FEATURE_TEXT_CHARS,
        "max_features": MAX_HTML_LINK_FEATURES,
        "namespace_budgets": tuple(
            (namespace.name.lower(), _NAMESPACE_BUDGET[namespace])
            for namespace in FeatureNamespace
            if namespace in _NAMESPACE_BUDGET
        ),
    }
)


class HtmlLinkEvidence(Protocol):
    anchor_text: str | None
    surrounding_text: str | None
    left_context: str | None
    right_context: str | None
    container_text: str | None
    dom: LinkDomContext


@dataclass(frozen=True, slots=True)
class LinkFeatureVector:
    indices: tuple[int, ...]
    schema_version: int = HTML_LINK_FEATURE_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.schema_version != HTML_LINK_FEATURE_SCHEMA_VERSION:
            raise ValueError("unsupported HTML link feature schema")
        if tuple(sorted(set(self.indices))) != self.indices:
            raise ValueError("feature indices must be sorted and unique")
        if len(self.indices) > MAX_HTML_LINK_FEATURES:
            raise ValueError("HTML link feature vector exceeds its fixed budget")
        if any(
            isinstance(index, bool)
            or not isinstance(index, int)
            or not 0 <= index < FEATURE_INDEX_LIMIT
            for index in self.indices
        ):
            raise ValueError("feature indices are outside the fixed hash space")


def extract_html_link_features(
    evidence: HtmlLinkEvidence,
    *,
    source_direct_score: int | None = None,
    matcher: KeywordMatcherSnapshot | None = None,
) -> LinkFeatureVector:
    """Return bounded binary features without URL or unbounded DOM evidence."""

    dom = evidence.dom
    if type(dom) is not LinkDomContext:
        raise TypeError("HTML link evidence must contain LinkDomContext")
    if matcher is not None and type(matcher) is not KeywordMatcherSnapshot:
        raise TypeError("matcher must be KeywordMatcherSnapshot or None")

    by_namespace: dict[FeatureNamespace, list[str]] = {
        namespace: [] for namespace in _NAMESPACE_BUDGET
    }
    structure = by_namespace[FeatureNamespace.STRUCTURE]
    structure.extend(
        (
            "bias",
            f"region:{dom.region}",
            f"container:{dom.container_tag}",
            f"position:{dom.link_position}",
            f"count:{dom.link_count_bucket}",
            f"container-length:{dom.container_text_length_bucket}",
            f"source-d:{_source_direct_bucket(source_direct_score)}",
        )
    )
    structure.extend(
        f"path:{depth}:{tag}" for depth, tag in enumerate(dom.tag_path)
    )

    anchor_tokens = _text_features(evidence.anchor_text)
    by_namespace[FeatureNamespace.ANCHOR].extend(anchor_tokens)
    by_namespace[FeatureNamespace.CONTEXT_LEFT].extend(
        _text_features(getattr(evidence, "left_context", None))
    )
    by_namespace[FeatureNamespace.CONTEXT_RIGHT].extend(
        _text_features(getattr(evidence, "right_context", None))
    )
    context = by_namespace[FeatureNamespace.CONTEXT]
    context.extend(
        f"surrounding:{feature}"
        for feature in _text_features(evidence.surrounding_text)
    )
    context.extend(
        f"container:{feature}"
        for feature in _text_features(getattr(evidence, "container_text", None))
    )

    interactions = by_namespace[FeatureNamespace.INTERACTION]
    interactions.extend(
        f"region:{dom.region}|{feature}" for feature in anchor_tokens[:8]
    )
    interactions.append(f"region:{dom.region}|position:{dom.link_position}")

    if matcher is not None:
        _append_keyword_features(
            by_namespace[FeatureNamespace.LEXICON],
            matcher,
            "anchor",
            evidence.anchor_text,
        )
        _append_keyword_features(
            by_namespace[FeatureNamespace.LEXICON],
            matcher,
            "context",
            " ".join(
                part
                for part in (
                    evidence.surrounding_text,
                    getattr(evidence, "container_text", None),
                )
                if part
            ),
        )

    indices: set[int] = set()
    for namespace, values in by_namespace.items():
        for value in _unique(values)[: _NAMESPACE_BUDGET[namespace]]:
            try:
                indices.add(link_feature_index(namespace, value))
            except ValueError:
                continue
    return LinkFeatureVector(tuple(sorted(indices)))


def link_feature_index(namespace: FeatureNamespace, value: str) -> int:
    """Map one exact namespaced feature to a reversible persisted index."""

    if type(namespace) is not FeatureNamespace:
        raise TypeError("namespace must be FeatureNamespace")
    if not isinstance(value, str) or not value:
        raise ValueError("feature value must be non-empty text")
    return encode_feature_key(
        family=HTML_LINK_FEATURE_FAMILY,
        channel=int(namespace),
        value=value,
    )


def _text_features(value: str | None) -> list[str]:
    normalized = normalize_text((value or "")[:MAX_FEATURE_TEXT_CHARS])
    if not normalized:
        return []
    features: list[str] = []
    words = lexical_words(normalized)
    features.extend(f"word:{word.value}" for word in words)
    features.extend(f"phrase:{phrase}" for phrase in word_phrases(normalized))
    for word in words:
        if not word.no_space:
            continue
        clusters = grapheme_clusters(word.value)
        for size in range(2, 5):
            if len(clusters) < size:
                break
            features.extend(
                "ngram:" + "".join(clusters[start : start + size])
                for start in range(len(clusters) - size + 1)
            )
    return _unique(features)


def _append_keyword_features(
    output: list[str],
    matcher: KeywordMatcherSnapshot,
    channel: str,
    text: str | None,
) -> None:
    matched = matcher.match(text)
    for kind, terms in (
        ("primary", matched.primary_hits),
        ("approved", matched.approved_hits),
        ("negative", matched.negative_hits),
    ):
        if terms:
            output.append(f"{channel}:{kind}:count:{min(len(terms), 3)}")
            output.extend(f"{channel}:{kind}:{term}" for term in terms)


def _source_direct_bucket(value: int | None) -> str:
    if value is None:
        return "unknown"
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("source_direct_score must be an integer or None")
    bounded = max(0, min(100, value))
    if bounded <= 20:
        return "0-20"
    if bounded <= 40:
        return "21-40"
    if bounded <= 60:
        return "41-60"
    if bounded <= 80:
        return "61-80"
    return "81-100"


def _unique(values: list[str]) -> list[str]:
    return list(dict.fromkeys(values))


__all__ = [
    "HTML_LINK_FEATURE_SCHEMA",
    "HTML_LINK_FEATURE_SCHEMA_VERSION",
    "HtmlLinkEvidence",
    "LinkFeatureVector",
    "MAX_FEATURE_TEXT_CHARS",
    "MAX_HTML_LINK_FEATURES",
    "extract_html_link_features",
    "link_feature_index",
]
