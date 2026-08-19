"""Packed, immutable locations for Artifact rows.

An Artifact primary key is its permanent packfile location::

    [0 sign bit][23-bit artifact file id][40-bit byte offset]

The all-zero value is the canonical empty Artifact created during project
initialization.  Ordinary rows use the same layout without a sequence or a
second copy of either location component.
"""

from __future__ import annotations


ARTIFACT_FILE_ID_BITS = 23
ARTIFACT_OFFSET_BITS = 40
ARTIFACT_FILE_ID_LIMIT = 1 << ARTIFACT_FILE_ID_BITS
ARTIFACT_OFFSET_LIMIT = 1 << ARTIFACT_OFFSET_BITS
MAX_ARTIFACT_FILE_ID = ARTIFACT_FILE_ID_LIMIT - 1
MAX_ARTIFACT_OFFSET = ARTIFACT_OFFSET_LIMIT - 1
MAX_ARTIFACT_ID = (1 << 63) - 1
EMPTY_ARTIFACT_FILE_ID = 0
EMPTY_ARTIFACT_ID = 0

_ARTIFACT_OFFSET_MASK = MAX_ARTIFACT_OFFSET


def pack_artifact_id(file_id: int, offset: int) -> int:
    """Pack one exact file/offset pair into a signed PostgreSQL ``BIGINT``.

    The file-count limit is deliberately not checked at runtime: a direct
    shift never wraps, and PostgreSQL rejects a value beyond signed ``BIGINT``.
    The offset is an encoded 40-bit field, so the codec rejects an offset that
    could overlap the file component.
    """

    file_value = _non_negative_int(file_id, name="artifact file id")
    offset_value = _unsigned_layout_field(
        offset,
        limit=ARTIFACT_OFFSET_LIMIT,
        name="artifact offset",
    )
    return (file_value << ARTIFACT_OFFSET_BITS) | offset_value


def unpack_artifact_id(artifact_id: int) -> tuple[int, int]:
    """Return ``(file_id, offset)`` for one canonical packed Artifact id."""

    value = _artifact_id(artifact_id)
    return value >> ARTIFACT_OFFSET_BITS, value & _ARTIFACT_OFFSET_MASK


def artifact_file_id(artifact_id: int) -> int:
    """Decode the 23-bit artifact-file component."""

    return unpack_artifact_id(artifact_id)[0]


def artifact_offset(artifact_id: int) -> int:
    """Decode the 40-bit byte-offset component."""

    return unpack_artifact_id(artifact_id)[1]


def artifact_id_wire(artifact_id: int) -> str:
    """Return the lossless canonical JSON representation of an Artifact id."""

    return str(_artifact_id(artifact_id))


def parse_artifact_id_wire(value: object) -> int:
    """Parse a canonical unsigned decimal Artifact id, including ``"0"``."""

    if (
        not isinstance(value, str)
        or not value
        or not value.isascii()
        or not value.isdecimal()
        or (len(value) > 1 and value.startswith("0"))
    ):
        raise ValueError(
            "artifact id must be a canonical non-negative decimal string"
        )
    artifact_id = int(value)
    _artifact_id(artifact_id)
    return artifact_id


def _artifact_id(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("artifact id must be an integer")
    if not 0 <= value <= MAX_ARTIFACT_ID:
        raise ValueError(f"artifact id must be in 0..{MAX_ARTIFACT_ID}")
    return value


def _unsigned_layout_field(value: object, *, limit: int, name: str) -> int:
    integer = _non_negative_int(value, name=name)
    if integer >= limit:
        raise ValueError(f"{name} must be in 0..{limit - 1}")
    return integer


def _non_negative_int(value: object, *, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer")
    if value < 0:
        raise ValueError(f"{name} must be non-negative")
    return value


__all__ = [
    "ARTIFACT_FILE_ID_BITS",
    "ARTIFACT_FILE_ID_LIMIT",
    "ARTIFACT_OFFSET_BITS",
    "ARTIFACT_OFFSET_LIMIT",
    "EMPTY_ARTIFACT_FILE_ID",
    "EMPTY_ARTIFACT_ID",
    "MAX_ARTIFACT_FILE_ID",
    "MAX_ARTIFACT_ID",
    "MAX_ARTIFACT_OFFSET",
    "artifact_file_id",
    "artifact_id_wire",
    "artifact_offset",
    "pack_artifact_id",
    "parse_artifact_id_wire",
    "unpack_artifact_id",
]
