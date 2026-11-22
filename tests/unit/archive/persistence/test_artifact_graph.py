from aichiver.artifact_identity import artifact_content_key
from aichiver.artifact_locator import pack_artifact_id
from aichiver.archive.persistence.graph import artifact_is_complete
from aichiver.db.models import Artifact, ArtifactFile


def _is_complete(artifact: Artifact | None, artifact_file: ArtifactFile) -> bool:
    return artifact_is_complete(
        artifact,
        written_bytes=artifact_file.written_bytes,
    )


def test_empty_artifact_zero_is_complete_in_file_zero_reserved_byte() -> None:
    artifact = Artifact(id=0, content_key=artifact_content_key(b""))
    artifact_file = ArtifactFile(id=0, written_bytes=1)

    assert artifact.file_id == 0
    assert artifact.offset == 0
    assert artifact.size_bytes == 0
    assert _is_complete(artifact, artifact_file) is True


def test_capture_persistence_rejects_missing_artifact() -> None:
    assert _is_complete(None, ArtifactFile(id=3, written_bytes=100)) is False


def test_capture_persistence_rejects_artifact_beyond_written_pack_range() -> None:
    payload = b"packed artifact"
    artifact = Artifact(
        id=pack_artifact_id(3, 11),
        content_key=artifact_content_key(payload),
    )

    assert (
        _is_complete(artifact, ArtifactFile(id=3, written_bytes=11 + len(payload) - 1))
        is False
    )


def test_capture_persistence_accepts_artifact_at_written_pack_boundary() -> None:
    payload = b"packed artifact"
    artifact = Artifact(
        id=pack_artifact_id(3, 11),
        content_key=artifact_content_key(payload),
    )

    assert _is_complete(artifact, ArtifactFile(id=3, written_bytes=11 + len(payload))) is True


def test_capture_persistence_rejects_missing_packfile() -> None:
    artifact = Artifact(id=0, content_key=artifact_content_key(b""))
    assert artifact_is_complete(artifact, written_bytes=None) is False
