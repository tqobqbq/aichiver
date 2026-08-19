from __future__ import annotations


class SiteAiPlatformExecutionError(RuntimeError):
    """The platform could not establish or prove a safe execution boundary."""


__all__ = ["SiteAiPlatformExecutionError"]
