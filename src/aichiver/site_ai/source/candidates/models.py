"""Candidate identities and their validation invariants."""

from __future__ import annotations

from dataclasses import dataclass

from aichiver.integer_limits import (
    validate_nonzero_signed_int32,
    validate_signed_int32,
)
from aichiver.site_ai.source.contracts import require_candidate_digest


class CandidateStoreError(RuntimeError):
    """A candidate workspace or sealed snapshot cannot be trusted."""


def _positive_int(value: object, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise CandidateStoreError(f"{label} must be a positive integer")
    return value


def _job_id(value: object) -> int:
    try:
        return validate_signed_int32(value, label="job_id")
    except ValueError as exc:
        raise CandidateStoreError(str(exc)) from exc


def _package_id(value: object, *, label: str = "package_id") -> int:
    try:
        return validate_nonzero_signed_int32(value, label=label)
    except ValueError as exc:
        raise CandidateStoreError(str(exc)) from exc


@dataclass(frozen=True, slots=True)
class CandidateScope:
    job_id: int
    claim_epoch: int

    def __post_init__(self) -> None:
        _job_id(self.job_id)
        _positive_int(self.claim_epoch, label="claim_epoch")


@dataclass(frozen=True, slots=True)
class CandidateSeal:
    job_id: int
    digest: str
    creator_epoch: int

    def __post_init__(self) -> None:
        _job_id(self.job_id)
        require_candidate_digest(self.digest)
        _positive_int(self.creator_epoch, label="creator_epoch")


@dataclass(frozen=True, slots=True)
class CandidateReview:
    seal: CandidateSeal

    @property
    def job_id(self) -> int:
        return self.seal.job_id

    @property
    def digest(self) -> str:
        return self.seal.digest

    @property
    def reviewed_epoch(self) -> int:
        return self.seal.creator_epoch


__all__ = [
    "CandidateReview",
    "CandidateScope",
    "CandidateSeal",
    "CandidateStoreError",
]
