from __future__ import annotations


class SiteAiPlatformPersistenceError(RuntimeError):
    """The platform could not prove or complete a durable source action."""


__all__ = ["SiteAiPlatformPersistenceError"]
