from __future__ import annotations

from collections.abc import Callable

from sqlalchemy.orm import Session

from aichiver.db.bootstrap import ArtifactBootstrapStorage, bootstrap_database
from aichiver.storage.factory import build_artifact_storage


class DatabaseBootstrapService:
    """Initialize required database facts with the configured artifact store."""

    def __init__(
        self,
        *,
        artifact_storage_factory: Callable[[], ArtifactBootstrapStorage] = (
            build_artifact_storage
        ),
    ) -> None:
        if not callable(artifact_storage_factory):
            raise TypeError("artifact_storage_factory must be callable")
        self._artifact_storage_factory = artifact_storage_factory

    def bootstrap(self, db: Session) -> dict[str, int]:
        return bootstrap_database(
            db,
            storage=self._artifact_storage_factory(),
        )


__all__ = ["DatabaseBootstrapService"]
