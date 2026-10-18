"""Value contracts shared across package source boundaries."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from aichiver.packages.contracts import PackageUnavailable


class PackageReleaseError(PackageUnavailable):
    """A current source revision cannot be resolved safely."""


@dataclass(frozen=True, slots=True)
class RuntimeSnapshot:
    package_id: int
    source: Path
    revision: str


__all__ = [
    "PackageReleaseError",
    "RuntimeSnapshot",
]
