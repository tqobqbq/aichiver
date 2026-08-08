"""No-op lifecycle hooks for the default Site-AI package."""

from __future__ import annotations

from typing import Any


LIMITS: dict[str, dict[str, float | int]] = {
    "validation": {},
    "runtime": {},
}


def prepare(ctx: Any) -> None:
    del ctx


def trial(ctx: Any) -> None:
    del ctx
