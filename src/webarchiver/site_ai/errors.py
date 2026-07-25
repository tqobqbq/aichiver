from __future__ import annotations


class SitePackageError(RuntimeError):
    pass


class SiteAiPlatformPersistenceError(RuntimeError):
    """Site-AI could not prove or complete a platform-owned durable action."""


class SiteAiArtifactIntegrityError(SiteAiPlatformPersistenceError):
    """Artifact bytes changed, disappeared, or failed their stored identity."""


__all__ = [
    "SiteAiArtifactIntegrityError",
    "SiteAiPlatformPersistenceError",
    "SitePackageError",
]
