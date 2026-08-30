from __future__ import annotations

from uuid import UUID

import xxhash


ARTIFACT_CONTENT_KEY_BYTES = 16
ARTIFACT_SIZE_PREFIX_BYTES = 5
ARTIFACT_HASH_BYTES = ARTIFACT_CONTENT_KEY_BYTES - ARTIFACT_SIZE_PREFIX_BYTES
ARTIFACT_HASH_SUFFIX_BYTES = ARTIFACT_HASH_BYTES
ARTIFACT_SIZE_LIMIT = 1 << (ARTIFACT_SIZE_PREFIX_BYTES * 8)
MAX_ARTIFACT_SIZE_BYTES = ARTIFACT_SIZE_LIMIT - 1
XXH3_128_DIGEST_BYTES = 16
_ARTIFACT_HASH_MASK = (1 << (ARTIFACT_HASH_BYTES * 8)) - 1


def artifact_content_key(data: bytes) -> UUID:
    """Return the packed content identity for one exact payload.

    The UUID bytes are ``[5-byte unsigned big-endian size][11-byte prefix of
    the XXH3-128 digest]``.  UUID is used solely as PostgreSQL's native,
    fixed-width 16-byte container; UUID version and variant bits are not
    rewritten.
    """

    if not isinstance(data, bytes):
        raise TypeError("artifact data must be bytes")
    return pack_artifact_content_key(
        size_bytes=len(data),
        content_hash=xxhash.xxh3_128_digest(data),
    )


def pack_artifact_content_key(*, size_bytes: int, content_hash: bytes) -> UUID:
    """Pack an exact size and XXH3 digest into the persisted UUID identity.

    ``content_hash`` may be the complete 16-byte XXH3-128 result or the
    already-persisted 11-byte prefix returned by :func:`artifact_content_hash`.
    """

    if isinstance(size_bytes, bool) or not isinstance(size_bytes, int):
        raise TypeError("artifact size_bytes must be an integer")
    if not 0 <= size_bytes < ARTIFACT_SIZE_LIMIT:
        raise ValueError(
            f"artifact size_bytes must be between 0 and {MAX_ARTIFACT_SIZE_BYTES}"
        )
    if not isinstance(content_hash, bytes):
        raise TypeError("artifact content_hash must be bytes")
    if len(content_hash) == XXH3_128_DIGEST_BYTES:
        hash_suffix = content_hash[:ARTIFACT_HASH_SUFFIX_BYTES]
    elif len(content_hash) == ARTIFACT_HASH_SUFFIX_BYTES:
        hash_suffix = content_hash
    else:
        raise ValueError(
            "artifact content_hash must be a 16-byte XXH3-128 digest or its "
            "11-byte persisted prefix"
        )
    return UUID(
        bytes=size_bytes.to_bytes(ARTIFACT_SIZE_PREFIX_BYTES, "big") + hash_suffix
    )


def artifact_size_bytes(content_key: UUID) -> int:
    """Decode the unsigned 40-bit payload size from a packed content key."""

    return _content_key_int(content_key) >> (ARTIFACT_HASH_BYTES * 8)


def artifact_content_hash(content_key: UUID) -> bytes:
    """Decode the persisted 88-bit XXH3-128 digest prefix."""

    return (_content_key_int(content_key) & _ARTIFACT_HASH_MASK).to_bytes(
        ARTIFACT_HASH_BYTES,
        "big",
    )


def artifact_content_hash_hex(value: object) -> str:
    """Return one validated persisted artifact hash as lowercase hex."""

    if (
        isinstance(value, (bytes, bytearray, memoryview))
        and len(value) == ARTIFACT_HASH_BYTES
    ):
        return bytes(value).hex()
    raise TypeError(
        f"Artifact content_hash must be {ARTIFACT_HASH_BYTES}-byte binary data"
    )


def artifact_advisory_lock_key(content_key: UUID) -> int:
    """Derive PostgreSQL's signed int64 lock key from the hash suffix.

    Size is intentionally excluded so equal-size artifacts do not serialize on
    the same advisory lock.
    """

    unsigned = (_content_key_int(content_key) >> 24) & ((1 << 64) - 1)
    return unsigned if unsigned < (1 << 63) else unsigned - (1 << 64)


def _content_key_int(content_key: UUID) -> int:
    if not isinstance(content_key, UUID):
        raise TypeError("artifact content_key must be uuid.UUID")
    return content_key.int
