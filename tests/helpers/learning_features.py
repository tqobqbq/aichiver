"""Explicit page/link feature identities for small learning fixtures."""

from aichiver.learning.feature_keys import (
    HTML_LINK_FEATURE_FAMILY,
    PAGE_FEATURE_FAMILY,
    encode_feature_key,
)


def page_features(*values: object) -> tuple[int, ...]:
    return _features(PAGE_FEATURE_FAMILY, values)


def link_features(*values: object) -> tuple[int, ...]:
    return _features(HTML_LINK_FEATURE_FAMILY, values)


def _features(family: int, values: tuple[object, ...]) -> tuple[int, ...]:
    return tuple(sorted(
        encode_feature_key(family=family, channel=0, value=str(value))
        for value in values
    ))
