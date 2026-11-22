from __future__ import annotations

from fastapi import HTTPException, Request


MAX_CAPTURE_BODY_BYTES = 1024 * 1024


async def read_bounded_request_body(
    request: Request,
    *,
    maximum: int,
    too_large_detail: str,
) -> bytes:
    content_length = request.headers.get("content-length")
    if content_length is not None and int(content_length) > maximum:
        raise HTTPException(status_code=413, detail=too_large_detail)

    body = bytearray()
    async for chunk in request.stream():
        if len(chunk) > maximum - len(body):
            raise HTTPException(status_code=413, detail=too_large_detail)
        body.extend(chunk)
    return bytes(body)


__all__ = ["MAX_CAPTURE_BODY_BYTES", "read_bounded_request_body"]
