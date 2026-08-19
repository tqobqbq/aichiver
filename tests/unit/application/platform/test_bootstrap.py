from unittest.mock import MagicMock, patch

from aichiver.application.platform.bootstrap import DatabaseBootstrapService
from aichiver.storage.factory import build_artifact_storage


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

    with patch("aichiver.storage.factory.get_settings", return_value=settings):
        storage = build_artifact_storage()

    assert storage.root == configured_root
    assert storage.packfile_max_bytes == 4096


def test_bootstrap_service_delegates_to_database_initializer() -> None:
    db = MagicMock()
    bootstrap_database_fn = MagicMock(return_value={"default_package_id": 0})
    storage = MagicMock()

    service = DatabaseBootstrapService(
        artifact_storage_factory=lambda: storage,
    )
    with patch(
        "aichiver.application.platform.bootstrap.bootstrap_database",
        bootstrap_database_fn,
    ):
        result = service.bootstrap(db)

    bootstrap_database_fn.assert_called_once_with(db, storage=storage)
    assert result == {"default_package_id": 0}
