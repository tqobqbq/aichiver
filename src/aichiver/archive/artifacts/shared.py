from __future__ import annotations

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.artifact_identity import artifact_advisory_lock_key, artifact_content_key
from aichiver.db.concurrency import add_or_get_on_conflict
from aichiver.db.models import Artifact


def store_artifact(
    db: Session, data: bytes, *, storage: LocalArtifactStorage,
    content_key: UUID | None = None,
) -> Artifact:
    """Return the content-addressed Artifact for ``data``, appending it once."""

    if content_key is None:
        content_key = artifact_content_key(data)

    def lookup() -> Artifact | None:
        return db.query(Artifact).filter(Artifact.content_key == content_key).one_or_none()

    existing = lookup()
    if existing is not None:
        return existing
    # Existing artifacts are immutable; only allocation needs serialization.
    db.execute(
        text("SELECT pg_advisory_xact_lock(:lock_key)"),
        {"lock_key": artifact_advisory_lock_key(content_key)},
    )
    existing = lookup()
    if existing is not None:
        return existing
    candidate = Artifact(id=storage.put_bytes(data, db=db), content_key=content_key)
    return add_or_get_on_conflict(db, candidate, lookup)
