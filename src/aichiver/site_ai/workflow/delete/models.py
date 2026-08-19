"""Package-delete contracts, value objects, and durable intent encoding."""

from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Callable, Mapping, Protocol, Sequence

from aichiver.integer_limits import validate_signed_int32
from aichiver.site_ai.console.contracts import MAX_REVIEW_INSTRUCTION_BYTES
from aichiver.site_ai.workflow.state import (
    JobSnapshot,
    WorkflowConflict,
    WorkflowInvariantError,
    require_package_id,
)


class PackageDeleteError(RuntimeError):
    """Base class for package-delete coordination failures."""


class DeleteConflictsRemain(WorkflowConflict):
    """Apex/package workflows must finish their cleanup before rebinding."""

    def __init__(self, job_ids: Sequence[int]) -> None:
        self.job_ids = tuple(sorted(set(int(value) for value in job_ids)))
        super().__init__(
            "conflicting Site-AI jobs remain: "
            + ", ".join(str(value) for value in self.job_ids)
        )


class DeleteAuthoringCleanupUnavailable(PackageDeleteError):
    """Package authoring processes could not be settled reliably."""


class DeleteOutcomeIndeterminate(PackageDeleteError):
    """The final database outcome could not be proved after a failure."""


@dataclass(frozen=True, slots=True)
class DeleteTicket:
    """Stable identity needed to resume any pre-commit delete phase."""

    job_id: int
    package_id: int

    def __post_init__(self) -> None:
        try:
            validate_signed_int32(self.job_id, label="delete job id")
        except ValueError as exc:
            raise WorkflowInvariantError(str(exc)) from exc
        require_package_id(self.package_id)


class DeleteCleanupPending(PackageDeleteError):
    """The database deletion committed but unreachable assets remain."""

    def __init__(self, ticket: DeleteTicket) -> None:
        self.ticket = ticket
        super().__init__(
            f"package {ticket.package_id} was deleted but asset cleanup is pending"
        )


DeleteTicketVerifier = Callable[[DeleteTicket], None]


@dataclass(frozen=True, slots=True)
class DeleteFence:
    ticket: DeleteTicket
    job: JobSnapshot
    took_over_writer: bool


@dataclass(frozen=True, slots=True)
class ApexReplacement:
    apex_domain_id: int
    package_id: int

    def __post_init__(self) -> None:
        try:
            validate_signed_int32(
                self.apex_domain_id,
                label="replacement apex id",
            )
        except ValueError as exc:
            raise WorkflowInvariantError(str(exc)) from exc
        require_package_id(self.package_id, allow_default=True)


@dataclass(frozen=True, slots=True)
class DeletePlan:
    ticket: DeleteTicket
    replacements: tuple[ApexReplacement, ...]

    @property
    def replacement_package_ids(self) -> tuple[int, ...]:
        return tuple(sorted({item.package_id for item in self.replacements}))

    def as_mapping(self) -> dict[int, int]:
        return {item.apex_domain_id: item.package_id for item in self.replacements}


@dataclass(frozen=True, slots=True)
class DeleteOutcome:
    ticket: DeleteTicket
    replacements: tuple[ApexReplacement, ...]
    already_committed: bool = False


@dataclass(frozen=True, slots=True)
class DeleteReconcileFailure:
    ticket: DeleteTicket
    error: BaseException


@dataclass(frozen=True, slots=True)
class DeleteReconcileReport:
    visited: tuple[DeleteTicket, ...]
    outcomes: tuple[DeleteOutcome, ...]
    failures: tuple[DeleteReconcileFailure, ...]


class PackageDeleteAssets(Protocol):
    """Idempotent cleanup outside database transactions."""

    def discard_superseded_workflow(
        self,
        ticket: DeleteTicket,
        *,
        verify_ticket: DeleteTicketVerifier,
    ) -> None: ...

    def discard_deleted_package(
        self,
        ticket: DeleteTicket,
        *,
        verify_ticket: DeleteTicketVerifier,
    ) -> None: ...


class AuthoringCleanup(Protocol):
    """Composition-owned cleanup of authoring processes for one package."""

    def __call__(self, package_id: int) -> None: ...


class PackageSnapshotVerifier(Protocol):
    """Verify an active replacement has a usable immutable snapshot."""

    def require_available(self, package_id: int) -> None: ...


def encode_replacement_intent(
    replacements: Mapping[int, int],
    target_package_id: int,
) -> str:
    normalized = _normalize_replacements(
        replacements,
        target_package_id=target_package_id,
    )
    encoded = json.dumps(normalized, sort_keys=True, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > MAX_REVIEW_INSTRUCTION_BYTES:
        raise WorkflowInvariantError(
            "delete replacement intent exceeds the "
            f"{MAX_REVIEW_INSTRUCTION_BYTES}-byte limit"
        )
    return encoded


def decode_replacement_intent(
    encoded: object,
    target_package_id: int,
) -> dict[int, int]:
    if not isinstance(encoded, str):
        raise WorkflowInvariantError("delete job is missing its replacement intent")
    if len(encoded.encode("utf-8")) > MAX_REVIEW_INSTRUCTION_BYTES:
        raise WorkflowInvariantError("delete replacement intent exceeds its byte limit")
    try:
        raw = json.loads(encoded, object_pairs_hook=_unique_json_object)
    except (TypeError, ValueError) as exc:
        raise WorkflowInvariantError("delete replacement intent is invalid JSON") from exc
    if not isinstance(raw, dict):
        raise WorkflowInvariantError("delete replacement intent must be a JSON object")

    replacements: dict[int, int] = {}
    for raw_apex_id, replacement in raw.items():
        try:
            apex_id = int(raw_apex_id)
        except (TypeError, ValueError) as exc:
            raise WorkflowInvariantError(
                "replacement intent apex ids must be decimal integers"
            ) from exc
        if str(apex_id) != raw_apex_id:
            raise WorkflowInvariantError(
                "replacement intent apex ids must use canonical decimal notation"
            )
        replacements[apex_id] = replacement

    normalized = _normalize_replacements(
        replacements,
        target_package_id=target_package_id,
    )
    if encode_replacement_intent(normalized, target_package_id) != encoded:
        raise WorkflowInvariantError("delete replacement intent is not canonical")
    return normalized


def require_requested_plan_matches(
    plan: DeletePlan,
    requested: Mapping[int, int],
) -> None:
    actual = plan.as_mapping()
    if set(requested) - set(actual) or any(
        package_id != requested.get(apex_id, 0)
        for apex_id, package_id in actual.items()
    ):
        raise WorkflowConflict(
            "durable drain intent differs from the requested replacements"
        )


def _normalize_replacements(
    replacements: Mapping[int, int],
    *,
    target_package_id: int,
) -> dict[int, int]:
    if not isinstance(replacements, Mapping):
        raise WorkflowInvariantError("replacement intent must be a mapping")
    normalized: dict[int, int] = {}
    for raw_apex_id, raw_package_id in replacements.items():
        try:
            apex_id = validate_signed_int32(
                raw_apex_id,
                label="replacement apex id",
            )
        except ValueError as exc:
            raise WorkflowInvariantError(str(exc)) from exc
        replacement = require_package_id(raw_package_id, allow_default=True)
        if replacement == target_package_id:
            raise WorkflowInvariantError(
                "delete replacement cannot be the target package"
            )
        normalized[apex_id] = replacement
    return normalized


def _unique_json_object(pairs: Sequence[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


__all__ = [
    "ApexReplacement",
    "AuthoringCleanup",
    "DeleteAuthoringCleanupUnavailable",
    "DeleteCleanupPending",
    "DeleteConflictsRemain",
    "DeleteFence",
    "DeleteOutcome",
    "DeleteOutcomeIndeterminate",
    "DeletePlan",
    "DeleteReconcileFailure",
    "DeleteReconcileReport",
    "DeleteTicket",
    "DeleteTicketVerifier",
    "PackageDeleteAssets",
    "PackageDeleteError",
    "PackageSnapshotVerifier",
    "decode_replacement_intent",
    "encode_replacement_intent",
    "require_requested_plan_matches",
]
