"""Typed requests and envelopes for trusted package operations."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from pathlib import PurePosixPath
import re
from typing import TypeAlias

from site_package_sdk import CaptureRef, FrontendActionRequest

from aichiver.site_ai.extensions.frontier import FrontierSelection
from aichiver.site_ai.extensions.frontend import (
    FrontendRegistrationIdentity,
    FrontendReleaseError,
)
from aichiver.site_ai.extensions.periodic import PeriodicSelection
from aichiver.site_ai.runtime.protocol.contracts import (
    OperationKind as _OperationKind,
    _canonical_url,
    _job_id,
    _nullable_text,
    _signed_int32,
    _stable_name,
    _text,
)


@dataclass(frozen=True, slots=True)
class ProcessUrlOperation:
    """A coordinator selection, not a package-controlled URL request."""

    selection: FrontierSelection

    def __post_init__(self) -> None:
        if type(self.selection) is not FrontierSelection:
            raise TypeError("selection must be FrontierSelection")
        _nullable_text(
            self.selection.suppression_reason,
            "suppression_reason",
            maximum_bytes=120,
        )


@dataclass(frozen=True, slots=True)
class RenderOperation:
    url: str
    capture: CaptureRef

    def __post_init__(self) -> None:
        _canonical_url(self.url, "render URL")
        if type(self.capture) is not CaptureRef:
            raise TypeError("capture must be CaptureRef")


@dataclass(frozen=True, slots=True)
class ValidationOperation:
    job_id: str
    candidate_id: int
    candidate_commit_oid: str

    def __post_init__(self) -> None:
        _job_id(self.job_id)
        _signed_int32(self.candidate_id, "candidate_id")
        _revision(self.candidate_commit_oid, "candidate_commit_oid")


@dataclass(frozen=True, slots=True)
class ActivationPrepareOperation:
    job_id: str
    package_id: int
    expected_claim_owner: str
    expected_claim_epoch: int
    expected_current_package_id: int
    candidate_commit_oid: str
    expected_current_commit_oid: str | None
    frontend_registered_name: str | None
    frontend_static_root: str | None

    def __post_init__(self) -> None:
        _job_id(self.job_id)
        _signed_int32(self.package_id, "package_id")
        if (
            type(self.expected_claim_owner) is not str
            or not self.expected_claim_owner
            or self.expected_claim_owner != self.expected_claim_owner.strip()
            or len(self.expected_claim_owner) > 120
        ):
            raise ValueError("expected_claim_owner must be normalized text")
        _signed_int32(self.expected_claim_epoch, "expected_claim_epoch")
        if self.expected_claim_epoch <= 0:
            raise ValueError("expected_claim_epoch must be positive")
        _signed_int32(
            self.expected_current_package_id,
            "expected_current_package_id",
        )
        _revision(self.candidate_commit_oid, "candidate_commit_oid")
        if self.expected_current_commit_oid is not None:
            _revision(
                self.expected_current_commit_oid,
                "expected_current_commit_oid",
            )
        registration = (self.frontend_registered_name, self.frontend_static_root)
        if registration == (None, None):
            return
        if None in registration:
            raise ValueError("activation frontend registration must be an exact pair")
        try:
            FrontendRegistrationIdentity(
                self.frontend_registered_name,  # type: ignore[arg-type]
                self.frontend_static_root,  # type: ignore[arg-type]
            )
        except (FrontendReleaseError, TypeError) as exc:
            raise ValueError("activation frontend registration is invalid") from exc

    @property
    def frontend_registration(self) -> FrontendRegistrationIdentity | None:
        if self.frontend_registered_name is None:
            return None
        return FrontendRegistrationIdentity(
            self.frontend_registered_name,
            self.frontend_static_root,  # type: ignore[arg-type]
        )


@dataclass(frozen=True, slots=True)
class PeriodicOperation:
    selection: PeriodicSelection

    def __post_init__(self) -> None:
        if type(self.selection) is not PeriodicSelection:
            raise TypeError("selection must be PeriodicSelection")
        _stable_name(self.selection.task_name, "task_name", maximum_bytes=200)
        if self.selection.schedule_version == 2**31 - 1:
            raise ValueError("periodic schedule_version cannot be incremented")
        if self.selection.last_settlement_token == self.selection.settlement_token:
            raise ValueError("periodic settlement token must be new")


@dataclass(frozen=True, slots=True)
class FrontendActionOperation:
    package_id: int
    package_revision: str
    source_revision: str
    registered_name: str
    static_root: str
    request: FrontendActionRequest

    def __post_init__(self) -> None:
        _signed_int32(self.package_id, "package_id")
        revision = _text(
            self.package_revision,
            "package_revision",
            minimum_bytes=43,
            maximum_bytes=43,
        )
        if re.fullmatch(r"[A-Za-z0-9_-]{43}", revision) is None:
            raise ValueError("package_revision must be unpadded base64url")
        try:
            revision_bytes = base64.urlsafe_b64decode(revision + "=")
        except ValueError as exc:
            raise ValueError("package_revision must be base64url SHA-256") from exc
        if (
            len(revision_bytes) != 32
            or base64.urlsafe_b64encode(revision_bytes).rstrip(b"=").decode("ascii")
            != revision
        ):
            raise ValueError("package_revision must be canonical base64url SHA-256")
        _revision(self.source_revision, "source_revision")
        _stable_name(self.registered_name, "registered_name", maximum_bytes=120)
        root = _text(
            self.static_root,
            "static_root",
            minimum_bytes=1,
            maximum_bytes=500,
        )
        root_path = PurePosixPath(root)
        if (
            "\\" in root
            or root_path.is_absolute()
            or root_path.as_posix() != root
            or any(part in {"", ".", ".."} for part in root_path.parts)
        ):
            raise ValueError("static_root must be a canonical relative POSIX path")
        if type(self.request) is not FrontendActionRequest:
            raise TypeError("request must be FrontendActionRequest")


Operation: TypeAlias = (
    ProcessUrlOperation
    | RenderOperation
    | ValidationOperation
    | ActivationPrepareOperation
    | PeriodicOperation
    | FrontendActionOperation
)


@dataclass(frozen=True, slots=True)
class OperationEnvelope:
    request: Operation
    trace_id: str | None = None

    def __post_init__(self) -> None:
        operation_kind(self.request)
        if self.trace_id is not None:
            _text(
                self.trace_id,
                "trace_id",
                minimum_bytes=1,
                maximum_bytes=128,
            )

    @property
    def operation(self) -> _OperationKind:
        return operation_kind(self.request)


def operation_kind(operation: Operation) -> _OperationKind:
    if type(operation) is ProcessUrlOperation:
        return _OperationKind.PROCESS_URL
    if type(operation) is RenderOperation:
        return _OperationKind.RENDER
    if type(operation) is ValidationOperation:
        return _OperationKind.VALIDATION
    if type(operation) is ActivationPrepareOperation:
        return _OperationKind.ACTIVATION_PREPARE
    if type(operation) is PeriodicOperation:
        return _OperationKind.PERIODIC
    if type(operation) is FrontendActionOperation:
        return _OperationKind.FRONTEND_ACTION
    raise TypeError("unsupported operation type")


def _revision(value: object, label: str) -> str:
    """Validate wire text only; the Git repository owns OID normalization."""

    revision = _text(value, label, minimum_bytes=1, maximum_bytes=128)
    if revision != revision.strip():
        raise ValueError(f"{label} must be normalized text")
    return revision


__all__ = [
    "ActivationPrepareOperation",
    "FrontendActionOperation",
    "Operation",
    "OperationEnvelope",
    "PeriodicOperation",
    "ProcessUrlOperation",
    "RenderOperation",
    "ValidationOperation",
    "operation_kind",
]
