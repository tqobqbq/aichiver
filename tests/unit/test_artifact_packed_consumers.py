from types import SimpleNamespace

from webarchiver.api.routes_archive import _content_hash_hex as archive_hash_hex
from webarchiver.application.capture_manifest import (
    _content_hash_hex as manifest_hash_hex,
)
from webarchiver.application.capture_revisit_profile import _artifact_payload_digest
from webarchiver.artifact_identity import artifact_content_key
from webarchiver.capture.persistence import _artifact, _artifact_is_complete
from webarchiver.db.models import Artifact
from webarchiver.site_ai.tool_queries_apex import (
    _content_hash_hex as apex_tool_hash_hex,
)
from webarchiver.site_ai.tool_queries_sql import (
    _content_hash_hex as sql_tool_hash_hex,
)


def test_packed_artifact_readers_expose_size_and_truncated_hash() -> None:
    payload = b"packed artifact"
    artifact = Artifact(
        id=7,
        file_id=3,
        offset=11,
        content_key=artifact_content_key(payload),
        is_deleted=False,
    )
    expected_hash = artifact.content_hash.hex()

    assert _artifact_is_complete(artifact) is True
    assert _artifact(artifact)["size_bytes"] == len(payload)
    assert _artifact(artifact)["content_hash"] == expected_hash
    assert _artifact_payload_digest(artifact) == (f"xxh3-128-trunc88:{expected_hash}")
    assert len(expected_hash) == 22
    assert archive_hash_hex(artifact.content_hash) == expected_hash
    assert manifest_hash_hex(artifact.content_hash) == expected_hash
    assert apex_tool_hash_hex(artifact.content_hash) == expected_hash
    assert sql_tool_hash_hex(artifact.content_hash) == expected_hash


def test_capture_persistence_rejects_missing_content_key() -> None:
    artifact = SimpleNamespace(
        id=7,
        file_id=3,
        offset=11,
        content_key=None,
    )

    assert _artifact_is_complete(artifact) is False
