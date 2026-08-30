"""Request-scoped frontend operation facade."""

from __future__ import annotations

from uuid import uuid4

from sqlalchemy.orm import Session
from site_package_sdk import FrontendActionRequest, FrontendActionResult

from aichiver.site_ai.runtime.frontend.models import (
    CurrentSourceResolver,
    FrontendAsset,
    FrontendCurrentUnavailable,
    FrontendIntegrityError,
    FrontendManifest,
    FrontendNotFound,
    FrontendReleaseGone,
    FrontendRevisionChanged,
    FrontendRuntimeError,
    FrontendWorker,
    ResolvedFrontendRelease,
)
from aichiver.site_ai.runtime.frontend.repository import FrontendReleaseRepository
from aichiver.site_ai.runtime.frontend.resolver import (
    FrontendCurrentnessResolver,
    resolve_deployment_frontend,
)
from aichiver.site_ai.runtime.frontend.storage import FrontendReleaseStorage
from aichiver.site_ai.runtime.protocol.codec import (
    decode_operation_result,
    encode_operation_envelope,
)
from aichiver.site_ai.runtime.protocol.contracts import (
    OperationCodecError,
    OperationKind,
)
from aichiver.site_ai.runtime.protocol.operations import OperationEnvelope
from aichiver.site_ai.runtime.worker import (
    TrustedPackageWorker,
    WorkerCrashed,
    WorkerExecutionError,
    WorkerProtocolError,
    WorkerTimedOut,
)


class FrontendActionError(FrontendRuntimeError):
    pass


class FrontendLookupError(FrontendRuntimeError):
    pass


class FrontendNotFoundError(FrontendLookupError):
    pass


class FrontendReleaseGoneError(FrontendLookupError):
    pass


class FrontendRevisionChangedError(FrontendLookupError):
    pass


class FrontendUnavailableError(FrontendLookupError):
    pass


class FrontendAssetNotFoundError(FrontendLookupError):
    pass


class FrontendActionFailed(FrontendActionError):
    pass


class FrontendActionOutcomeIndeterminate(FrontendActionError):
    pass


_ACTION_CURRENTNESS_ERRORS: dict[str, type[FrontendLookupError]] = {
    "FrontendRevisionChanged": FrontendRevisionChangedError,
    "FrontendReleaseGone": FrontendReleaseGoneError,
    "FrontendCurrentUnavailable": FrontendUnavailableError,
    "FrontendIntegrityError": FrontendUnavailableError,
}


def _translate_frontend_lookup_error(exc: FrontendRuntimeError) -> FrontendLookupError:
    if isinstance(exc, FrontendRevisionChanged):
        return FrontendRevisionChangedError(str(exc))
    if isinstance(exc, FrontendReleaseGone):
        return FrontendReleaseGoneError(str(exc))
    if isinstance(exc, FrontendNotFound):
        return FrontendNotFoundError(str(exc))
    if isinstance(exc, FrontendCurrentUnavailable):
        return FrontendUnavailableError(str(exc))
    return FrontendUnavailableError(str(exc))


class FrontendRuntime:
    """Request-scoped facade over currentness, storage, and trusted action work."""

    def __init__(
        self,
        *,
        releases: CurrentSourceResolver,
        storage: FrontendReleaseStorage,
        repository: FrontendReleaseRepository | None = None,
        worker: FrontendWorker | None = None,
        resolver_attempts: int = 3,
    ) -> None:
        if not callable(getattr(releases, "resolve", None)):
            raise TypeError(
                "releases must define resolve(package_id, current_commit_oid)"
            )
        if type(storage) is not FrontendReleaseStorage:
            raise TypeError("storage must be FrontendReleaseStorage")
        self.releases = releases
        self.storage = storage
        self.repository = repository or FrontendReleaseRepository()
        self.worker = worker or TrustedPackageWorker()
        self.resolver_attempts = resolver_attempts
        self.deployment_frontend = resolve_deployment_frontend(releases)

    def resolver(self, session: Session) -> FrontendCurrentnessResolver:
        return FrontendCurrentnessResolver(
            session,
            self.releases,
            self.repository,
            attempts=self.resolver_attempts,
            deployment_frontend=self.deployment_frontend,
        )

    def resolve_current(
        self,
        session: Session,
        name: str,
    ) -> ResolvedFrontendRelease:
        try:
            resolved = self.resolver(session).current(name)
            self._materialize_deployment(resolved.manifest)
            return resolved
        except FrontendRuntimeError as exc:
            raise _translate_frontend_lookup_error(exc) from exc

    def resolve_static(
        self,
        session: Session,
        name: str,
        package_revision: str,
    ) -> FrontendManifest:
        try:
            manifest = self.resolver(session).static(name, package_revision)
            self._materialize_deployment(manifest)
            return manifest
        except FrontendRuntimeError as exc:
            raise _translate_frontend_lookup_error(exc) from exc

    def resolve_action(
        self,
        session: Session,
        name: str,
        package_revision: str,
    ) -> FrontendManifest:
        try:
            return self.resolver(session).action(name, package_revision)
        except FrontendRuntimeError as exc:
            raise _translate_frontend_lookup_error(exc) from exc

    def read_asset(self, manifest: FrontendManifest, asset_path: str) -> FrontendAsset:
        try:
            return self.storage.read(manifest, asset_path)
        except FileNotFoundError as exc:
            raise FrontendAssetNotFoundError(str(exc)) from exc
        except FrontendRuntimeError as exc:
            raise _translate_frontend_lookup_error(exc) from exc

    def _materialize_deployment(self, manifest: FrontendManifest) -> None:
        if manifest.package_id != 0:
            return
        deployment = self.deployment_frontend
        if (
            deployment is None
            or deployment.manifest.identity != manifest.identity
            or manifest.registration is None
        ):
            raise FrontendIntegrityError(
                "application deployment frontend identity changed"
            )
        self.storage.materialize(
            package_id=manifest.package_id,
            source_root=deployment.source.source,
            registration=manifest.registration,
            package_revision=manifest.package_revision,
        )

    def run_action(
        self,
        manifest: FrontendManifest,
        request: FrontendActionRequest,
    ) -> FrontendActionResult:
        try:
            operation = manifest.action_operation(request)
            envelope = encode_operation_envelope(
                OperationEnvelope(operation, trace_id=uuid4().hex)
            )
            raw_result = self.worker.execute(envelope)
            result = decode_operation_result(
                raw_result,
                expected_operation=OperationKind.FRONTEND_ACTION,
            )
            if type(result) is not FrontendActionResult:
                raise TypeError("frontend worker returned the wrong result type")
            return result
        except WorkerExecutionError as exc:
            currentness_error = _ACTION_CURRENTNESS_ERRORS.get(exc.error_kind)
            if currentness_error is not None:
                raise currentness_error(exc.worker_message) from exc
            if exc.error_kind == "FrontendActionOutcomeIndeterminate":
                raise FrontendActionOutcomeIndeterminate(
                    exc.worker_message
                ) from exc
            raise FrontendActionFailed(exc.worker_message) from exc
        except (
            WorkerCrashed,
            WorkerTimedOut,
            WorkerProtocolError,
            OperationCodecError,
        ) as exc:
            raise FrontendActionOutcomeIndeterminate(str(exc)) from exc
        except FrontendRuntimeError as exc:
            raise _translate_frontend_lookup_error(exc) from exc
        except Exception as exc:
            raise FrontendActionOutcomeIndeterminate(str(exc)) from exc


__all__ = [
    "FrontendActionError",
    "FrontendActionFailed",
    "FrontendActionOutcomeIndeterminate",
    "FrontendAssetNotFoundError",
    "FrontendLookupError",
    "FrontendNotFoundError",
    "FrontendReleaseGoneError",
    "FrontendRevisionChangedError",
    "FrontendRuntime",
    "FrontendUnavailableError",
    "FrontendWorker",
]
