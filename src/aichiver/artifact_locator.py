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
ARTIFACT_OFFSET_LIMIT = 1 << ARTIFACT_OFFSET_BITS
EMPTY_ARTIFACT_FILE_ID = 0
EMPTY_ARTIFACT_ID = 0

_ARTIFACT_OFFSET_MASK = ARTIFACT_OFFSET_LIMIT - 1


def pack_artifact_id(file_id: int, offset: int) -> int:
    """Pack one exact file/offset pair into a signed PostgreSQL ``BIGINT``.

    Settings keeps packfile_max_bytes below ARTIFACT_OFFSET_LIMIT, and
    _writable_file rotates the file before its offset reaches that bound.
    A direct shift never wraps; PostgreSQL rejects file IDs beyond BIGINT.
    """
    return (file_id << ARTIFACT_OFFSET_BITS) | offset


def unpack_artifact_id(artifact_id: int) -> tuple[int, int]:
    """Return ``(file_id, offset)`` for one canonical packed Artifact id."""
    return artifact_id >> ARTIFACT_OFFSET_BITS, artifact_id & _ARTIFACT_OFFSET_MASK


def artifact_file_id(artifact_id: int) -> int:
    """Decode the 23-bit artifact-file component."""
    return unpack_artifact_id(artifact_id)[0]


def artifact_offset(artifact_id: int) -> int:
    """Decode the 40-bit byte-offset component."""
    return unpack_artifact_id(artifact_id)[1]


def artifact_id_wire(artifact_id: int) -> str:
    """Return the lossless canonical JSON representation of an Artifact id."""
    return str(artifact_id)


__all__ = [
    "ARTIFACT_FILE_ID_BITS",
    "ARTIFACT_OFFSET_BITS",
    "ARTIFACT_OFFSET_LIMIT",
    "EMPTY_ARTIFACT_FILE_ID",
    "EMPTY_ARTIFACT_ID",
    "artifact_file_id",
    "artifact_id_wire",
    "artifact_offset",
    "pack_artifact_id",
    "unpack_artifact_id",
]
