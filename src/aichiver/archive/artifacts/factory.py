from __future__ import annotations

from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.config import Settings, get_settings


def build_artifact_storage(settings: Settings | None = None) -> LocalArtifactStorage:
    settings = settings or get_settings()
    return LocalArtifactStorage(
        settings.local_artifact_root,
        packfile_max_bytes=settings.local_artifact_packfile_max_bytes,
    )
