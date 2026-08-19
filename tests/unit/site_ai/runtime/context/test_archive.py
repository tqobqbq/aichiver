from __future__ import annotations

from types import SimpleNamespace

import pytest

from sqlalchemy.orm import Session

from site_package_sdk import CaptureRef

from aichiver.site_ai.runtime.context.archive import DirectArchive

from aichiver.site_ai.runtime.context import archive as direct_archive_module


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
        lambda _selection: body,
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
        lambda _selection: b"corrupt",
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
