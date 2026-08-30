from __future__ import annotations

from uuid import UUID

import pytest
import xxhash

from aichiver.artifact_identity import (
    ARTIFACT_HASH_BYTES,
    ARTIFACT_SIZE_LIMIT,
    MAX_ARTIFACT_SIZE_BYTES,
    artifact_advisory_lock_key,
    artifact_content_hash,
    artifact_content_hash_hex,
    artifact_content_key,
    artifact_size_bytes,
    pack_artifact_content_key,
)
from aichiver.artifact_locator import (
    ARTIFACT_FILE_ID_LIMIT,
    ARTIFACT_OFFSET_BITS,
    ARTIFACT_OFFSET_LIMIT,
    MAX_ARTIFACT_ID,
    artifact_file_id,
    artifact_id_wire,
    artifact_offset,
    pack_artifact_id,
    parse_artifact_id_wire,
    unpack_artifact_id,
)


def test_artifact_content_key_has_exact_big_endian_layout() -> None:
    digest = bytes(range(16))
    content_key = pack_artifact_content_key(
        size_bytes=0x0102030405,
        content_hash=digest,
    )

    assert isinstance(content_key, UUID)
    assert content_key.bytes == bytes.fromhex("0102030405") + digest[:11]
    assert artifact_size_bytes(content_key) == 0x0102030405
    assert artifact_content_hash(content_key) == digest[:11]
    assert len(artifact_content_hash(content_key)) == ARTIFACT_HASH_BYTES


def test_artifact_content_key_hashes_exact_payload_bytes() -> None:
    payload = b"exact artifact bytes\x00\xff"

    content_key = artifact_content_key(payload)

    assert content_key == pack_artifact_content_key(
        size_bytes=len(payload),
        content_hash=xxhash.xxh3_128_digest(payload),
    )


def test_packing_persisted_hash_prefix_is_idempotent() -> None:
    full_digest = bytes.fromhex("00112233445566778899aabbccddeeff")
    packed = pack_artifact_content_key(
        size_bytes=7,
        content_hash=full_digest,
    )

    assert pack_artifact_content_key(
        size_bytes=artifact_size_bytes(packed),
        content_hash=artifact_content_hash(packed),
    ) == packed


@pytest.mark.parametrize("value_type", [bytes, bytearray, memoryview])
def test_artifact_content_hash_hex_accepts_binary_buffers(value_type) -> None:
    content_hash = bytes(range(ARTIFACT_HASH_BYTES))

    assert artifact_content_hash_hex(value_type(content_hash)) == content_hash.hex()


@pytest.mark.parametrize("value", [None, "00", b"", b"\x00" * 10, b"\x00" * 12])
def test_artifact_content_hash_hex_rejects_invalid_values(value: object) -> None:
    with pytest.raises(TypeError, match="content_hash"):
        artifact_content_hash_hex(value)


def test_content_key_uuid_order_is_size_then_hash() -> None:
    low_hash = pack_artifact_content_key(
        size_bytes=10,
        content_hash=b"\x00" * ARTIFACT_HASH_BYTES,
    )
    high_hash = pack_artifact_content_key(
        size_bytes=10,
        content_hash=b"\xff" * ARTIFACT_HASH_BYTES,
    )
    next_size = pack_artifact_content_key(
        size_bytes=11,
        content_hash=b"\x00" * ARTIFACT_HASH_BYTES,
    )

    assert low_hash < high_hash < next_size


@pytest.mark.parametrize("size_bytes", [-1, ARTIFACT_SIZE_LIMIT])
def test_artifact_content_key_rejects_size_outside_unsigned_40_bits(
    size_bytes: int,
) -> None:
    with pytest.raises(ValueError, match="size_bytes"):
        pack_artifact_content_key(
            size_bytes=size_bytes,
            content_hash=b"\x00" * ARTIFACT_HASH_BYTES,
        )


def test_artifact_content_key_accepts_maximum_unsigned_40_bit_size() -> None:
    content_key = pack_artifact_content_key(
        size_bytes=MAX_ARTIFACT_SIZE_BYTES,
        content_hash=b"\xff" * ARTIFACT_HASH_BYTES,
    )

    assert artifact_size_bytes(content_key) == MAX_ARTIFACT_SIZE_BYTES


@pytest.mark.parametrize("size_bytes", [True, 1.0, "1"])
def test_artifact_content_key_rejects_non_integer_size(size_bytes: object) -> None:
    with pytest.raises(TypeError, match="size_bytes"):
        pack_artifact_content_key(
            size_bytes=size_bytes,  # type: ignore[arg-type]
            content_hash=b"\x00" * ARTIFACT_HASH_BYTES,
        )


@pytest.mark.parametrize("length", [0, 10, 12, 15, 17])
def test_artifact_content_key_rejects_wrong_digest_width(length: int) -> None:
    with pytest.raises(ValueError, match="content_hash"):
        pack_artifact_content_key(
            size_bytes=0,
            content_hash=b"\x00" * length,
        )


def test_advisory_lock_uses_first_eight_hash_bytes_not_size_prefix() -> None:
    negative = pack_artifact_content_key(
        size_bytes=0,
        content_hash=bytes.fromhex("ffffffffffffffff0000000000000000"),
    )
    same_hash_other_size = pack_artifact_content_key(
        size_bytes=MAX_ARTIFACT_SIZE_BYTES,
        content_hash=bytes.fromhex("ffffffffffffffff0000000000000000"),
    )
    positive = pack_artifact_content_key(
        size_bytes=0,
        content_hash=bytes.fromhex("7fffffffffffffff0000000000000000"),
    )

    assert artifact_advisory_lock_key(negative) == -1
    assert artifact_advisory_lock_key(same_hash_other_size) == -1
    assert artifact_advisory_lock_key(positive) == (1 << 63) - 1


@pytest.mark.parametrize(
    "extractor",
    [artifact_size_bytes, artifact_content_hash, artifact_advisory_lock_key],
)
def test_artifact_identity_extractors_require_uuid(extractor) -> None:
    with pytest.raises(TypeError, match="content_key"):
        extractor(b"\x00" * 16)


def test_artifact_id_has_exact_23_40_bit_layout() -> None:
    file_id = 0x654321
    offset = 0xFEDCBA9876

    artifact_id = pack_artifact_id(file_id, offset)

    assert artifact_id == (file_id << ARTIFACT_OFFSET_BITS) | offset
    assert unpack_artifact_id(artifact_id) == (file_id, offset)
    assert artifact_file_id(artifact_id) == file_id
    assert artifact_offset(artifact_id) == offset


def test_all_zero_artifact_locator_is_valid() -> None:
    assert pack_artifact_id(0, 0) == 0
    assert unpack_artifact_id(0) == (0, 0)
    assert artifact_id_wire(0) == "0"
    assert parse_artifact_id_wire("0") == 0


def test_maximum_artifact_locator_fills_signed_bigint() -> None:
    artifact_id = pack_artifact_id(
        ARTIFACT_FILE_ID_LIMIT - 1,
        ARTIFACT_OFFSET_LIMIT - 1,
    )

    assert artifact_id == MAX_ARTIFACT_ID
    assert unpack_artifact_id(artifact_id) == (
        ARTIFACT_FILE_ID_LIMIT - 1,
        ARTIFACT_OFFSET_LIMIT - 1,
    )


@pytest.mark.parametrize(
    ("file_id", "offset", "error"),
    (
        (-1, 0, ValueError),
        (0, -1, ValueError),
        (0, ARTIFACT_OFFSET_LIMIT, ValueError),
        (True, 0, TypeError),
        (0, 1.0, TypeError),
    ),
)
def test_artifact_locator_rejects_unrepresentable_fields(
    file_id: object,
    offset: object,
    error: type[Exception],
) -> None:
    with pytest.raises(error):
        pack_artifact_id(file_id, offset)  # type: ignore[arg-type]


def test_artifact_locator_does_not_duplicate_the_documented_file_count_limit() -> None:
    assert pack_artifact_id(ARTIFACT_FILE_ID_LIMIT, 0) == MAX_ARTIFACT_ID + 1


@pytest.mark.parametrize("artifact_id", [-1, MAX_ARTIFACT_ID + 1])
def test_artifact_locator_rejects_foreign_bigint_layouts(artifact_id: int) -> None:
    with pytest.raises(ValueError, match="artifact id"):
        unpack_artifact_id(artifact_id)


@pytest.mark.parametrize(
    "value",
    ["", "00", "01", "+1", "-1", " 1", "1 ", "1.0", 1, True],
)
def test_artifact_wire_rejects_noncanonical_decimal(value: object) -> None:
    with pytest.raises((TypeError, ValueError), match="artifact id"):
        parse_artifact_id_wire(value)


def test_artifact_wire_round_trips_maximum_id() -> None:
    assert artifact_id_wire(MAX_ARTIFACT_ID) == str(MAX_ARTIFACT_ID)
    assert parse_artifact_id_wire(str(MAX_ARTIFACT_ID)) == MAX_ARTIFACT_ID
