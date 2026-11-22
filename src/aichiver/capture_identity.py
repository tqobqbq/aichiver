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

from aichiver.integer_limits import SIGNED_INT64_MAX
from aichiver.time import PROJECT_SECOND_MAX, decode_project_second, encode_project_second

CAPTURE_GENERATOR_SLOT = 0
CAPTURE_DURATION_TICK_NS = 10_000_000
CAPTURE_DURATION_MAX = 0xFFFFFF
CAPTURE_TIMEOUT_MAX_SECONDS = 165_600

_CAPTURE_TIME_SHIFT = 32
_CAPTURE_SLOT_SHIFT = 24
_CAPTURE_DURATION_MASK = CAPTURE_DURATION_MAX
_CAPTURE_SLOT_MASK = 0xFF


@dataclass(frozen=True, slots=True)
class CaptureIdParts:
    """Decoded fields, or the initial fields for one allocation attempt."""

    finished_project_second: int
    generator_slot: int
    duration_tick: int

    @property
    def capture_id(self) -> int:
        return pack_capture_id(self.finished_project_second, self.generator_slot, self.duration_tick)


def pack_capture_id(finished_project_second: int, slot: int, duration_tick: int) -> int:
    """Pack the fields into one non-negative signed ``BIGINT``."""

    return (finished_project_second << _CAPTURE_TIME_SHIFT) | (slot << _CAPTURE_SLOT_SHIFT) | duration_tick


def unpack_capture_id(capture_id: int) -> CaptureIdParts:
    return CaptureIdParts(
        finished_project_second=capture_id >> _CAPTURE_TIME_SHIFT,
        generator_slot=(capture_id >> _CAPTURE_SLOT_SHIFT) & _CAPTURE_SLOT_MASK,
        duration_tick=capture_id & _CAPTURE_DURATION_MASK,
    )


def capture_id_wire(capture_id: int) -> str:
    """Return the lossless public JSON representation of a Capture id.

    Capture identifiers are signed ``BIGINT`` values and normally exceed the
    exact-integer range of a JavaScript ``number``.  Database and Python code
    keep using integers; every public JSON boundary uses this decimal string.
    """

    return str(capture_id)


def parse_capture_id_wire(value: object) -> int:
    """Parse the canonical decimal representation accepted in JSON bodies."""

    if (
        not isinstance(value, str)
        or not value
        or not value.isascii()
        or not value.isdecimal()
        or (len(value) > 1 and value.startswith("0"))
        or int(value) > SIGNED_INT64_MAX
    ):
        raise ValueError("capture id must be a canonical non-negative decimal string")
    return int(value)


def capture_id_seed(finished_at: datetime, elapsed_ns: int) -> CaptureIdParts:
    """Build the first production candidate from wall and monotonic clocks."""

    if type(elapsed_ns) is not int or elapsed_ns < 0:
        raise ValueError("Capture elapsed_ns must be a non-negative integer")
    duration_tick = elapsed_ns // CAPTURE_DURATION_TICK_NS
    if duration_tick > CAPTURE_DURATION_MAX:
        raise ValueError("Capture elapsed duration exceeds the 24-bit field")
    second = encode_project_second(finished_at)
    if not 0 <= second <= PROJECT_SECOND_MAX:
        raise ValueError("Capture finished_at is outside the ProjectSecond range")
    return CaptureIdParts(second, CAPTURE_GENERATOR_SLOT, duration_tick)


def capture_finished_at(capture_id: int) -> datetime:
    """Decode the persisted whole-second Capture finish instant."""

    return decode_project_second(unpack_capture_id(capture_id).finished_project_second)


def capture_duration(capture_id: int) -> timedelta:
    """Decode the approximate duration, including any collision increments."""

    return timedelta(milliseconds=unpack_capture_id(capture_id).duration_tick * 10)


def capture_second_boundary(project_second: int) -> int:
    """Return the inclusive numeric lower boundary for one finish second."""

    return project_second << _CAPTURE_TIME_SHIFT


__all__ = [
    "CAPTURE_DURATION_MAX",
    "CAPTURE_DURATION_TICK_NS",
    "CAPTURE_GENERATOR_SLOT",
    "CAPTURE_TIMEOUT_MAX_SECONDS",
    "CaptureIdParts",
    "capture_duration",
    "capture_finished_at",
    "capture_id_wire",
    "capture_id_seed",
    "capture_second_boundary",
    "pack_capture_id",
    "parse_capture_id_wire",
    "unpack_capture_id",
]
