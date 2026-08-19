"""Platform extensions used by trusted Site-AI package operations."""

from __future__ import annotations

__all__: list[str] = []
from .frontend import (
    FrontendRegistrationIdentity,
    FrontendReleaseError,
    MaterializedFrontend,
    frontend_revision_token,
    materialize_frontend,
    resolve_frontend_asset,
)

__all__ = [
    "FrontendRegistrationIdentity",
    "FrontendReleaseError",
    "MaterializedFrontend",
    "frontend_revision_token",
    "materialize_frontend",
    "resolve_frontend_asset",
]
