"""Value contracts shared across package source boundaries."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


_CANDIDATE_DIGEST_RE = re.compile(r"[0-9a-f]{64}", re.ASCII)


class CandidateContractError(ValueError):
    """A candidate identity is not valid at a source boundary."""


class PackageReleaseError(RuntimeError):
    """A runtime release is incomplete, mutable, or inconsistent."""


class PackageReleaseReadError(PackageReleaseError):
    """Runtime storage could not be read with a reliable, stable outcome."""


class RuntimePointerConflict(PackageReleaseError):
    """The active runtime pointer changed before an operation completed."""


@dataclass(frozen=True, slots=True)
class AcceptedSource:
    package_id: int
    commit_oid: str
    tree_oid: str


@dataclass(frozen=True, slots=True)
class RuntimeSnapshot:
    package_id: int
    source: Path
    digest: str
    commit_oid: str | None
    tree_oid: str | None


def is_candidate_digest(value: object) -> bool:
    return isinstance(value, str) and _CANDIDATE_DIGEST_RE.fullmatch(value) is not None


def require_candidate_digest(value: object) -> str:
    if not is_candidate_digest(value):
        raise CandidateContractError("candidate digest must be lowercase SHA-256")
    return value


__all__ = [
    "AcceptedSource",
    "CandidateContractError",
    "PackageReleaseError",
    "PackageReleaseReadError",
    "RuntimePointerConflict",
    "RuntimeSnapshot",
    "is_candidate_digest",
    "require_candidate_digest",
]
