from __future__ import annotations

from datetime import timedelta

import pytest

from aichiver.capture_identity import (
    CAPTURE_DURATION_MAX,
    CaptureIdParts,
    capture_duration,
    capture_finished_at,
    capture_id_wire,
    capture_id_seed,
    capture_second_boundary,
    pack_capture_id,
    parse_capture_id_wire,
    unpack_capture_id,
)
from aichiver.integer_limits import SIGNED_INT64_MAX
from aichiver.time import (
    PROJECT_EPOCH_UTC,
    PROJECT_SECOND_HORIZON_UTC,
    PROJECT_SECOND_MAX,
)


@pytest.mark.parametrize(
    ("finished", "slot", "duration"),
    (
        (0, 0, 0),
        (1, 0, 0),
        (0, 1, 0),
        (0, 0, 1),
        (PROJECT_SECOND_MAX, 0xFF, CAPTURE_DURATION_MAX),
    ),
)
def test_capture_id_round_trip(finished: int, slot: int, duration: int) -> None:
    capture_id = pack_capture_id(finished, slot, duration)

    assert 0 <= capture_id <= SIGNED_INT64_MAX
    assert unpack_capture_id(capture_id) == CaptureIdParts(finished, slot, duration)


def test_capture_id_reuses_project_second_as_its_high_32_bits() -> None:
    finished_at = PROJECT_EPOCH_UTC + timedelta(seconds=42, microseconds=999_999)
    seed = capture_id_seed(finished_at, 123_456_789)

    assert seed.finished_project_second == 42
    assert seed.capture_id >> 32 == 42
    assert capture_finished_at(seed.capture_id) == PROJECT_EPOCH_UTC + timedelta(
        seconds=42
    )


def test_capture_id_public_wire_is_lossless_beyond_javascript_safe_integer() -> None:
    capture_id = pack_capture_id(2_097_152, 0, 1)

    assert capture_id == 9_007_199_254_740_993
    assert capture_id > 2**53 - 1
    assert capture_id_wire(capture_id) == "9007199254740993"
    assert parse_capture_id_wire("9007199254740993") == capture_id


@pytest.mark.parametrize(
    "value",
    (None, 1, True, "", "00", "01", "+1", "-1", "1.0", "９"),
)
def test_capture_id_public_wire_rejects_noncanonical_values(value: object) -> None:
    with pytest.raises((TypeError, ValueError, OverflowError)):
        parse_capture_id_wire(value)


def test_capture_id_public_wire_keeps_the_signed_bigint_boundary() -> None:
    assert parse_capture_id_wire(str(SIGNED_INT64_MAX)) == SIGNED_INT64_MAX
    with pytest.raises(ValueError, match="canonical non-negative decimal string"):
        parse_capture_id_wire(str(SIGNED_INT64_MAX + 1))


def test_all_zero_id_and_project_second_zero_are_valid() -> None:
    assert capture_second_boundary(0) == 0
    assert pack_capture_id(0, 0, 0) == 0
    assert unpack_capture_id(0) == CaptureIdParts(0, 0, 0)
    assert capture_id_wire(0) == "0"
    assert parse_capture_id_wire("0") == 0

    seed = capture_id_seed(PROJECT_EPOCH_UTC, 0)
    assert seed == CaptureIdParts(0, 0, 0)
    assert seed.capture_id == 0


@pytest.mark.parametrize(
    "finished_at",
    (
        PROJECT_EPOCH_UTC - timedelta(microseconds=1),
        PROJECT_SECOND_HORIZON_UTC + timedelta(seconds=1),
    ),
)
def test_seed_rejects_finished_at_outside_project_second_range(finished_at) -> None:
    with pytest.raises(ValueError, match="Capture finished_at is outside the ProjectSecond range"):
        capture_id_seed(finished_at, 0)


def test_seed_accepts_the_entire_last_project_second() -> None:
    seed = capture_id_seed(
        PROJECT_SECOND_HORIZON_UTC + timedelta(microseconds=999_999), 0,
    )

    assert seed.finished_project_second == PROJECT_SECOND_MAX
    assert 0 <= seed.capture_id <= SIGNED_INT64_MAX


@pytest.mark.parametrize(("elapsed_ns", "tick"), ((0, 0), (9_999_999, 0), (10_000_000, 1)))
def test_seed_duration_floors_monotonic_elapsed(elapsed_ns: int, tick: int) -> None:
    assert capture_id_seed(PROJECT_EPOCH_UTC, elapsed_ns).duration_tick == tick
    assert capture_duration(capture_id_seed(PROJECT_EPOCH_UTC, elapsed_ns).capture_id) == timedelta(
        milliseconds=10 * tick,
    )


@pytest.mark.parametrize("elapsed_ns", [True, -1, 1.5, (CAPTURE_DURATION_MAX + 1) * 10_000_000])
def test_seed_rejects_invalid_or_unrepresentable_elapsed_duration(elapsed_ns) -> None:
    with pytest.raises(ValueError, match="Capture elapsed"):
        capture_id_seed(PROJECT_EPOCH_UTC, elapsed_ns)


def test_wall_clock_rollback_is_allowed_and_does_not_change_elapsed_duration() -> None:
    elapsed_ns = 1_230_000_000
    later = capture_id_seed(PROJECT_EPOCH_UTC + timedelta(seconds=100), elapsed_ns)
    after_rollback = capture_id_seed(
        PROJECT_EPOCH_UTC + timedelta(seconds=90),
        elapsed_ns,
    )

    assert after_rollback.capture_id < later.capture_id
    assert after_rollback.duration_tick == later.duration_tick == 123
