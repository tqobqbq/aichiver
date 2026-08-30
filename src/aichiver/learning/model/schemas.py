"""Extractor-bound feature schemas consumed by learning model families."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
import json
import re

from aichiver.learning.discovery.features import (
    FEATURE_NAMESPACE_SHIFT,
    HASH_DIM,
    FeatureNamespace,
)
from aichiver.learning.discovery.link_features import (
    HTML_LINK_FEATURE_SCHEMA,
    HTML_LINK_FEATURE_SCHEMA_VERSION,
)
from aichiver.learning.topic.features import (
    PAGE_FEATURE_CHANNEL_SHIFT,
    PAGE_FEATURE_HASH_DIM,
    PAGE_FEATURE_SCHEMA,
    PAGE_FEATURE_SCHEMA_VERSION,
    PageFeatureChannel,
)


_CONTRACT_RE = re.compile(r"[a-z][a-z0-9._-]{0,63}")


def _mapping_digest(value: Mapping[str, object]) -> str:
    return _canonical_digest(dict(value))


def _canonical_digest(value: object) -> str:
    blob = json.dumps(
        value,
        ensure_ascii=True,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")
    return hashlib.sha256(b"aichiver-feature-schema-v1\0" + blob).hexdigest()


def _sha256_digest(value: object, *, label: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError(f"{label} must be a lowercase SHA-256 digest")
    return value


@dataclass(frozen=True, slots=True)
class FeatureSupportChannel:
    code: int
    name: str

    def __post_init__(self) -> None:
        if isinstance(self.code, bool) or not isinstance(self.code, int):
            raise TypeError("feature support channel code must be an integer")
        if self.code < 0:
            raise ValueError("feature support channel code must be non-negative")
        if not isinstance(self.name, str) or _CONTRACT_RE.fullmatch(self.name) is None:
            raise ValueError("feature support channel name must be a bounded code")


@dataclass(frozen=True, slots=True)
class ExtractorFeatureSchema:
    """Exact extractor and support-decoder contract for one model input."""

    contract: str
    version: int
    storage_code: int
    hash_dim: int
    channel_shift: int
    support_channels: tuple[FeatureSupportChannel, ...]
    extractor_digest: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.contract, str)
            or _CONTRACT_RE.fullmatch(self.contract) is None
        ):
            raise ValueError("feature schema contract must be a bounded code")
        for name, value in (
            ("version", self.version),
            ("storage_code", self.storage_code),
            ("hash_dim", self.hash_dim),
            ("channel_shift", self.channel_shift),
        ):
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"feature schema {name} must be an integer")
        if not 0 < self.version < 2**16:
            raise ValueError("feature schema version must fit unsigned 16-bit")
        if not 0 < self.storage_code < 2**16:
            raise ValueError("feature schema storage_code must fit unsigned 16-bit")
        if (
            self.hash_dim <= 0
            or self.hash_dim >= 2**32
            or self.hash_dim & (self.hash_dim - 1)
        ):
            raise ValueError(
                "feature schema hash_dim must be a power of two fitting unsigned 32-bit"
            )
        if not 0 <= self.channel_shift < self.hash_dim.bit_length() - 1:
            raise ValueError("feature schema channel_shift is outside hash space")
        channels = self.support_channels
        if type(channels) is not tuple or not channels:
            raise TypeError("feature schema support_channels must be a non-empty tuple")
        if any(type(channel) is not FeatureSupportChannel for channel in channels):
            raise TypeError("feature schema support_channels contain an invalid value")
        codes = tuple(channel.code for channel in channels)
        names = tuple(channel.name for channel in channels)
        channel_count = self.hash_dim >> self.channel_shift
        if (
            tuple(sorted(codes)) != codes
            or len(set(codes)) != len(codes)
            or any(code >= channel_count for code in codes)
        ):
            raise ValueError("feature support channel codes must be unique and ordered")
        if len(set(names)) != len(names):
            raise ValueError("feature support channel names must be unique")
        _sha256_digest(self.extractor_digest, label="extractor_digest")

    @property
    def digest(self) -> str:
        return _canonical_digest(self.payload())

    def payload(self) -> dict[str, object]:
        return {
            "contract": self.contract,
            "version": self.version,
            "storage_code": self.storage_code,
            "hash_dim": self.hash_dim,
            "channel_shift": self.channel_shift,
            "support_channels": [
                {"code": channel.code, "name": channel.name}
                for channel in self.support_channels
            ],
            "extractor_digest": self.extractor_digest,
        }

    def support_channel_name(self, index: int) -> str | None:
        if isinstance(index, bool) or not isinstance(index, int):
            raise TypeError("feature index must be an integer")
        if not 0 <= index < self.hash_dim:
            raise ValueError(f"feature index must be in [0, {self.hash_dim})")
        code = index >> self.channel_shift
        for channel in self.support_channels:
            if channel.code == code:
                return channel.name
        return None


PAGE_EXTRACTOR_SCHEMA = ExtractorFeatureSchema(
    contract="page-features",
    version=PAGE_FEATURE_SCHEMA_VERSION,
    storage_code=1,
    hash_dim=PAGE_FEATURE_HASH_DIM,
    channel_shift=PAGE_FEATURE_CHANNEL_SHIFT,
    support_channels=tuple(
        FeatureSupportChannel(int(channel), channel.name.lower())
        for channel in PageFeatureChannel
    ),
    extractor_digest=_mapping_digest(PAGE_FEATURE_SCHEMA),
)

HTML_LINK_EXTRACTOR_SCHEMA = ExtractorFeatureSchema(
    contract="html-link-features",
    version=HTML_LINK_FEATURE_SCHEMA_VERSION,
    storage_code=2,
    hash_dim=HASH_DIM,
    channel_shift=FEATURE_NAMESPACE_SHIFT,
    support_channels=tuple(
        FeatureSupportChannel(int(namespace), namespace.name.lower())
        for namespace in (
            FeatureNamespace.STRUCTURE,
            FeatureNamespace.ANCHOR,
            FeatureNamespace.CONTEXT_LEFT,
            FeatureNamespace.CONTEXT_RIGHT,
            FeatureNamespace.CONTEXT,
        )
    ),
    extractor_digest=_mapping_digest(HTML_LINK_FEATURE_SCHEMA),
)


__all__ = [
    "HTML_LINK_EXTRACTOR_SCHEMA",
    "PAGE_EXTRACTOR_SCHEMA",
    "ExtractorFeatureSchema",
    "FeatureSupportChannel",
]
