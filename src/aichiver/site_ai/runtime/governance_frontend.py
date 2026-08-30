"""Frontend preparation performed before an activation root transaction."""

from __future__ import annotations

from aichiver.site_ai.package.contract import parse_package_contract
from aichiver.site_ai.runtime.frontend import (
    FrontendIntegrityError,
    FrontendManifest,
    FrontendReleaseStorage,
    FrontendStorageError,
)
from aichiver.site_ai.runtime.protocol.operations import ActivationPrepareOperation
from aichiver.site_ai.extensions.frontend import frontend_revision_token
from aichiver.site_ai.source.exports import CommitExportStore


def activation_frontend_manifest(
    operation: ActivationPrepareOperation,
) -> FrontendManifest:
    if type(operation) is not ActivationPrepareOperation:
        raise TypeError("operation must be ActivationPrepareOperation")
    registration = operation.frontend_registration
    return FrontendManifest(
        package_id=operation.package_id,
        package_revision=frontend_revision_token(
            package_id=operation.package_id,
            source_revision=operation.candidate_commit_oid,
            registration=registration,
        ),
        source_revision=operation.candidate_commit_oid,
        registered_name=(None if registration is None else registration.name),
        static_root=(None if registration is None else registration.static_root),
    )


def prepare_activation_frontend(
    *,
    exports: CommitExportStore,
    storage: FrontendReleaseStorage,
    operation: ActivationPrepareOperation,
) -> FrontendManifest:
    """Validate the commit manifest and materialize browser bytes before dispatch."""

    if not isinstance(exports, CommitExportStore):
        raise TypeError("exports must be CommitExportStore")
    if not isinstance(storage, FrontendReleaseStorage):
        raise TypeError("storage must be FrontendReleaseStorage")
    release = exports.locate(
        package_id=operation.package_id,
        commit_oid=operation.candidate_commit_oid,
    )
    contract = parse_package_contract(release.source)
    if contract.frontend_registration != operation.frontend_registration:
        raise FrontendIntegrityError(
            "activation frontend registration differs from its candidate commit"
        )
    manifest = activation_frontend_manifest(operation)
    if manifest.registration is not None:
        storage.materialize(
            package_id=manifest.package_id,
            source_root=release.source,
            registration=manifest.registration,
            package_revision=manifest.package_revision,
        )
    require_prepared_frontend(storage, manifest)
    return manifest


def require_prepared_frontend(
    storage: FrontendReleaseStorage,
    manifest: FrontendManifest,
) -> None:
    if type(manifest) is not FrontendManifest:
        raise TypeError("manifest must be FrontendManifest")
    if manifest.is_tombstone:
        return
    try:
        storage.locate(
            manifest.package_id,
            manifest.package_revision,
        )
    except FrontendStorageError as exc:
        raise FrontendIntegrityError(
            "activation frontend browser release was not prepared"
        ) from exc


__all__ = [
    "activation_frontend_manifest",
    "prepare_activation_frontend",
    "require_prepared_frontend",
]
