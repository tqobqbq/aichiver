from __future__ import annotations

from typing import Protocol

from sqlalchemy import text
from sqlalchemy.orm import Session

from webarchiver.artifact_identity import (
    artifact_advisory_lock_key,
    artifact_content_key,
)
from webarchiver.artifact_locator import EMPTY_ARTIFACT_FILE_ID, EMPTY_ARTIFACT_ID
from webarchiver.db.concurrency import add_or_get_on_conflict
from webarchiver.db.models import Artifact, ArtifactFile, SiteAiPackage


DEFAULT_SITE_AI_PACKAGE_ID = 0
EMPTY_ARTIFACT_PACKFILE_WRITTEN_BYTES = 1
_EMPTY_ARTIFACT_CONTENT_KEY = artifact_content_key(b"")


class ArtifactBootstrapStorage(Protocol):
    def initialize_empty_artifact_packfile(
        self,
        *,
        committed_written_bytes: int | None,
    ) -> str: ...

    def verify_empty_artifact_packfile(
        self,
        *,
        committed_written_bytes: int,
    ) -> str: ...


def ensure_default_site_ai_package(db: Session) -> SiteAiPackage:
    """Create the immutable default routing identity, or verify it is healthy."""

    def lookup() -> SiteAiPackage | None:
        identity_key = db.identity_key(
            SiteAiPackage,
            DEFAULT_SITE_AI_PACKAGE_ID,
        )
        cached = db.identity_map.get(identity_key)
        row = db.get(
            SiteAiPackage,
            DEFAULT_SITE_AI_PACKAGE_ID,
            populate_existing=True,
        )
        if row is None and cached is not None and cached in db:
            # A forced miss means another transaction removed the row.  Detach
            # the obsolete identity before the seed path inserts its replacement.
            db.expunge(cached)
        return row

    row = lookup()
    if row is None:
        row = add_or_get_on_conflict(
            db,
            SiteAiPackage(id=DEFAULT_SITE_AI_PACKAGE_ID, is_active=True),
            lookup,
        )
    if row.is_active is not True:
        raise RuntimeError("default site AI package 0 must exist with status active")
    return row


def ensure_empty_artifact(
    db: Session,
    *,
    storage: ArtifactBootstrapStorage,
) -> tuple[ArtifactFile, Artifact]:
    """Create or verify the filesystem/metadata sentinel for empty content.

    The advisory transaction lock serializes bootstrap with the ordinary
    content-addressed writer for ``b""``.  Filesystem durability is established
    before either metadata row can commit.  A retry may finish an uncommitted
    zero-length ``O_EXCL`` file, but committed metadata makes the filesystem
    path verification-only.
    """

    db.execute(
        text("SELECT pg_advisory_xact_lock(:lock_key)"),
        {"lock_key": artifact_advisory_lock_key(_EMPTY_ARTIFACT_CONTENT_KEY)},
    )
    artifact_file, artifact = _load_empty_artifact_metadata(db)
    if (artifact_file is None) is not (artifact is None):
        raise RuntimeError(
            "empty Artifact bootstrap metadata must contain both id-0 rows"
        )

    metadata_exists = artifact_file is not None
    if metadata_exists:
        assert artifact_file is not None and artifact is not None
        _validate_empty_artifact_metadata(artifact_file, artifact)
        storage.verify_empty_artifact_packfile(
            committed_written_bytes=int(artifact_file.written_bytes)
        )
    else:
        storage.initialize_empty_artifact_packfile(committed_written_bytes=None)
        artifact_file = ArtifactFile(
            id=EMPTY_ARTIFACT_FILE_ID,
            written_bytes=EMPTY_ARTIFACT_PACKFILE_WRITTEN_BYTES,
        )
        artifact = Artifact(
            id=EMPTY_ARTIFACT_ID,
            content_key=_EMPTY_ARTIFACT_CONTENT_KEY,
        )
        db.add_all((artifact_file, artifact))
    assert artifact_file is not None and artifact is not None
    return artifact_file, artifact


def require_empty_artifact(
    db: Session,
    *,
    storage: ArtifactBootstrapStorage,
) -> tuple[ArtifactFile, Artifact]:
    """Read-only proof that both empty-Artifact metadata and bytes are ready."""

    artifact_file, artifact = _load_empty_artifact_metadata(db)
    if artifact_file is None or artifact is None:
        raise RuntimeError(
            "empty Artifact bootstrap has not been completed"
        )
    _validate_empty_artifact_metadata(artifact_file, artifact)
    storage.verify_empty_artifact_packfile(
        committed_written_bytes=int(artifact_file.written_bytes)
    )
    return artifact_file, artifact


def _load_empty_artifact_metadata(
    db: Session,
) -> tuple[ArtifactFile | None, Artifact | None]:
    """Read current database truth, bypassing a long-lived identity snapshot."""

    return (
        db.get(
            ArtifactFile,
            EMPTY_ARTIFACT_FILE_ID,
            populate_existing=True,
        ),
        db.get(
            Artifact,
            EMPTY_ARTIFACT_ID,
            populate_existing=True,
        ),
    )


def _validate_empty_artifact_metadata(
    artifact_file: ArtifactFile,
    artifact: Artifact,
) -> None:
    written_bytes = artifact_file.written_bytes
    if (
        isinstance(written_bytes, bool)
        or not isinstance(written_bytes, int)
        or written_bytes < EMPTY_ARTIFACT_PACKFILE_WRITTEN_BYTES
    ):
        raise RuntimeError("ArtifactFile 0 must have written_bytes >= 1")
    if artifact.content_key != _EMPTY_ARTIFACT_CONTENT_KEY:
        raise RuntimeError(
            "Artifact 0 must be the canonical empty-content identity"
        )


def bootstrap_database(
    db: Session,
    *,
    storage: ArtifactBootstrapStorage,
) -> dict[str, int]:
    """Durably initialize storage, then atomically seed required database rows."""

    try:
        artifact_file, empty_artifact = ensure_empty_artifact(db, storage=storage)
        default_package = ensure_default_site_ai_package(db)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {
        "default_package_id": int(default_package.id),
        "empty_artifact_file_id": int(artifact_file.id),
        "empty_artifact_id": int(empty_artifact.id),
    }


__all__ = [
    "DEFAULT_SITE_AI_PACKAGE_ID",
    "EMPTY_ARTIFACT_ID",
    "ArtifactBootstrapStorage",
    "bootstrap_database",
    "ensure_default_site_ai_package",
    "ensure_empty_artifact",
    "require_empty_artifact",
]
