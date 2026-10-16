from __future__ import annotations

SIGNED_INT16_MIN = -(1 << 15)
SIGNED_INT16_MAX = (1 << 15) - 1
SIGNED_INT32_MIN = -(1 << 31)
SIGNED_INT32_MAX = (1 << 31) - 1
SIGNED_INT64_MIN = -(1 << 63)
SIGNED_INT64_MAX = (1 << 63) - 1


__all__ = [
    "SIGNED_INT16_MIN",
    "SIGNED_INT16_MAX",
    "SIGNED_INT32_MIN",
    "SIGNED_INT32_MAX",
    "SIGNED_INT64_MIN",
    "SIGNED_INT64_MAX",
]
