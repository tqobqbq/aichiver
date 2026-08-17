"""Compact, database-coordinated Capture identifiers.

The signed PostgreSQL ``BIGINT`` layout is deliberately simple::

    [0 sign bit][31-bit finished ProjectSecond][8-bit slot][24-bit duration]

The duration field uses 10 ms ticks.  Production writers currently use slot
zero and resolve the exceptionally rare primary-key collision by increasing
only the duration field.  No process-local state participates in uniqueness.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from webarchiver.time import (
    decode_project_second,
    encode_project_second,
    validate_project_second,
)

CAPTURE_GENERATOR_SLOT = 0
CAPTURE_SLOT_MAX = 0xFF
CAPTURE_DURATION_TICK_NS = 10_000_000
CAPTURE_DURATION_MAX = 0xFFFFFF
CAPTURE_ID_MAX = (1 << 63) - 1
CAPTURE_TIMEOUT_MAX_SECONDS = 165_600

_CAPTURE_TIME_SHIFT = 32
_CAPTURE_SLOT_SHIFT = 24
_CAPTURE_DURATION_MASK = CAPTURE_DURATION_MAX
_CAPTURE_SLOT_MASK = CAPTURE_SLOT_MAX


@dataclass(frozen=True, slots=True)
class CaptureIdParts:
    """Decoded fields, or the initial fields for one allocation attempt."""

    finished_project_second: int
    generator_slot: int
    duration_tick: int

    def __post_init__(self) -> None:
        validate_project_second(self.finished_project_second)
        _bounded_int(
            self.generator_slot, maximum=CAPTURE_SLOT_MAX, name="generator slot"
        )
        _bounded_int(
            self.duration_tick,
            maximum=CAPTURE_DURATION_MAX,
            name="capture duration tick",
        )

    @property
    def capture_id(self) -> int:
        return pack_capture_id(
            self.finished_project_second,
            self.generator_slot,
            self.duration_tick,
        )


def pack_capture_id(
    finished_project_second: int,
    slot: int,
    duration_tick: int,
) -> int:
    """Pack validated fields into one non-negative signed ``BIGINT``."""

    finished = validate_project_second(finished_project_second)
    generator_slot = _bounded_int(slot, maximum=CAPTURE_SLOT_MAX, name="generator slot")
    duration = _bounded_int(
        duration_tick,
        maximum=CAPTURE_DURATION_MAX,
        name="capture duration tick",
    )
    capture_id = (
        (finished << _CAPTURE_TIME_SHIFT)
        | (generator_slot << _CAPTURE_SLOT_SHIFT)
        | duration
    )
    if capture_id > CAPTURE_ID_MAX:  # defensive: the validated layout cannot do this
        raise OverflowError("Capture identifier exceeds signed BIGINT")
    return capture_id


def unpack_capture_id(capture_id: int) -> CaptureIdParts:
    """Decode one Capture identifier and reject foreign layouts."""

    value = _bounded_int(capture_id, maximum=CAPTURE_ID_MAX, name="capture id")
    return CaptureIdParts(
        finished_project_second=value >> _CAPTURE_TIME_SHIFT,
        generator_slot=(value >> _CAPTURE_SLOT_SHIFT) & _CAPTURE_SLOT_MASK,
        duration_tick=value & _CAPTURE_DURATION_MASK,
    )


def capture_id_wire(capture_id: int) -> str:
    """Return the lossless public JSON representation of a Capture id.

    Capture identifiers are signed ``BIGINT`` values and normally exceed the
    exact-integer range of a JavaScript ``number``.  Database and Python code
    keep using integers; every public JSON boundary uses this decimal string.
    Validation here prevents an unrelated integer from being mislabeled as a
    Capture identity.
    """

    return str(unpack_capture_id(capture_id).capture_id)


def parse_capture_id_wire(value: object) -> int:
    """Parse the canonical decimal representation accepted in JSON bodies."""

    if (
        not isinstance(value, str)
        or not value
        or not value.isascii()
        or not value.isdecimal()
        or (len(value) > 1 and value.startswith("0"))
    ):
        raise ValueError("capture id must be a canonical non-negative decimal string")
    capture_id = int(value)
    unpack_capture_id(capture_id)
    return capture_id


def duration_tick_from_elapsed_ns(elapsed_ns: int) -> int:
    """Floor monotonic elapsed nanoseconds to the persisted 10 ms unit."""

    elapsed = _bounded_int(elapsed_ns, maximum=None, name="capture elapsed nanoseconds")
    duration_tick = elapsed // CAPTURE_DURATION_TICK_NS
    if duration_tick > CAPTURE_DURATION_MAX:
        raise OverflowError("capture elapsed time exceeds the 24-bit duration field")
    return duration_tick


def capture_id_seed(finished_at: datetime, elapsed_ns: int) -> CaptureIdParts:
    """Build the first production candidate from wall and monotonic clocks."""

    finished = encode_project_second(finished_at)
    duration = duration_tick_from_elapsed_ns(elapsed_ns)
    return CaptureIdParts(finished, CAPTURE_GENERATOR_SLOT, duration)


def next_capture_id_parts(current: CaptureIdParts) -> CaptureIdParts:
    """Advance only the duration field after a primary-key collision."""

    if not isinstance(current, CaptureIdParts):
        raise TypeError("current must be CaptureIdParts")
    if current.generator_slot != CAPTURE_GENERATOR_SLOT:
        raise ValueError("production Capture allocation requires generator slot 0")
    if current.duration_tick == CAPTURE_DURATION_MAX:
        raise OverflowError("Capture duration field is exhausted")
    return CaptureIdParts(
        current.finished_project_second,
        current.generator_slot,
        current.duration_tick + 1,
    )


def capture_finished_at(capture_id: int) -> datetime:
    """Decode the persisted whole-second Capture finish instant."""

    return decode_project_second(unpack_capture_id(capture_id).finished_project_second)


def capture_duration(capture_id: int) -> timedelta:
    """Decode the approximate duration, including any collision increments."""

    tick = unpack_capture_id(capture_id).duration_tick
    return timedelta(milliseconds=tick * 10)


def capture_second_boundary(project_second: int) -> int:
    """Return the inclusive numeric lower boundary for one finish second."""

    return validate_project_second(project_second) << _CAPTURE_TIME_SHIFT


def _bounded_int(value: object, *, maximum: int | None, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer")
    if value < 0:
        raise ValueError(f"{name} must be non-negative")
    if maximum is not None and value > maximum:
        raise ValueError(f"{name} must be in 0..{maximum}")
    return value


__all__ = [
    "CAPTURE_DURATION_MAX",
    "CAPTURE_DURATION_TICK_NS",
    "CAPTURE_GENERATOR_SLOT",
    "CAPTURE_ID_MAX",
    "CAPTURE_SLOT_MAX",
    "CAPTURE_TIMEOUT_MAX_SECONDS",
    "CaptureIdParts",
    "capture_duration",
    "capture_finished_at",
    "capture_id_wire",
    "capture_id_seed",
    "capture_second_boundary",
    "duration_tick_from_elapsed_ns",
    "next_capture_id_parts",
    "pack_capture_id",
    "parse_capture_id_wire",
    "unpack_capture_id",
]
