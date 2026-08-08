"""Fetch-escalation and anti-bot pipeline.

One escalation pipeline keyed by apex domain: cookie reuse, auto-login, a proxy
pool, runtime browser escalation, and Cloudflare/captcha handling. The public
entry point is :class:`CaptureOrchestrator`, which accepts a
:class:`CaptureRequest`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from webarchiver.capture.escalation.request import CaptureRequest

if TYPE_CHECKING:
    from webarchiver.capture.escalation.orchestrator import CaptureOrchestrator

__all__ = ["CaptureOrchestrator", "CaptureRequest"]


def __getattr__(
    name: str,
):  # lazy export, avoids import-time coupling between submodules
    if name == "CaptureOrchestrator":
        from webarchiver.capture.escalation.orchestrator import CaptureOrchestrator

        return CaptureOrchestrator
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
