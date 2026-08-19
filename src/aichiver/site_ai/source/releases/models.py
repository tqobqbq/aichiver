"""Immutable materialized release identity."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class PackageRelease:
    package_id: int
    root: Path
    source: Path
    commit_oid: str
    tree_oid: str
    digest: str


__all__ = [
    "PackageRelease",
]
