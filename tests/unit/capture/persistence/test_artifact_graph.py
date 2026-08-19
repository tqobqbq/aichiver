from types import SimpleNamespace

from aichiver.artifact_identity import artifact_content_key
from aichiver.artifact_locator import pack_artifact_id
from aichiver.capture.persistence.graph import _artifact_is_complete
from aichiver.db.models import Artifact, ArtifactFile


def test_empty_artifact_zero_is_complete_in_file_zero_reserved_byte() -> None:
    artifact = Artifact(id=0, content_key=artifact_content_key(b""))
    artifact_file = ArtifactFile(id=0, written_bytes=1)

    assert artifact.file_id == 0
    assert artifact.offset == 0
    assert artifact.size_bytes == 0
    assert artifact.storage_path == "artifact-pack://0/0/0"
    assert _artifact_is_complete(artifact, artifact_file) is True


def test_capture_persistence_rejects_missing_content_key() -> None:
    artifact = SimpleNamespace(
        id=7,
        file_id=3,
        offset=11,
        content_key=None,
    )
    artifact_file = SimpleNamespace(id=3, written_bytes=100)

    assert _artifact_is_complete(artifact, artifact_file) is False


def test_capture_persistence_rejects_artifact_beyond_written_pack_range() -> None:
    payload = b"packed artifact"
    artifact = Artifact(
        id=pack_artifact_id(3, 11),
        content_key=artifact_content_key(payload),
    )

    assert (
        _artifact_is_complete(
            artifact,
            ArtifactFile(id=3, written_bytes=11 + len(payload) - 1),
        )
        is False
    )
    assert (
        _artifact_is_complete(
            artifact,
            ArtifactFile(id=4, written_bytes=100),
        )
        is False
    )
