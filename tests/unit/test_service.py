from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.orm import Session

from webarchiver.application.archive_capture import ArchiveCaptureRequest
from webarchiver.application.archive_service import ArchiveService
from webarchiver.capture.base import CaptureResult
from webarchiver.storage.factory import build_artifact_storage


def _capture_service(payload: dict[str, object]) -> MagicMock:
    service = MagicMock()
    service.capture.return_value.as_dict.return_value = payload
    return service


def _execution_fence() -> SimpleNamespace:
    return SimpleNamespace(
        assert_active=MagicMock(),
        quarantine=MagicMock(),
    )


def test_archive_service_builds_current_dependencies() -> None:
    service = ArchiveService()

    assert service.archive_capture is not None
    assert service.frontier_runner is None


def test_archive_capture_fails_before_transport_when_execution_fence_is_lost() -> None:
    from webarchiver.application.archive_capture import ArchiveCaptureService

    failure = ConnectionError("execution fence lost")
    execution_scope = SimpleNamespace(
        assert_active=MagicMock(side_effect=failure),
        quarantine=MagicMock(),
    )
    transport = MagicMock()
    service = ArchiveCaptureService(transport=transport)

    with pytest.raises(ConnectionError, match="execution fence lost"):
        service.capture(
            MagicMock(spec=Session),
            ArchiveCaptureRequest(url="https://example.com"),
            execution_scope=execution_scope,
        )

    execution_scope.quarantine.assert_called_once_with(failure)
    transport.assert_not_called()


def test_archive_capture_revalidates_mutated_http_status_before_persistence() -> None:
    from webarchiver.application.archive_capture import ArchiveCaptureService

    response = CaptureResult(
        request_url="https://example.com",
        final_url="https://example.com",
        status_code=200,
    )
    response.status_code = 32_768
    service = ArchiveCaptureService(transport=lambda *_args: response)

    with pytest.raises(ValueError, match="HTTP status"):
        service.capture(
            MagicMock(spec=Session),
            ArchiveCaptureRequest(url="https://example.com"),
            execution_scope=_execution_fence(),
        )


def test_capture_url_archives_get_and_commits() -> None:
    db = MagicMock()
    archive_capture = _capture_service(
        {
            "capture_kind": "get",
            "capture_id": 12,
            "url_id": 4,
            "artifact_id": 9,
        }
    )
    service = ArchiveService(archive_capture=archive_capture)
    execution_scope = _execution_fence()

    result = service.capture_url(
        db,
        url="https://example.com/page",
        execution_scope=execution_scope,
    )

    archive_capture.capture.assert_called_once_with(
        db,
        ArchiveCaptureRequest(url="https://example.com/page"),
        execution_scope=execution_scope,
    )
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()
    assert result == {
        "url": "https://example.com/page",
        "capture_kind": "get",
        "capture_id": 12,
        "url_id": 4,
        "artifact_id": 9,
    }


def test_capture_url_builds_post_request_from_text_body() -> None:
    db = MagicMock()
    archive_capture = _capture_service({"capture_kind": "post", "capture_id": 3})
    service = ArchiveService(archive_capture=archive_capture)
    execution_scope = _execution_fence()

    service.capture_url(
        db,
        url="https://example.com/search",
        request_body="q=archive",
        request_content_type="application/x-www-form-urlencoded",
        execution_scope=execution_scope,
    )

    archive_capture.capture.assert_called_once_with(
        db,
        ArchiveCaptureRequest(
            url="https://example.com/search",
            method="post",
            body=b"q=archive",
            content_type="application/x-www-form-urlencoded",
        ),
        execution_scope=execution_scope,
    )


def test_capture_url_accepts_bytes_like_body() -> None:
    db = MagicMock()
    archive_capture = _capture_service({"capture_kind": "post", "capture_id": 3})
    service = ArchiveService(archive_capture=archive_capture)

    service.capture_url(
        db,
        url="https://example.com/upload",
        request_method="post",
        request_body=memoryview(b"payload"),
        execution_scope=_execution_fence(),
    )

    request = archive_capture.capture.call_args.args[1]
    assert request.body == b"payload"
    assert request.content_type == "application/octet-stream"


def test_capture_url_rolls_back_archive_failure() -> None:
    db = MagicMock()
    archive_capture = MagicMock()
    archive_capture.capture.side_effect = RuntimeError("archive unavailable")
    service = ArchiveService(archive_capture=archive_capture)

    with pytest.raises(RuntimeError, match="archive unavailable"):
        service.capture_url(
            db,
            url="https://example.com",
            execution_scope=_execution_fence(),
        )

    db.rollback.assert_called_once_with()
    db.commit.assert_not_called()


def test_capture_url_rejects_non_bytes_non_text_body() -> None:
    service = ArchiveService(archive_capture=MagicMock())

    with pytest.raises(TypeError, match="bytes or text"):
        service.capture_url(
            MagicMock(),
            url="https://example.com",
            request_body={"q": 1},
            execution_scope=_execution_fence(),
        )


def test_capture_url_sets_selected_proxy_context() -> None:
    db = MagicMock()
    archive_capture = _capture_service({"capture_kind": "get", "capture_id": 12})
    service = ArchiveService(archive_capture=archive_capture)

    with patch("webarchiver.application.archive_service.use_capture_proxy") as proxy_context:
        result = service.capture_url(
            db,
            url="https://example.com",
            proxy_url="http://proxy.local:8080",
            execution_scope=_execution_fence(),
        )

    proxy_context.assert_called_once_with("http://proxy.local:8080")
    assert result["capture_id"] == 12


def test_render_capture_reads_explicit_archive_bytes() -> None:
    db = MagicMock()
    capture = SimpleNamespace(artifact_id=9, is_deleted=False)
    artifact = SimpleNamespace(storage_path="artifact-pack://1/0/20", is_deleted=False)
    db.get.side_effect = (capture, artifact)
    storage = MagicMock()
    storage.get_bytes.return_value = b"<html>capture</html>"

    with patch(
        "webarchiver.application.archive_service.build_artifact_storage",
        return_value=storage,
    ):
        result = ArchiveService().render_capture(
            db,
            capture_kind="get",
            capture_id=3,
        )

    assert result == "<html>capture</html>"
    storage.get_bytes.assert_called_once_with("artifact-pack://1/0/20")


def test_render_capture_rejects_unknown_kind_without_querying() -> None:
    db = MagicMock()

    with pytest.raises(ValueError, match="capture_kind must be get or post"):
        ArchiveService().render_capture(db, capture_kind="put", capture_id=3)

    db.get.assert_not_called()


def test_render_capture_fails_closed_when_capture_is_missing() -> None:
    db = MagicMock()
    db.get.return_value = None

    with pytest.raises(LookupError, match="archive capture not found"):
        ArchiveService().render_capture(db, capture_kind="post", capture_id=3)


def test_run_next_frontier_forwards_only_requested_runtime_fields() -> None:
    db = MagicMock()
    frontier_runner = MagicMock()
    frontier_runner.run_next.return_value = {"status": "captured"}
    service = ArchiveService(frontier_runner=frontier_runner)

    result = service.run_next_frontier(
        db,
        proxy_url="http://proxy.local:8080",
        discover=False,
        exclude_url_ids={3, 7},
    )

    assert result == {"status": "captured"}
    frontier_runner.run_next.assert_called_once_with(
        db,
        discover=False,
        exclude_url_ids={3, 7},
    )


def test_run_next_frontier_default_call_has_no_optional_kwargs() -> None:
    db = MagicMock()
    frontier_runner = MagicMock()
    service = ArchiveService(frontier_runner=frontier_runner)

    service.run_next_frontier(db)

    frontier_runner.run_next.assert_called_once_with(db)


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

    with patch("webarchiver.storage.factory.get_settings", return_value=settings):
        storage = build_artifact_storage()

    assert storage.root == configured_root
    assert storage.packfile_max_bytes == 4096


def test_bootstrap_delegates_to_database_initializer() -> None:
    db = MagicMock()
    bootstrap_database_fn = MagicMock(return_value={"default_package_id": 0})

    service = ArchiveService()
    with patch(
        "webarchiver.application.archive_service.bootstrap_database",
        bootstrap_database_fn,
    ):
        result = service.bootstrap(db)

    bootstrap_database_fn.assert_called_once_with(db)
    assert result == {"default_package_id": 0}
