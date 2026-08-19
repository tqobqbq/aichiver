from __future__ import annotations

from aichiver.settings import get_settings
from aichiver.storage.local_backend import LocalArtifactStorage


def build_artifact_storage() -> LocalArtifactStorage:
    settings = get_settings()
    return LocalArtifactStorage(
        settings.local_artifact_root,
        packfile_max_bytes=settings.local_artifact_packfile_max_bytes,
    )
