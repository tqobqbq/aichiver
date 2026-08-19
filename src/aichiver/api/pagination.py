from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Mapping
from datetime import datetime

from fastapi import HTTPException

from aichiver.application.platform.failure_payloads import http_failure_detail
from aichiver.time import datetime_from_unix_microseconds, unix_microseconds


_CURSOR_VERSION = 1
_MAX_CURSOR_BYTES = 2048


class CursorError(ValueError):
    pass


def encode_cursor(
    scope: str,
    key: Mapping[str, object],
    *,
    filters: Mapping[str, object] | None = None,
) -> str:
    payload = {
        "v": _CURSOR_VERSION,
        "scope": scope,
        "key": dict(key),
        "filters": _filter_fingerprint(filters),
    }
    raw = json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode("ascii")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(
    cursor: str,
    scope: str,
    *,
    filters: Mapping[str, object] | None = None,
) -> dict[str, object]:
    try:
        if not cursor or len(cursor.encode("ascii")) > _MAX_CURSOR_BYTES:
            raise ValueError
        padding = "=" * (-len(cursor) % 4)
        raw = base64.b64decode(cursor + padding, altchars=b"-_", validate=True)
        payload = json.loads(raw)
    except (UnicodeError, ValueError, json.JSONDecodeError) as exc:
        raise CursorError("The cursor is malformed. Reload the list from the first page.") from exc
    if not isinstance(payload, dict) or payload.get("v") != _CURSOR_VERSION or payload.get("scope") != scope:
        raise CursorError("The cursor does not belong to this list. Reload the list from the first page.")
    if payload.get("filters") != _filter_fingerprint(filters):
        raise CursorError("The cursor does not match the current filters. Reload the filtered list.")
    key = payload.get("key")
    if not isinstance(key, dict):
        raise CursorError("The cursor has no valid position. Reload the list from the first page.")
    return key


def _filter_fingerprint(filters: Mapping[str, object] | None) -> str:
    raw = json.dumps(dict(filters or {}), ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode("ascii")
    return hashlib.sha256(raw).hexdigest()


def cursor_int(
    key: Mapping[str, object],
    field: str,
    *,
    minimum: int | None = 0,
    maximum: int | None = None,
) -> int:
    value = key.get(field)
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or (minimum is not None and value < minimum)
        or (maximum is not None and value > maximum)
    ):
        raise CursorError("The cursor has an invalid position. Reload the list from the first page.")
    return value


def cursor_text(key: Mapping[str, object], field: str, *, maximum: int = 1000) -> str:
    value = key.get(field)
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise CursorError("The cursor has an invalid position. Reload the list from the first page.")
    return value


def datetime_cursor_value(value: datetime) -> int:
    return unix_microseconds(value)


def cursor_datetime(key: Mapping[str, object], field: str) -> datetime:
    microseconds = cursor_int(key, field, minimum=None)
    try:
        return datetime_from_unix_microseconds(microseconds)
    except (OverflowError, OSError, ValueError) as exc:
        raise CursorError("The cursor has an invalid time position. Reload the list from the first page.") from exc


def cursor_http_error(exc: CursorError) -> HTTPException:
    return HTTPException(
        status_code=400,
        detail=http_failure_detail(
            error_kind="validation_error",
            reason="invalid_cursor",
            next_action="fix_request",
            extras={"message": str(exc)},
        ),
    )


__all__ = [
    "CursorError",
    "cursor_datetime",
    "cursor_http_error",
    "cursor_int",
    "cursor_text",
    "datetime_cursor_value",
    "decode_cursor",
    "encode_cursor",
]
