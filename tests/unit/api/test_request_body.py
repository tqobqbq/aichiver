from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from aichiver.api.request_body import read_bounded_request_body


def _request(body: bytes, *, content_length: bytes | None = None) -> Request:
    delivered = False

    async def receive() -> dict[str, object]:
        nonlocal delivered
        if delivered:
            return {"type": "http.disconnect"}
        delivered = True
        return {"type": "http.request", "body": body, "more_body": False}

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
            invalid_content_length_detail="invalid_content_length",
        )
    )


def test_read_bounded_request_body_returns_body_within_limit() -> None:
    assert _read(_request(b"data", content_length=b"4")) == b"data"


@pytest.mark.parametrize("content_length", [b"5", b"999"])
def test_read_bounded_request_body_rejects_declared_oversize(
    content_length: bytes,
) -> None:
    with pytest.raises(HTTPException) as raised:
        _read(_request(b"", content_length=content_length))

    assert raised.value.status_code == 413
    assert raised.value.detail == "body_too_large"


@pytest.mark.parametrize("content_length", [b"invalid", b"-1"])
def test_read_bounded_request_body_rejects_invalid_content_length(
    content_length: bytes,
) -> None:
    with pytest.raises(HTTPException) as raised:
        _read(_request(b"", content_length=content_length))

    assert raised.value.status_code == 400
    assert raised.value.detail == "invalid_content_length"


def test_read_bounded_request_body_rejects_streamed_oversize() -> None:
    with pytest.raises(HTTPException) as raised:
        _read(_request(b"large"))

    assert raised.value.status_code == 413
    assert raised.value.detail == "body_too_large"
