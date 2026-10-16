"""Explicit feature channels for reversible HTML-link feature identities."""

from __future__ import annotations

from enum import IntEnum

from aichiver.learning.feature_keys import (
    FEATURE_INDEX_LIMIT,
    HTML_LINK_FEATURE_FAMILY,
    decode_feature_key,
)


class FeatureNamespace(IntEnum):
    """Stable channel codes encoded directly in every link feature key."""

    STRUCTURE = 0
    ANCHOR = 1
    CONTEXT_LEFT = 2
    CONTEXT_RIGHT = 3
    CONTEXT = 4
    LEXICON = 5
    INTERACTION = 6
    RESERVED_7 = 7


def feature_namespace(index: int) -> FeatureNamespace:
    """Recover the exact channel from a generated reversible feature key."""

    decoded = decode_feature_key(index)
    if decoded is None or decoded.family != HTML_LINK_FEATURE_FAMILY:
        raise ValueError("feature index is not an HTML-link feature key")
    try:
        return FeatureNamespace(decoded.channel)
    except ValueError as exc:
        raise ValueError("HTML-link feature key carries an unknown channel") from exc


__all__ = [
    "FEATURE_INDEX_LIMIT",
    "FeatureNamespace",
    "feature_namespace",
]
