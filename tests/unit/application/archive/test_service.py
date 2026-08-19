from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.orm import Session

from aichiver.application.archive.capture import (
    ArchiveCaptureRequest,
    _fetch_archive_response,
    _proxy_endpoint_id,
)
from aichiver.application.archive.service import ArchiveService
from aichiver.capture.base import CaptureResult
from aichiver.capture.persistence import CaptureInsertResult
from aichiver.capture_identity import capture_id_seed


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


@pytest.mark.parametrize("value", [True, -32_769, 32_768, "7"])
def test_archive_capture_rejects_invalid_proxy_identity(value: object) -> None:
    response = CaptureResult(
        request_url="https://example.com",
        metadata={"proxy_endpoint_id": value},
    )

    with pytest.raises(ValueError, match="proxy_endpoint_id"):
        _proxy_endpoint_id(response)


@pytest.mark.parametrize("value", [-32_768, -1, 0, 32_767])
def test_archive_capture_accepts_smallint_proxy_identity(value: int) -> None:
    response = CaptureResult(
        request_url="https://example.com",
        metadata={"proxy_endpoint_id": value},
    )

    assert _proxy_endpoint_id(response) == value


def test_archive_transport_stamps_selected_proxy_endpoint_identity() -> None:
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
            "aichiver.application.archive.capture.current_capture_proxy_endpoint_id",
            return_value=7,
        ),
        patch(
            "aichiver.application.archive.capture.request_url",
            return_value=response,
        ) as request,
    ):
        observed = _fetch_archive_response(
            ArchiveCaptureRequest(url="https://example.com/archive"),
            _execution_fence(),
        )

    assert observed.metadata == {"source": "http", "proxy_endpoint_id": 7}
    assert request.call_args.kwargs["pin_proxy_target_connections"] is True
    assert request.call_args.kwargs["pin_direct_connections"] is False


def test_archive_capture_records_get_summary_after_complete_graph_proof() -> None:
    from aichiver.application.archive.capture import ArchiveCaptureService

    finished_at = datetime(2026, 8, 2, 3, 4, 6, tzinfo=UTC)
    elapsed_ns = 1_000_000_000
    seed = capture_id_seed(finished_at, elapsed_ns)
    inserted = CaptureInsertResult(
        seed.capture_id,
        seed.finished_project_second,
        seed.duration_tick,
        0,
    )
    response = CaptureResult(
        request_url="https://example.com/archive",
        final_url="https://example.com/archive",
        status_code=204,
        content_type="text/plain",
        raw_bytes=b"",
    )
    service = ArchiveCaptureService(
        transport=lambda *_args: response,
        monotonic_ns=MagicMock(side_effect=(10, 10 + elapsed_ns)),
        utc_now=lambda: finished_at,
    )
    db = MagicMock(spec=Session)
    events: list[str] = []

    with (
        patch(
            "aichiver.application.archive.capture.get_or_create_url",
            return_value=SimpleNamespace(id=4),
        ),
        patch(
            "aichiver.application.archive.capture.store_artifact",
            return_value=SimpleNamespace(id=8),
        ),
        patch(
            "aichiver.application.archive.capture.content_type_codes.get_or_create",
            return_value=9,
        ),
        patch(
            "aichiver.application.archive.capture.insert_capture",
            return_value=inserted,
        ),
        patch(
            "aichiver.application.archive.capture.capture_write_is_persisted",
            side_effect=lambda *_args, **_kwargs: events.append("graph") or True,
        ),
        patch(
            "aichiver.application.archive.capture.record_get_capture_summary",
            side_effect=lambda *_args, **_kwargs: events.append("summary"),
        ) as record_summary,
    ):
        result = service.capture(
            db,
            ArchiveCaptureRequest(url="https://example.com/archive"),
            execution_scope=_execution_fence(),
        )

    assert events == ["graph", "summary"]
    record_summary.assert_called_once_with(
        db,
        url_id=4,
        capture_id=seed.capture_id,
    )
    assert result.capture_id == seed.capture_id


def test_archive_capture_never_records_post_in_get_url_state() -> None:
    from aichiver.application.archive.capture import ArchiveCaptureService

    finished_at = datetime(2026, 8, 2, 3, 4, 6, tzinfo=UTC)
    elapsed_ns = 1_000_000_000
    seed = capture_id_seed(finished_at, elapsed_ns)
    inserted = CaptureInsertResult(
        seed.capture_id,
        seed.finished_project_second,
        seed.duration_tick,
        0,
    )
    response = CaptureResult(
        request_url="https://example.com/submit",
        final_url="https://example.com/submit",
        status_code=201,
        content_type="text/plain",
        raw_bytes=b"ok",
    )
    service = ArchiveCaptureService(
        transport=lambda *_args: response,
        monotonic_ns=MagicMock(side_effect=(10, 10 + elapsed_ns)),
        utc_now=lambda: finished_at,
    )
    db = MagicMock(spec=Session)

    with (
        patch(
            "aichiver.application.archive.capture.get_or_create_post_url",
            return_value=SimpleNamespace(id=4),
        ),
        patch(
            "aichiver.application.archive.capture.store_artifact",
            side_effect=(SimpleNamespace(id=7), SimpleNamespace(id=8)),
        ),
        patch(
            "aichiver.application.archive.capture.content_type_codes.get_or_create",
            return_value=9,
        ),
        patch(
            "aichiver.application.archive.capture.insert_capture",
            return_value=inserted,
        ),
        patch(
            "aichiver.application.archive.capture.capture_write_is_persisted",
            return_value=True,
        ),
        patch(
            "aichiver.application.archive.capture.record_get_capture_summary"
        ) as record_summary,
    ):
        service.capture(
            db,
            ArchiveCaptureRequest(
                url="https://example.com/submit",
                method="post",
                body=b"request",
                content_type="application/octet-stream",
            ),
            execution_scope=_execution_fence(),
        )

    record_summary.assert_not_called()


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
            proxy_endpoint_id=7,
            execution_scope=_execution_fence(),
        )

    proxy_context.assert_called_once_with(
        "http://proxy.local:8080",
        proxy_endpoint_id=7,
    )
    assert result["capture_id"] == 12
