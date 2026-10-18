"""Frontend release values and the errors HTTP routes map to status codes."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


class FrontendRuntimeError(RuntimeError):
    pass


class FrontendNotFound(FrontendRuntimeError):
    pass


class FrontendReleaseGone(FrontendRuntimeError):
    pass


class FrontendRevisionChanged(FrontendRuntimeError):
    pass


class FrontendCurrentUnavailable(FrontendRuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class FrontendRelease:
    package_id: int
    revision: str


@dataclass(frozen=True, slots=True)
class FrontendAsset:
    path: Path
    size_bytes: int
    media_type: str
    relative_path: str
    spa_fallback: bool


__all__ = [
    "FrontendAsset",
    "FrontendCurrentUnavailable",
    "FrontendNotFound",
    "FrontendRelease",
    "FrontendReleaseGone",
    "FrontendRevisionChanged",
    "FrontendRuntimeError",
]
