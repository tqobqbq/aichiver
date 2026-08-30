"""Frontend release values and narrow runtime protocols."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
import re
from typing import Protocol

from site_package_sdk import FrontendActionRequest

from aichiver.integer_limits import validate_signed_int32
from aichiver.site_ai.extensions.frontend import (
    FrontendRegistrationIdentity,
    FrontendReleaseError,
    frontend_revision_token,
)
from aichiver.site_ai.runtime.protocol.operations import FrontendActionOperation
from aichiver.site_ai.source.contracts import RuntimeSnapshot

_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}\Z")
_REVISION_RE = re.compile(r"[A-Za-z0-9_-]{43}\Z")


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


class FrontendIntegrityError(FrontendCurrentUnavailable):
    pass


class FrontendStorageError(FrontendCurrentUnavailable):
    pass


class RetentionState(str, Enum):
    UNRETAINED = "unretained"
    RETAINED = "retained"
    EXPIRED = "expired"


@dataclass(frozen=True, slots=True)
class FrontendManifest:
    package_id: int
    package_revision: str
    source_revision: str
    registered_name: str | None
    static_root: str | None

    def __post_init__(self) -> None:
        validate_signed_int32(self.package_id, label="package_id")
        if (
            not isinstance(self.package_revision, str)
            or _REVISION_RE.fullmatch(self.package_revision) is None
        ):
            raise FrontendIntegrityError("frontend manifest revision is invalid")
        values = (self.registered_name, self.static_root)
        if all(value is None for value in values):
            registration = None
        elif all(value is not None for value in values):
            try:
                registration = FrontendRegistrationIdentity(
                    self.registered_name,  # type: ignore[arg-type]
                    self.static_root,  # type: ignore[arg-type]
                )
            except (FrontendReleaseError, TypeError) as exc:
                raise FrontendIntegrityError(
                    "frontend manifest registration is invalid"
                ) from exc
        else:
            raise FrontendIntegrityError("frontend manifest shape is invalid")
        try:
            expected = frontend_revision_token(
                package_id=self.package_id,
                source_revision=self.source_revision,
                registration=registration,
            )
        except (FrontendReleaseError, TypeError, ValueError) as exc:
            raise FrontendIntegrityError(
                "frontend manifest source identity is invalid"
            ) from exc
        if self.package_revision != expected:
            raise FrontendIntegrityError(
                "frontend manifest does not match its revision token"
            )

    @property
    def is_tombstone(self) -> bool:
        return self.registered_name is None

    @property
    def registration(self) -> FrontendRegistrationIdentity | None:
        if self.is_tombstone:
            return None
        return FrontendRegistrationIdentity(
            self.registered_name,  # type: ignore[arg-type]
            self.static_root,  # type: ignore[arg-type]
        )

    @property
    def identity(self) -> tuple[object, ...]:
        return (
            self.package_id,
            self.package_revision,
            self.source_revision,
            self.registered_name,
            self.static_root,
        )

    def action_operation(
        self,
        request: FrontendActionRequest,
    ) -> FrontendActionOperation:
        if self.is_tombstone:
            raise FrontendReleaseGone(
                "no frontend is published for this revision"
            )
        return FrontendActionOperation(
            package_id=self.package_id,
            package_revision=self.package_revision,
            source_revision=self.source_revision,
            registered_name=self.registered_name,  # type: ignore[arg-type]
            static_root=self.static_root,  # type: ignore[arg-type]
            request=request,
        )


@dataclass(frozen=True, slots=True)
class LocatedFrontendManifest:
    manifest: FrontendManifest
    retention: RetentionState
    superseded_until: datetime | None


@dataclass(frozen=True, slots=True)
class PackageFrontendState:
    package_id: int
    is_active: bool
    current_commit_oid: str | None
    registered_name: str | None
    static_root: str | None

    def __post_init__(self) -> None:
        validate_signed_int32(self.package_id, label="package_id")
        if self.package_id == 0:
            raise FrontendIntegrityError(
                "database frontend state must belong to a nonzero package"
            )
        if type(self.is_active) is not bool:
            raise FrontendIntegrityError("package active state is invalid")
        if self.current_commit_oid is not None and (
            not isinstance(self.current_commit_oid, str)
            or not self.current_commit_oid
            or self.current_commit_oid != self.current_commit_oid.strip()
            or len(self.current_commit_oid.encode("utf-8")) > 128
        ):
            raise FrontendIntegrityError("package current commit is invalid")
        elif self.is_active and self.current_commit_oid is None:
            raise FrontendIntegrityError(
                "active nonzero package has no current commit"
            )
        if self.registered_name is None and self.static_root is None:
            return
        if self.registered_name is None or self.static_root is None:
            raise FrontendIntegrityError("frontend registration shape is invalid")
        try:
            FrontendRegistrationIdentity(self.registered_name, self.static_root)
        except FrontendReleaseError as exc:
            raise FrontendIntegrityError(
                "current frontend registration is invalid"
            ) from exc

    @property
    def registration(self) -> FrontendRegistrationIdentity | None:
        if self.registered_name is None:
            return None
        return FrontendRegistrationIdentity(
            self.registered_name,
            self.static_root,  # type: ignore[arg-type]
        )


@dataclass(frozen=True, slots=True)
class ResolvedFrontendRelease:
    manifest: FrontendManifest
    source: RuntimeSnapshot

    def __post_init__(self) -> None:
        if type(self.manifest) is not FrontendManifest:
            raise TypeError("manifest must be FrontendManifest")
        if type(self.source) is not RuntimeSnapshot:
            raise TypeError("source must be RuntimeSnapshot")
        if (
            self.source.package_id != self.manifest.package_id
            or self.source.revision != self.manifest.source_revision
        ):
            raise FrontendIntegrityError(
                "resolved frontend source does not match its manifest"
            )


@dataclass(frozen=True, slots=True)
class FrontendAsset:
    content: bytes
    media_type: str
    relative_path: str
    spa_fallback: bool


class CurrentSourceResolver(Protocol):
    def resolve(
        self,
        package_id: object,
        current_commit_oid: object | None,
    ) -> RuntimeSnapshot: ...


class FrontendWorker(Protocol):
    def execute(self, envelope: dict[str, object]) -> object: ...


def frontend_name(value: object) -> str:
    if not isinstance(value, str) or _NAME_RE.fullmatch(value) is None:
        raise FrontendNotFound("frontend name is invalid")
    return value


def frontend_revision(value: object) -> str:
    if not isinstance(value, str) or _REVISION_RE.fullmatch(value) is None:
        raise FrontendReleaseGone("frontend revision is invalid")
    return value


__all__ = [
    "CurrentSourceResolver",
    "FrontendAsset",
    "FrontendCurrentUnavailable",
    "FrontendIntegrityError",
    "FrontendManifest",
    "FrontendNotFound",
    "FrontendReleaseError",
    "FrontendReleaseGone",
    "FrontendRevisionChanged",
    "FrontendRuntimeError",
    "FrontendStorageError",
    "FrontendWorker",
    "LocatedFrontendManifest",
    "PackageFrontendState",
    "ResolvedFrontendRelease",
    "RetentionState",
]
