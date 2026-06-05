"""Fetch-escalation / anti-bot pipeline (g5).

One escalation pipeline keyed by apex domain: cookie reuse, auto-login, a proxy
pool, runtime browser escalation, Cloudflare/captcha handling, and a human
handoff. The public entry point is :class:`CaptureOrchestrator`; capture scripts
reach it through ``BaselineCrawlerScript.fetch``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from webarchiver.capture.escalation.orchestrator import CaptureOrchestrator

__all__ = ["CaptureOrchestrator"]


def __getattr__(name: str):  # lazy export, avoids import-time coupling between submodules
    if name == "CaptureOrchestrator":
        from webarchiver.capture.escalation.orchestrator import CaptureOrchestrator

        return CaptureOrchestrator
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
