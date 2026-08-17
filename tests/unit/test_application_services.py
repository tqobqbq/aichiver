from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from webarchiver.application.archive_capture import ArchiveCaptureRequest
from webarchiver.application.archive_service import ArchiveService


def test_archive_service_supports_explicit_dependency_injection() -> None:
    archive_capture = MagicMock()
    frontier_runner = MagicMock()

    service = ArchiveService(
        archive_capture=archive_capture,
        frontier_runner=frontier_runner,
    )

    assert service.archive_capture is archive_capture
    assert service.frontier_runner is frontier_runner


def test_application_archive_service_delegates_database_bootstrap() -> None:
    bootstrap_database_fn = MagicMock(return_value={"default_package_id": 0})
    db = MagicMock()
    storage = MagicMock()
    service = ArchiveService(artifact_storage_factory=lambda: storage)

    with patch(
        "webarchiver.application.archive_service.bootstrap_database",
        bootstrap_database_fn,
    ):
        result = service.bootstrap(db)

    bootstrap_database_fn.assert_called_once_with(db, storage=storage)
    assert result == {"default_package_id": 0}


def test_explicit_archive_capture_is_separate_from_package_execution() -> None:
    capture = MagicMock()
    capture.capture.return_value.as_dict.return_value = {
        "capture_kind": "get",
        "capture_id": 11,
        "artifact_id": 19,
    }
    db = MagicMock()
    service = ArchiveService(archive_capture=capture)
    execution_scope = SimpleNamespace(
        assert_active=MagicMock(),
        quarantine=MagicMock(),
    )

    result = service.capture_url(
        db,
        "https://example.com/article",
        execution_scope=execution_scope,
    )

    request = capture.capture.call_args.args[1]
    assert request == ArchiveCaptureRequest(url="https://example.com/article")
    assert capture.capture.call_args.kwargs == {
        "execution_scope": execution_scope,
    }
    assert result == {
        "url": "https://example.com/article",
        "capture_kind": "get",
        "capture_id": 11,
        "artifact_id": 19,
    }
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()
    assert not hasattr(service, "capture_url_with_script")
