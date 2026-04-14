from __future__ import annotations

from webarchiver.settings import get_settings
from webarchiver.storage.local_backend import LocalArtifactStorage
from webarchiver.storage.s3_backend import S3ArtifactStorage


def build_artifact_storage():
    settings = get_settings()
    if settings.s3_access_key_id or settings.s3_endpoint_url:
        return S3ArtifactStorage()
    return LocalArtifactStorage(settings.local_artifact_root)
