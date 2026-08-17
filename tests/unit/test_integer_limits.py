from __future__ import annotations

import pytest

from webarchiver.integer_limits import (
    SIGNED_INT32_MAX,
    SIGNED_INT32_MIN,
    validate_nonzero_signed_int32,
    validate_signed_int32,
)


def test_signed_int32_validator_accepts_the_complete_postgresql_range() -> None:
    for value in (SIGNED_INT32_MIN, -1, 0, 1, SIGNED_INT32_MAX):
        assert validate_signed_int32(value, label="identity") == value


def test_signed_int32_validator_rejects_non_database_values() -> None:
    for value in (
        True,
        1.0,
        "1",
        SIGNED_INT32_MIN - 1,
        SIGNED_INT32_MAX + 1,
    ):
        with pytest.raises(ValueError, match="identity"):
            validate_signed_int32(value, label="identity")


@pytest.mark.parametrize(
    "value",
    (SIGNED_INT32_MIN, -1, 1, SIGNED_INT32_MAX),
)
def test_nonzero_signed_int32_accepts_every_nondefault_boundary(value: int) -> None:
    assert validate_nonzero_signed_int32(value, label="package id") == value


@pytest.mark.parametrize(
    "value",
    (True, 0, 1.0, "1", SIGNED_INT32_MIN - 1, SIGNED_INT32_MAX + 1),
)
def test_nonzero_signed_int32_rejects_default_or_non_database_values(
    value: object,
) -> None:
    with pytest.raises(ValueError, match="package id"):
        validate_nonzero_signed_int32(value, label="package id")
