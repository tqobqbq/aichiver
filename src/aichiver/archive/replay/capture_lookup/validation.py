"""Replay request and Capture-ID validation."""

from aichiver.capture_identity import capture_finished_at
from aichiver.db.models import GetCapture, PostCapture
from aichiver.time import unix_seconds


def capture_second(capture: GetCapture | PostCapture) -> int:
    """Decode one Capture ID to public Unix seconds."""

    return unix_seconds(capture_finished_at(capture.id))

def validate_integer_id(value: object, label: str) -> int:
    """Return an exact integer identifier, excluding booleans."""

    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{label} must be an integer")
    return value

def _validate_target_second(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("target timestamp must be a non-negative Unix second")
    return value
