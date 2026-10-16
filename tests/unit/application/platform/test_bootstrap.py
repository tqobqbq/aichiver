from unittest.mock import patch

from aichiver.archive.artifacts.factory import build_artifact_storage


def test_build_artifact_storage_uses_configured_local_root(tmp_path) -> None:
    configured_root = tmp_path / "artifacts"
    settings = type(
        "Settings",
        (),
        {
            "local_artifact_root": str(configured_root),
            "local_artifact_packfile_max_bytes": 4096,
        },
    )()

    with patch("aichiver.archive.artifacts.factory.get_settings", return_value=settings):
        storage = build_artifact_storage()

    assert storage.root == configured_root
    assert storage.packfile_max_bytes == 4096
