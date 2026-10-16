"""Collision-free reversible identities for bounded learning features.

A feature is encoded as a framed UTF-8 value and then interpreted as a positive
integer because the public Site-AI SDK already transports sparse integer keys.
Unlike feature hashing this mapping is injective: the exact family, channel and
text can be recovered from every generated key.
"""

from __future__ import annotations

from dataclasses import dataclass


FEATURE_KEY_MAGIC = b"AFK"
FEATURE_KEY_FORMAT_VERSION = 1
FEATURE_KEY_MAX_VALUE_BYTES = 112
FEATURE_KEY_MAX_BYTES = len(FEATURE_KEY_MAGIC) + 5 + FEATURE_KEY_MAX_VALUE_BYTES
FEATURE_INDEX_LIMIT = 1 << (FEATURE_KEY_MAX_BYTES * 8)

PAGE_FEATURE_FAMILY = 1
HTML_LINK_FEATURE_FAMILY = 2


@dataclass(frozen=True, slots=True)
class DecodedFeatureKey:
    family: int
    channel: int
    value: str


def bounded_feature_value(value: str) -> str:
    """Validate one exact non-empty feature value without lossy truncation."""

    if not isinstance(value, str) or not value:
        raise ValueError("feature value must be non-empty text")
    raw = value.encode("utf-8", errors="strict")
    if len(raw) > FEATURE_KEY_MAX_VALUE_BYTES:
        raise ValueError("feature value exceeds its UTF-8 bound")
    return value


def encode_feature_key(*, family: int, channel: int, value: str) -> int:
    """Encode one exact bounded feature as a reversible positive integer."""

    family_code = _byte(family, label="feature family")
    channel_code = _byte(channel, label="feature channel")
    normalized = bounded_feature_value(value)
    payload = normalized.encode("utf-8")
    frame = b"".join(
        (
            FEATURE_KEY_MAGIC,
            bytes((FEATURE_KEY_FORMAT_VERSION, family_code, channel_code)),
            len(payload).to_bytes(2, "big"),
            payload,
        )
    )
    return int.from_bytes(frame, "big")


def decode_feature_key(index: int) -> DecodedFeatureKey | None:
    """Decode a canonical feature key; return ``None`` for an invalid frame."""

    if isinstance(index, bool) or not isinstance(index, int) or index < 0:
        raise TypeError("feature index must be a non-negative integer")
    if index == 0:
        return None
    raw = index.to_bytes((index.bit_length() + 7) // 8, "big")
    if len(raw) < len(FEATURE_KEY_MAGIC) + 5 or not raw.startswith(FEATURE_KEY_MAGIC):
        return None
    version = raw[3]
    if version != FEATURE_KEY_FORMAT_VERSION:
        return None
    family = raw[4]
    channel = raw[5]
    size = int.from_bytes(raw[6:8], "big")
    payload = raw[8:]
    if size != len(payload) or size > FEATURE_KEY_MAX_VALUE_BYTES:
        return None
    try:
        value = payload.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if not value or bounded_feature_value(value) != value:
        return None
    return DecodedFeatureKey(family=family, channel=channel, value=value)


def feature_index_size(index: int) -> int:
    if isinstance(index, bool) or not isinstance(index, int) or index < 0:
        raise TypeError("feature index must be a non-negative integer")
    return max(1, (index.bit_length() + 7) // 8)


def _byte(value: object, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{label} must be an integer")
    if not 0 <= value <= 255:
        raise ValueError(f"{label} must fit one byte")
    return value


__all__ = [
    "DecodedFeatureKey",
    "FEATURE_INDEX_LIMIT",
    "FEATURE_KEY_FORMAT_VERSION",
    "FEATURE_KEY_MAX_BYTES",
    "FEATURE_KEY_MAX_VALUE_BYTES",
    "HTML_LINK_FEATURE_FAMILY",
    "PAGE_FEATURE_FAMILY",
    "bounded_feature_value",
    "decode_feature_key",
    "encode_feature_key",
    "feature_index_size",
]
