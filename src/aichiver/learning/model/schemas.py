"""Extractor-bound feature contracts consumed by learning model families."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping

from aichiver.learning.discovery.features import (
    FEATURE_INDEX_LIMIT,
    FeatureNamespace,
)
from aichiver.learning.discovery.link_features import (
    HTML_LINK_FEATURE_SCHEMA,
    HTML_LINK_FEATURE_SCHEMA_VERSION,
)
from aichiver.learning.feature_keys import decode_feature_key
from aichiver.learning.topic.features import (
    PAGE_FEATURE_INDEX_LIMIT,
    PAGE_FEATURE_SCHEMA,
    PAGE_FEATURE_SCHEMA_VERSION,
    PageFeatureChannel,
)


def _json_value(value: object) -> object:
    """Copy the static extractor contract into JSON containers."""
    if isinstance(value, Mapping):
        return {key: _json_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_value(item) for item in value]
    return value


@dataclass(frozen=True, slots=True)
class ExtractorFeatureSchema:
    """Exact extractor contract, retained as structured values rather than a digest."""

    contract: str
    version: int
    storage_code: int
    feature_index_limit: int
    support_channels: tuple[tuple[str, int], ...]
    extractor_payload: Mapping[str, object]

    def payload(self) -> dict[str, object]:
        """Return a detached JSON projection for checkpoint comparison."""
        return {
            "contract": self.contract,
            "version": self.version,
            "storage_code": self.storage_code,
            "feature_index_limit": self.feature_index_limit,
            "support_channels": [
                {"name": name, "code": code} for name, code in self.support_channels
            ],
            "extractor": _json_value(self.extractor_payload),
        }

    def support_channel_name(self, index: int) -> str | None:
        if isinstance(index, bool) or not isinstance(index, int):
            raise TypeError("feature index must be an integer")
        if not 0 <= index < self.feature_index_limit:
            raise ValueError("feature index is outside the schema")
        decoded = decode_feature_key(index)
        if decoded is None:
            return None
        if decoded.family != self.storage_code:
            return None
        for name, configured_code in self.support_channels:
            if configured_code == decoded.channel:
                return name
        return None

    def group_indices(self, values: Iterable[int]) -> tuple[tuple[int, ...], tuple[tuple[int, ...], ...]]:
        """Decode each distinct feature once and share channel groups across members."""
        indices = tuple(dict.fromkeys(values))
        groups: dict[int, list[int]] = {code: [] for _name, code in self.support_channels}
        for index in indices:
            decoded = decode_feature_key(index)
            if decoded is None or decoded.family != self.storage_code:
                raise ValueError("feature index is invalid or belongs to another extractor schema")
            if decoded.channel in groups:
                groups[decoded.channel].append(index)
        return indices, tuple(tuple(group) for group in groups.values() if group)

    def accepts_index(self, index: int) -> bool:
        """Require a canonical encoded key from this extractor family."""

        if isinstance(index, bool) or not isinstance(index, int):
            raise TypeError("feature index must be an integer")
        if not 0 <= index < self.feature_index_limit:
            raise ValueError("feature index is outside the schema")
        decoded = decode_feature_key(index)
        return decoded is not None and decoded.family == self.storage_code


PAGE_EXTRACTOR_SCHEMA = ExtractorFeatureSchema(
    contract="page-features",
    version=PAGE_FEATURE_SCHEMA_VERSION,
    storage_code=1,
    feature_index_limit=PAGE_FEATURE_INDEX_LIMIT,
    support_channels=tuple(
        (channel.name.lower(), int(channel)) for channel in PageFeatureChannel
    ),
    extractor_payload=PAGE_FEATURE_SCHEMA,
)
HTML_LINK_EXTRACTOR_SCHEMA = ExtractorFeatureSchema(
    contract="html-link-features",
    version=HTML_LINK_FEATURE_SCHEMA_VERSION,
    storage_code=2,
    feature_index_limit=FEATURE_INDEX_LIMIT,
    support_channels=tuple(
        (namespace.name.lower(), int(namespace))
        for namespace in (
            FeatureNamespace.STRUCTURE,
            FeatureNamespace.ANCHOR,
            FeatureNamespace.CONTEXT_LEFT,
            FeatureNamespace.CONTEXT_RIGHT,
            FeatureNamespace.CONTEXT,
        )
    ),
    extractor_payload=HTML_LINK_FEATURE_SCHEMA,
)


__all__ = [
    "ExtractorFeatureSchema",
    "HTML_LINK_EXTRACTOR_SCHEMA",
    "PAGE_EXTRACTOR_SCHEMA",
]
