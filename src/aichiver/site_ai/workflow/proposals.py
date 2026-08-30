"""Workflow-owned knowledge-proposal identities and storage port."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol, cast

from aichiver.integer_limits import SIGNED_INT64_MAX, validate_signed_int32


class KnowledgeProposalError(ValueError):
    """A proposal identity or storage operation is invalid."""


@dataclass(frozen=True, slots=True)
class KnowledgeProposalRound:
    job_id: int
    apex_domain_id: int
    review_epoch: int

    def __post_init__(self) -> None:
        validate_signed_int32(self.job_id, label="knowledge proposal job id")
        validate_signed_int32(
            self.apex_domain_id,
            label="knowledge proposal apex domain id",
        )
        if (
            isinstance(self.review_epoch, bool)
            or not isinstance(self.review_epoch, int)
            or not 1 <= self.review_epoch <= SIGNED_INT64_MAX
        ):
            raise KnowledgeProposalError(
                "knowledge proposal review epoch must be an integer in "
                f"1..{SIGNED_INT64_MAX}"
            )

    def bind(self, candidate_commit_oid: str) -> KnowledgeProposalIdentity:
        return KnowledgeProposalIdentity(
            job_id=self.job_id,
            apex_domain_id=self.apex_domain_id,
            candidate_commit_oid=candidate_commit_oid,
            review_epoch=self.review_epoch,
        )


@dataclass(frozen=True, slots=True)
class KnowledgeProposalIdentity:
    job_id: int
    apex_domain_id: int
    candidate_commit_oid: str
    review_epoch: int

    def __post_init__(self) -> None:
        KnowledgeProposalRound(
            self.job_id,
            self.apex_domain_id,
            self.review_epoch,
        )
        _commit_oid(self.candidate_commit_oid)

    @property
    def round(self) -> KnowledgeProposalRound:
        return KnowledgeProposalRound(
            self.job_id,
            self.apex_domain_id,
            self.review_epoch,
        )


class KnowledgeProposalAdoption(Protocol):
    state: Literal["draft", "sealed"]
    workspace: Path


class KnowledgeProposalPort(Protocol):
    """Exact proposal lifecycle required by workflow and delete coordination."""

    root: Path

    def prepare(self, proposal_round: KnowledgeProposalRound) -> Path: ...

    def bind_candidate(
        self,
        identity: KnowledgeProposalIdentity,
        *,
        expected_commit_oid: str | None,
    ) -> Path: ...

    def bound_identity(self, job_id: int) -> KnowledgeProposalIdentity | None: ...

    def adopt_bound(
        self,
        target: KnowledgeProposalIdentity,
        *,
        before_epoch: int,
    ) -> KnowledgeProposalAdoption | None: ...

    def has_bound(
        self,
        identity: KnowledgeProposalIdentity,
    ) -> Literal["draft", "sealed"] | None: ...

    def seal(
        self,
        identity: KnowledgeProposalIdentity,
        *,
        captured_at: str | None = None,
    ) -> object: ...

    def reopen(self, identity: KnowledgeProposalIdentity) -> Path: ...

    def load(
        self,
        identity: KnowledgeProposalIdentity,
        *,
        expected_manifest_sha256: str | None = None,
    ) -> object: ...

    def discard_job(
        self,
        job_id: int,
        *,
        keep_review_epoch: int | None = None,
    ) -> int: ...


_PORT_METHODS = (
    "adopt_bound",
    "bind_candidate",
    "bound_identity",
    "discard_job",
    "has_bound",
    "load",
    "prepare",
    "reopen",
    "seal",
)


def require_knowledge_proposal_port(
    value: object,
    *,
    expected_root: Path,
) -> KnowledgeProposalPort:
    if any(not callable(getattr(value, name, None)) for name in _PORT_METHODS):
        raise TypeError("knowledge_proposals must implement the workflow proposal port")
    if getattr(value, "root", None) != expected_root:
        raise ValueError("knowledge proposals and repository must share a layout")
    return cast(KnowledgeProposalPort, value)


def _commit_oid(value: object) -> str:
    try:
        encoded = value.encode("utf-8") if type(value) is str else b""
    except UnicodeEncodeError as exc:
        raise KnowledgeProposalError("candidate commit OID is invalid") from exc
    if (
        type(value) is not str
        or not value
        or value != value.strip()
        or "\x00" in value
        or len(encoded) > 128
    ):
        raise KnowledgeProposalError("candidate commit OID is invalid")
    return value


__all__ = [
    "KnowledgeProposalError",
    "KnowledgeProposalIdentity",
    "KnowledgeProposalPort",
    "KnowledgeProposalRound",
    "require_knowledge_proposal_port",
]
