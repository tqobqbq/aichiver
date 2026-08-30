from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.orm import Session

from aichiver.application.archive.capture import (
    ArchiveCaptureRequest,
    ArchiveCaptureService,
    _fetch_archive_response,
)
from aichiver.application.archive.service import ArchiveService
from aichiver.capture.base import CaptureResult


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


def test_archive_service_closes_capture_owner_once() -> None:
    archive_capture = MagicMock(spec=ArchiveCaptureService)
    service = ArchiveService(archive_capture=archive_capture)

    service.close()
    service.close()

    archive_capture.close.assert_called_once_with()
    with pytest.raises(RuntimeError, match="closed"):
        service.capture_url(
            MagicMock(spec=Session),
            "https://example.com",
            execution_scope=_execution_fence(),
        )
    archive_capture.capture.assert_not_called()


def test_archive_capture_service_owns_and_closes_transport_pool_once() -> None:
    with patch(
        "aichiver.application.archive.capture.CaptureTransportPool"
    ) as pool_type:
        service = ArchiveCaptureService()

    service.close()
    service.close()

    pool_type.assert_called_once_with()
    pool_type.return_value.close.assert_called_once_with()


def test_archive_capture_fails_before_transport_when_execution_fence_is_lost() -> None:
    from aichiver.application.archive.capture import ArchiveCaptureService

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
    from aichiver.application.archive.capture import ArchiveCaptureService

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


def test_archive_transport_uses_selected_proxy_url() -> None:
    response = CaptureResult(
        request_url="https://example.com/archive",
        final_url="https://example.com/archive",
        status_code=200,
        metadata={"source": "http"},
    )
    throttle = SimpleNamespace(
        reserve=MagicMock(return_value=SimpleNamespace(allowed=True))
    )
    with (
        patch(
            "aichiver.application.archive.capture.apex_throttle",
            return_value=throttle,
        ),
        patch(
            "aichiver.application.archive.capture.current_capture_proxy",
            return_value="http://proxy.local:8080",
        ),
        patch(
            "aichiver.application.archive.capture.request_url",
            return_value=response,
        ) as request,
    ):
        transport_pool = MagicMock()
        observed = _fetch_archive_response(
            ArchiveCaptureRequest(url="https://example.com/archive"),
            _execution_fence(),
            transport_pool=transport_pool,
        )

    assert observed.metadata == {"source": "http"}
    assert request.call_args.kwargs["pin_proxy_target_connections"] is True
    assert request.call_args.kwargs["pin_direct_connections"] is False
    assert request.call_args.kwargs["transport_pool"] is transport_pool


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

    with patch(
        "aichiver.application.archive.service.use_capture_proxy"
    ) as proxy_context:
        result = service.capture_url(
            db,
            url="https://example.com",
            proxy_url="http://proxy.local:8080",
            execution_scope=_execution_fence(),
        )

    proxy_context.assert_called_once_with("http://proxy.local:8080")
    assert result["capture_id"] == 12
