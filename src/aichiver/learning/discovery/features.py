"""Persisted feature-index schema shared by learning models."""

from __future__ import annotations

from enum import IntEnum


HASH_DIM = 2**22
FEATURE_NAMESPACE_BITS = 3
FEATURE_NAMESPACE_SHIFT = 22 - FEATURE_NAMESPACE_BITS
FEATURE_NAMESPACE_SIZE = 1 << FEATURE_NAMESPACE_SHIFT


class FeatureNamespace(IntEnum):
    """Feature channel encoded in the high bits of persisted model indices."""

    STRUCTURE = 0
    ANCHOR = 1
    CONTEXT_LEFT = 2
    CONTEXT_RIGHT = 3
    CONTEXT = 4
    LEXICON = 5
    INTERACTION = 6
    RESERVED_7 = 7


def feature_namespace(index: int) -> FeatureNamespace:
    """Recover the persisted feature channel for an existing model index."""

    if not isinstance(index, int) or isinstance(index, bool):
        raise TypeError("feature index must be an integer")
    if index < 0 or index >= HASH_DIM:
        raise ValueError(f"feature index must be in [0, {HASH_DIM})")
    return FeatureNamespace(index >> FEATURE_NAMESPACE_SHIFT)


__all__ = [
    "FEATURE_NAMESPACE_BITS",
    "FEATURE_NAMESPACE_SHIFT",
    "FEATURE_NAMESPACE_SIZE",
    "HASH_DIM",
    "FeatureNamespace",
    "feature_namespace",
]
