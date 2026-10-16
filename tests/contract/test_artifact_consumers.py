from aichiver.artifact_identity import artifact_content_hash_hex, artifact_content_key
from aichiver.artifact_locator import pack_artifact_id, unpack_artifact_id
from aichiver.archive.persistence.graph import artifact_is_complete
from aichiver.db.models import Artifact, ArtifactFile


def test_packed_artifact_readers_expose_one_wire_identity() -> None:
    payload = b"packed artifact"
    artifact = Artifact(
        id=pack_artifact_id(3, 11),
        content_key=artifact_content_key(payload),
    )
    artifact_file = ArtifactFile(id=3, written_bytes=11 + len(payload))
    expected_hash = artifact.content_hash.hex()

    assert artifact_is_complete(
        artifact,
        artifact_file_id=artifact_file.id,
        written_bytes=artifact_file.written_bytes,
    ) is True
    assert unpack_artifact_id(artifact.id) == (artifact.file_id, artifact.offset)
    assert (artifact.file_id, artifact.offset) == (3, 11)
    assert artifact.size_bytes == len(payload)
    assert len(expected_hash) == 22
    assert artifact_content_hash_hex(artifact.content_hash) == expected_hash
