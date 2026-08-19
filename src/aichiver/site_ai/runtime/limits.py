from __future__ import annotations

DEFAULT_RENDER_RESULT_MAX_BYTES = 64 * 1024 * 1024

# A render body is base64 encoded, nested in the operation-result object, and
# then nested once more in the worker result object. This fixed allowance also
# covers the bounded Content-Type and JSON syntax around that base64 string.
RENDER_RESULT_JSON_OVERHEAD_BYTES = 16 * 1024


def _positive_limit(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{label} must be an integer")
    if not 1 <= value <= 2**31 - 1:
        raise ValueError(f"{label} must be in 1..{2**31 - 1}")
    return value


def base64_encoded_size(raw_bytes: int) -> int:
    maximum = _positive_limit(raw_bytes, "raw_bytes")
    return 4 * ((maximum + 2) // 3)


def worker_result_max_bytes_for_render(body_max_bytes: int) -> int:
    maximum = base64_encoded_size(body_max_bytes) + RENDER_RESULT_JSON_OVERHEAD_BYTES
    if maximum > 2**31 - 1:
        raise ValueError("render worker result limit exceeds signed 32-bit range")
    return maximum


DEFAULT_WORKER_RESULT_MAX_BYTES = worker_result_max_bytes_for_render(
    DEFAULT_RENDER_RESULT_MAX_BYTES
)


__all__ = [
    "DEFAULT_RENDER_RESULT_MAX_BYTES",
    "DEFAULT_WORKER_RESULT_MAX_BYTES",
    "RENDER_RESULT_JSON_OVERHEAD_BYTES",
    "base64_encoded_size",
    "worker_result_max_bytes_for_render",
]
