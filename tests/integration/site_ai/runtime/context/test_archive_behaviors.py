from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from sqlalchemy.orm import Session

from site_package_sdk import ArchiveStoreResult, CaptureRef, FetchedResponse

from aichiver.site_ai.runtime.context.archive import DirectArchive

import aichiver.site_ai.runtime.context.archive as direct_archive_module

pytestmark = pytest.mark.integration


class _UnusedArchiveHttp:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def get(self, *_args, **_kwargs):
        self.calls.append("get")
        raise AssertionError("invalid archive input reached HTTP GET")

    def post(self, *_args, **_kwargs):
        self.calls.append("post")
        raise AssertionError("invalid archive input reached HTTP POST")


class _MethodLike:
    def __str__(self) -> str:
        return "POST"


@pytest.mark.parametrize(
    ("method", "body", "error"),
    [
        (_MethodLike(), b"", "method must be text"),
        ("GET", bytearray(), "body must be bytes"),
        ("POST", True, "body must be bytes"),
    ],
)
def test_direct_archive_capture_rejects_non_contract_request_types_before_http(
    direct_adapter_session: Session,
    *,
    method: object,
    body: object,
    error: str,
) -> None:
    http = _UnusedArchiveHttp()
    archive = DirectArchive(direct_adapter_session, http=http)

    with pytest.raises(TypeError, match=error):
        archive.capture(
            "https://example.com/resource",
            method=method,  # type: ignore[arg-type]
            body=body,  # type: ignore[arg-type]
        )

    assert http.calls == []


def _get_response(*, body: bytes = b"stable") -> FetchedResponse:
    url = "https://example.com/resource"
    return FetchedResponse(
        requested_url=url,
        request_method="GET",
        request_body=None,
        request_content_type=None,
        body=body,
        status_code=200,
        content_type="text/plain",
        final_url=url,
    )


def test_direct_archive_reuses_latest_identical_normalized_capture(
    direct_adapter_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = _get_response()
    capture = SimpleNamespace(
        id=77,
        final_url_override=None,
        http_status=200,
    )
    selection = SimpleNamespace(
        kind="get",
        original_url=response.requested_url,
        artifact=SimpleNamespace(
            content_key=direct_archive_module.artifact_content_key(response.body)
        ),
        response_content_type="text/plain",
        capture=capture,
        request_artifact=None,
    )
    scalar_values = iter((1, 77))
    monkeypatch.setattr(
        direct_archive_module,
        "get_or_create_url",
        lambda *_args, **_kwargs: SimpleNamespace(id=1),
    )
    monkeypatch.setattr(
        direct_adapter_session,
        "scalar",
        lambda *_args, **_kwargs: next(scalar_values),
    )
    monkeypatch.setattr(
        direct_archive_module.capture_lookup,
        "capture_selection",
        lambda *_args, **_kwargs: selection,
    )
    archive = DirectArchive(direct_adapter_session, http=_UnusedArchiveHttp())
    monkeypatch.setattr(
        archive,
        "store_response",
        lambda _response: (_ for _ in ()).throw(
            AssertionError("identical response was written")
        ),
    )

    result = archive.store_response_if_changed(response)

    assert result == ArchiveStoreResult(CaptureRef("get", 77), created=False)


def test_direct_archive_reuses_equivalent_multipart_normalized_capture(
    direct_adapter_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A random wire multipart boundary is not a new stored response version."""

    url = "https://example.com/resource"

    def response_for(boundary: str) -> FetchedResponse:
        return FetchedResponse(
            requested_url=url,
            request_method="GET",
            request_body=None,
            request_content_type=None,
            body=(
                f"--{boundary}\r\n"
                'Content-Disposition: form-data; name="value"\r\n'
                "\r\n"
                "stable\r\n"
                f"--{boundary}--\r\n"
            ).encode("ascii"),
            status_code=200,
            content_type=f"multipart/form-data; boundary={boundary}",
            final_url=url,
        )

    stored_response = response_for("source-boundary-one")
    replay = response_for("source-boundary-two")
    normalized = direct_archive_module.normalize_http_body_identity(
        stored_response.content_type or "application/octet-stream",
        stored_response.body,
        fixed_boundary=direct_archive_module.execution_settings().multipart_boundary,
    )
    selection = SimpleNamespace(
        kind="get",
        original_url=url,
        artifact=SimpleNamespace(
            content_key=direct_archive_module.artifact_content_key(normalized.body)
        ),
        response_content_type=normalized.content_type,
        capture=SimpleNamespace(id=77, final_url_override=None, http_status=200),
        request_artifact=None,
    )
    scalar_values = iter((1, 77))
    monkeypatch.setattr(
        direct_archive_module,
        "get_or_create_url",
        lambda *_args, **_kwargs: SimpleNamespace(id=1),
    )
    monkeypatch.setattr(
        direct_adapter_session,
        "scalar",
        lambda *_args, **_kwargs: next(scalar_values),
    )
    monkeypatch.setattr(
        direct_archive_module.capture_lookup,
        "capture_selection",
        lambda *_args, **_kwargs: selection,
    )
    archive = DirectArchive(direct_adapter_session, http=_UnusedArchiveHttp())
    monkeypatch.setattr(
        archive,
        "store_response",
        lambda _response: (_ for _ in ()).throw(
            AssertionError("equivalent normalized response was written")
        ),
    )

    result = archive.store_response_if_changed(replay)

    assert result == ArchiveStoreResult(CaptureRef("get", 77), created=False)


def test_direct_archive_creates_one_capture_when_normalized_content_changed(
    direct_adapter_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = _get_response(body=b"new")
    selection = SimpleNamespace(
        kind="get",
        original_url=response.requested_url,
        artifact=SimpleNamespace(
            content_key=direct_archive_module.artifact_content_key(b"old")
        ),
        response_content_type="text/plain",
        capture=SimpleNamespace(
            id=77,
            final_url_override=None,
            http_status=200,
        ),
        request_artifact=None,
    )
    scalar_values = iter((1, 77))
    monkeypatch.setattr(
        direct_archive_module,
        "get_or_create_url",
        lambda *_args, **_kwargs: SimpleNamespace(id=1),
    )
    monkeypatch.setattr(
        direct_adapter_session,
        "scalar",
        lambda *_args, **_kwargs: next(scalar_values),
    )
    monkeypatch.setattr(
        direct_archive_module.capture_lookup,
        "capture_selection",
        lambda *_args, **_kwargs: selection,
    )
    archive = DirectArchive(direct_adapter_session, http=_UnusedArchiveHttp())
    monkeypatch.setattr(
        archive,
        "store_response",
        lambda _response: CaptureRef("get", 78),
    )

    result = archive.store_response_if_changed(response)

    assert result == ArchiveStoreResult(CaptureRef("get", 78), created=True)


@pytest.mark.parametrize(
    "response_change",
    [
        {"content_type": "application/json"},
        {"status_code": 201},
        {"final_url": "https://example.com/redirected"},
    ],
    ids=("content-type", "status", "final-url"),
)
def test_direct_archive_creates_capture_when_persisted_response_metadata_changes(
    direct_adapter_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    response_change: dict[str, object],
) -> None:
    response = _get_response()
    replay = replace(response, **response_change)
    selection = SimpleNamespace(
        kind="get",
        original_url=response.requested_url,
        artifact=SimpleNamespace(
            content_key=direct_archive_module.artifact_content_key(response.body)
        ),
        response_content_type=response.content_type,
        capture=SimpleNamespace(
            id=77,
            final_url_override=None,
            http_status=response.status_code,
        ),
        request_artifact=None,
    )
    scalar_values = iter((1, 77))
    monkeypatch.setattr(
        direct_archive_module,
        "get_or_create_url",
        lambda *_args, **_kwargs: SimpleNamespace(id=1),
    )
    monkeypatch.setattr(
        direct_adapter_session,
        "scalar",
        lambda *_args, **_kwargs: next(scalar_values),
    )
    monkeypatch.setattr(
        direct_archive_module.capture_lookup,
        "capture_selection",
        lambda *_args, **_kwargs: selection,
    )
    archive = DirectArchive(direct_adapter_session, http=_UnusedArchiveHttp())
    written: list[FetchedResponse] = []
    monkeypatch.setattr(
        archive,
        "store_response",
        lambda actual: written.append(actual) or CaptureRef("get", 78),
    )

    result = archive.store_response_if_changed(replay)

    assert result == ArchiveStoreResult(CaptureRef("get", 78), created=True)
    assert written == [replay]


def test_direct_archive_reuses_latest_identical_post_request_identity(
    direct_adapter_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "https://example.com/resource"
    response = FetchedResponse(
        requested_url=url,
        request_method="POST",
        request_body=b'{"id":1}',
        request_content_type="application/json",
        body=b"stable",
        status_code=200,
        content_type="text/plain",
        final_url=url,
    )
    selection = SimpleNamespace(
        kind="post",
        original_url=url,
        artifact=SimpleNamespace(
            content_key=direct_archive_module.artifact_content_key(response.body)
        ),
        response_content_type="text/plain",
        capture=SimpleNamespace(
            id=91,
            final_url_override=None,
            http_status=200,
        ),
        request_artifact=SimpleNamespace(id=33),
    )
    scalar_values = iter((1, 33, 91))
    monkeypatch.setattr(
        direct_archive_module,
        "get_or_create_post_url",
        lambda *_args, **_kwargs: SimpleNamespace(id=1),
    )
    monkeypatch.setattr(
        direct_adapter_session,
        "scalar",
        lambda *_args, **_kwargs: next(scalar_values),
    )
    monkeypatch.setattr(
        direct_archive_module.capture_lookup,
        "capture_selection",
        lambda *_args, **_kwargs: selection,
    )
    archive = DirectArchive(direct_adapter_session, http=_UnusedArchiveHttp())
    monkeypatch.setattr(
        archive,
        "store_response",
        lambda _response: (_ for _ in ()).throw(
            AssertionError("identical POST response was written")
        ),
    )

    result = archive.store_response_if_changed(response)

    assert result == ArchiveStoreResult(CaptureRef("post", 91), created=False)


def test_direct_archive_creates_capture_when_post_request_identity_changes(
    direct_adapter_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = FetchedResponse(
        requested_url="https://example.com/resource",
        request_method="POST",
        request_body=b'{"id":1}',
        request_content_type="application/json",
        body=b"stable",
        status_code=200,
        content_type="text/plain",
        final_url="https://example.com/resource",
    )
    replay = replace(response, request_body=b'{"id":2}')
    scalar_values = iter((1, None))
    monkeypatch.setattr(
        direct_archive_module,
        "get_or_create_post_url",
        lambda *_args, **_kwargs: SimpleNamespace(id=1),
    )
    monkeypatch.setattr(
        direct_adapter_session,
        "scalar",
        lambda *_args, **_kwargs: next(scalar_values),
    )
    archive = DirectArchive(direct_adapter_session, http=_UnusedArchiveHttp())
    written: list[FetchedResponse] = []
    monkeypatch.setattr(
        archive,
        "store_response",
        lambda actual: written.append(actual) or CaptureRef("post", 92),
    )

    result = archive.store_response_if_changed(replay)

    assert result == ArchiveStoreResult(CaptureRef("post", 92), created=True)
    assert written == [replay]


def test_direct_archive_read_materializes_multipart_content_type(
    direct_adapter_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested_url = "https://example.com/resource"
    final_url = "https://cdn.example.com/final"
    boundary = direct_archive_module.execution_settings().multipart_boundary
    body = b"--" + boundary.encode("ascii") + b"--\r\n"
    selection = SimpleNamespace(
        original_url=requested_url,
        capture=SimpleNamespace(
            final_url_override=final_url,
            http_status=206,
        ),
    )
    monkeypatch.setattr(
        direct_archive_module.capture_lookup,
        "capture_selection",
        lambda *_args, **_kwargs: selection,
    )
    monkeypatch.setattr(
        direct_archive_module.capture_lookup,
        "read_selection_bytes",
        lambda _selection, **_kwargs: body,
    )
    monkeypatch.setattr(
        direct_archive_module.capture_lookup,
        "response_content_type",
        lambda _selection: "multipart/form-data; boundary",
    )

    archive = DirectArchive(direct_adapter_session, http=_UnusedArchiveHttp())
    result = archive.read(
        url=requested_url,
        capture=CaptureRef("get", 0),
    )

    assert result.body == body
    assert result.content_type == f'multipart/form-data; boundary="{boundary}"'
    assert result.status_code == 206
    assert result.final_url == final_url


def test_direct_archive_read_rejects_capture_without_content_type(
    direct_adapter_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested_url = "https://example.com/resource"
    selection = SimpleNamespace(
        original_url=requested_url,
        capture=SimpleNamespace(final_url_override=None, http_status=200),
    )
    monkeypatch.setattr(
        direct_archive_module.capture_lookup,
        "capture_selection",
        lambda *_args, **_kwargs: selection,
    )
    monkeypatch.setattr(
        direct_archive_module.capture_lookup,
        "read_selection_bytes",
        lambda _selection, **_kwargs: b"corrupt",
    )
    monkeypatch.setattr(
        direct_archive_module.capture_lookup,
        "response_content_type",
        lambda _selection: None,
    )
    archive = DirectArchive(direct_adapter_session, http=_UnusedArchiveHttp())

    with pytest.raises(LookupError, match="content type is unavailable"):
        archive.read(
            url=requested_url,
            capture=CaptureRef("get", 0),
        )
