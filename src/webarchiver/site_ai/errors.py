from __future__ import annotations


class SitePackageError(RuntimeError):
    pass


class SiteAiPlatformPersistenceError(RuntimeError):
    """Site-AI could not prove or complete a platform-owned durable action."""


class SiteAiPlatformExecutionError(RuntimeError):
    """The platform could not establish or prove a safe execution boundary."""


__all__ = [
    "SiteAiPlatformExecutionError",
    "SiteAiPlatformPersistenceError",
    "SitePackageError",
]
