from __future__ import annotations

from fastapi import HTTPException, Request


async def read_bounded_request_body(
    request: Request,
    *,
    maximum: int,
    too_large_detail: str,
    invalid_content_length_detail: str | None = None,
) -> bytes:
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared = int(content_length, 10)
        except ValueError as exc:
            if invalid_content_length_detail is not None:
                raise HTTPException(
                    status_code=400,
                    detail=invalid_content_length_detail,
                ) from exc
        else:
            if declared < 0:
                if invalid_content_length_detail is not None:
                    raise HTTPException(
                        status_code=400,
                        detail=invalid_content_length_detail,
                    )
            elif declared > maximum:
                raise HTTPException(status_code=413, detail=too_large_detail)

    body = bytearray()
    async for chunk in request.stream():
        if len(chunk) > maximum - len(body):
            raise HTTPException(status_code=413, detail=too_large_detail)
        body.extend(chunk)
    return bytes(body)


__all__ = ["read_bounded_request_body"]
