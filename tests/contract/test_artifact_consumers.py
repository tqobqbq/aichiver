from aichiver.artifact_identity import artifact_content_hash_hex, artifact_content_key
from aichiver.artifact_locator import pack_artifact_id
from aichiver.capture.persistence.graph import _artifact_is_complete
from aichiver.capture.persistence.serialization import _artifact
from aichiver.db.models import Artifact, ArtifactFile


def test_packed_artifact_readers_expose_one_wire_identity() -> None:
    payload = b"packed artifact"
    artifact = Artifact(
        id=pack_artifact_id(3, 11),
        content_key=artifact_content_key(payload),
    )
    artifact_file = ArtifactFile(id=3, written_bytes=11 + len(payload))
    expected_hash = artifact.content_hash.hex()

    assert _artifact_is_complete(artifact, artifact_file) is True
    assert _artifact(artifact, artifact_file)["size_bytes"] == len(payload)
    assert _artifact(artifact, artifact_file)["content_hash"] == expected_hash
    assert len(expected_hash) == 22
    assert artifact_content_hash_hex(artifact.content_hash) == expected_hash
