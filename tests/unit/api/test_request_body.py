from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from aichiver.api.request_body import read_bounded_request_body


def _request(body: bytes | tuple[bytes, ...], *, content_length: bytes | None = None) -> Request:
    chunks = [body] if isinstance(body, bytes) else list(body)

    async def receive() -> dict[str, object]:
        if not chunks:
            return {"type": "http.disconnect"}
        chunk = chunks.pop(0)
        return {"type": "http.request", "body": chunk, "more_body": bool(chunks)}

    headers = [] if content_length is None else [(b"content-length", content_length)]
    return Request(
        {
            "type": "http",
            "scheme": "https",
            "server": ("example.com", 443),
            "path": "/",
            "root_path": "",
            "query_string": b"",
            "headers": headers,
        },
        receive,
    )


def _read(request: Request, *, maximum: int = 4) -> bytes:
    return asyncio.run(
        read_bounded_request_body(
            request,
            maximum=maximum,
            too_large_detail="body_too_large",
        )
    )


@pytest.mark.parametrize("body", [b"data", (b"da", b"ta")])
def test_read_bounded_request_body_returns_body_within_limit(body) -> None:
    assert _read(_request(body, content_length=b"4")) == b"data"


@pytest.mark.parametrize("content_length", [b"5", b"999"])
def test_read_bounded_request_body_rejects_declared_oversize(
    content_length: bytes,
) -> None:
    with pytest.raises(HTTPException) as raised:
        _read(_request(b"", content_length=content_length))

    assert raised.value.status_code == 413
    assert raised.value.detail == "body_too_large"


@pytest.mark.parametrize("content_length", [None, b"1"])
@pytest.mark.parametrize("body", [b"large", (b"da", b"ta", b"!")])
def test_read_bounded_request_body_rejects_streamed_oversize(content_length, body) -> None:
    with pytest.raises(HTTPException) as raised:
        _read(_request(body, content_length=content_length))

    assert raised.value.status_code == 413
    assert raised.value.detail == "body_too_large"
