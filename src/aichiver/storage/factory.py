from __future__ import annotations

from collections.abc import Callable
from threading import Lock

from aichiver.settings import get_settings
from aichiver.storage.artifacts import ArtifactByteStorage
from aichiver.storage.local_backend import LocalArtifactStorage


def build_artifact_storage() -> LocalArtifactStorage:
    settings = get_settings()
    return LocalArtifactStorage(
        settings.local_artifact_root,
        packfile_max_bytes=settings.local_artifact_packfile_max_bytes,
    )


class ArtifactStorageProvider:
    """Lazily own one byte-storage instance for an explicit lifecycle."""

    def __init__(self, builder: Callable[[], ArtifactByteStorage]) -> None:
        if not callable(builder):
            raise TypeError("artifact storage builder must be callable")
        self._builder = builder
        self._lock = Lock()
        self._storage: ArtifactByteStorage | None = None

    def get(self) -> ArtifactByteStorage:
        storage = self._storage
        if storage is not None:
            return storage
        with self._lock:
            storage = self._storage
            if storage is None:
                storage = self._builder()
                if not callable(getattr(storage, "put_bytes", None)) or not callable(
                    getattr(storage, "get_bytes", None)
                ):
                    raise TypeError("artifact storage builder returned an invalid value")
                self._storage = storage
            return storage
