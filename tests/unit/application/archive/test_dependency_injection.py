from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from aichiver.application.archive.capture import ArchiveCaptureRequest
from aichiver.application.archive.service import ArchiveService


def test_archive_service_supports_explicit_dependency_injection() -> None:
    archive_capture = MagicMock()
    archive_capture.__bool__.return_value = False

    service = ArchiveService(archive_capture=archive_capture)

    assert service.archive_capture is archive_capture
    assert not hasattr(service, "bootstrap")
    assert not hasattr(service, "render_capture")
    assert not hasattr(service, "run_next_frontier")
    assert not hasattr(service, "frontier_runner")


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
