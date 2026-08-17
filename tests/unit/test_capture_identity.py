from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from webarchiver.capture_identity import (
    CAPTURE_DURATION_MAX,
    CAPTURE_DURATION_TICK_NS,
    CAPTURE_ID_MAX,
    CAPTURE_TIMEOUT_MAX_SECONDS,
    CaptureIdParts,
    capture_duration,
    capture_finished_at,
    capture_id_wire,
    capture_id_seed,
    capture_second_boundary,
    duration_tick_from_elapsed_ns,
    next_capture_id_parts,
    pack_capture_id,
    parse_capture_id_wire,
    unpack_capture_id,
)
from webarchiver.time import PROJECT_EPOCH_UTC, PROJECT_SECOND_MAX
from webarchiver.site_ai.helper_rpc import HelperCallError
from webarchiver.site_ai.platform_helpers import _requested_timeout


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

    assert 0 <= capture_id <= CAPTURE_ID_MAX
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
    ("elapsed_ns", "tick"),
    (
        (0, 0),
        (9_999_999, 0),
        (10_000_000, 1),
        (CAPTURE_TIMEOUT_MAX_SECONDS * 1_000_000_000, 16_560_000),
        (
            CAPTURE_DURATION_MAX * CAPTURE_DURATION_TICK_NS
            + CAPTURE_DURATION_TICK_NS
            - 1,
            CAPTURE_DURATION_MAX,
        ),
    ),
)
def test_duration_tick_floors_monotonic_elapsed(elapsed_ns: int, tick: int) -> None:
    assert duration_tick_from_elapsed_ns(elapsed_ns) == tick


def test_46_hour_timeout_leaves_collision_headroom() -> None:
    timeout_tick = duration_tick_from_elapsed_ns(
        CAPTURE_TIMEOUT_MAX_SECONDS * 1_000_000_000
    )

    assert CAPTURE_DURATION_MAX - timeout_tick == 217_215
    assert capture_duration(pack_capture_id(1, 0, timeout_tick)) == timedelta(hours=46)


def test_duration_overflow_never_carries_into_slot_or_time() -> None:
    with pytest.raises(OverflowError, match="duration field"):
        duration_tick_from_elapsed_ns(
            (CAPTURE_DURATION_MAX + 1) * CAPTURE_DURATION_TICK_NS
        )
    with pytest.raises(OverflowError, match="duration field is exhausted"):
        next_capture_id_parts(CaptureIdParts(7, 0, CAPTURE_DURATION_MAX))


def test_collision_candidate_increments_duration_only() -> None:
    current = CaptureIdParts(7, 0, 123)

    assert next_capture_id_parts(current) == CaptureIdParts(7, 0, 124)


def test_wall_clock_rollback_is_allowed_and_does_not_change_elapsed_duration() -> None:
    elapsed_ns = 1_230_000_000
    later = capture_id_seed(PROJECT_EPOCH_UTC + timedelta(seconds=100), elapsed_ns)
    after_rollback = capture_id_seed(
        PROJECT_EPOCH_UTC + timedelta(seconds=90),
        elapsed_ns,
    )

    assert after_rollback.capture_id < later.capture_id
    assert after_rollback.duration_tick == later.duration_tick == 123


def test_production_collision_allocator_rejects_nonzero_slot() -> None:
    with pytest.raises(ValueError, match="slot 0"):
        next_capture_id_parts(CaptureIdParts(7, 1, 123))


@pytest.mark.parametrize(
    "call",
    (
        lambda: pack_capture_id(0, 0, -1),
        lambda: pack_capture_id(0, 0, CAPTURE_DURATION_MAX + 1),
        lambda: pack_capture_id(0, 256, 1),
        lambda: pack_capture_id(PROJECT_SECOND_MAX + 1, 0, 1),
        lambda: unpack_capture_id(CAPTURE_ID_MAX + 1),
        lambda: duration_tick_from_elapsed_ns(-1),
    ),
)
def test_capture_identity_rejects_invalid_ranges(call) -> None:
    with pytest.raises((ValueError, OverflowError)):
        call()


@pytest.mark.parametrize(
    "call",
    (
        lambda: pack_capture_id(True, 0, 1),
        lambda: pack_capture_id(0, True, 1),
        lambda: pack_capture_id(0, 0, True),
        lambda: unpack_capture_id(True),
        lambda: duration_tick_from_elapsed_ns(True),
    ),
)
def test_capture_identity_rejects_bool(call) -> None:
    with pytest.raises(TypeError):
        call()


def test_seed_requires_an_aware_finish_time() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        capture_id_seed(datetime(2026, 8, 1), 0)

    assert capture_id_seed(datetime(2026, 8, 1, tzinfo=UTC), 10_000_000)


def test_platform_archive_timeout_accepts_46_hours_and_rejects_more() -> None:
    assert _requested_timeout(
        {"timeout": CAPTURE_TIMEOUT_MAX_SECONDS},
        CAPTURE_TIMEOUT_MAX_SECONDS + 100,
    ) == float(CAPTURE_TIMEOUT_MAX_SECONDS)

    with pytest.raises(HelperCallError, match="must not exceed"):
        _requested_timeout(
            {"timeout": CAPTURE_TIMEOUT_MAX_SECONDS + 0.001},
            CAPTURE_TIMEOUT_MAX_SECONDS + 100,
        )


def test_platform_archive_implicit_timeout_is_capped_at_46_hours() -> None:
    assert _requested_timeout(
        {"timeout": None},
        CAPTURE_TIMEOUT_MAX_SECONDS * 2,
    ) == float(CAPTURE_TIMEOUT_MAX_SECONDS)
