"""Value contracts shared across package source boundaries."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


class PackageReleaseError(RuntimeError):
    """A current source revision cannot be resolved safely."""


@dataclass(frozen=True, slots=True)
class RuntimeSnapshot:
    package_id: int
    source: Path
    revision: str

    def __post_init__(self) -> None:
        if not isinstance(self.source, Path) or not self.source.is_absolute():
            raise ValueError("runtime source must be an absolute path")
        require_source_revision(self.revision)


def require_source_revision(value: object) -> str:
    """Validate opaque revision text without interpreting its Git format."""

    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or "\x00" in value
        or len(value.encode("utf-8")) > 128
    ):
        raise ValueError("source revision must be normalized text")
    return value


__all__ = [
    "PackageReleaseError",
    "RuntimeSnapshot",
    "require_source_revision",
]
