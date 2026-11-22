from __future__ import annotations

import base64
import json
from collections.abc import Mapping


# 4096 JSON control characters can each require six bytes before Base64.
_MAX_CURSOR_BYTES = 36 * 1024


class CursorError(ValueError):
    pass


def encode_cursor(
    scope: str,
    key: Mapping[str, object],
    *,
    filters: Mapping[str, object] | None = None,
) -> str:
    payload = {
        "scope": scope,
        "key": dict(key),
        "filters": dict(filters or {}),
    }
    raw = json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    encoded = base64.urlsafe_b64encode(raw)
    if len(encoded) > _MAX_CURSOR_BYTES:
        raise CursorError("The cursor state is too large to encode.")
    return encoded.decode("ascii").rstrip("=")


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
    except ValueError as exc:
        raise CursorError("The cursor is malformed. Reload the list from the first page.") from exc
    if not isinstance(payload, dict) or payload.get("scope") != scope:
        raise CursorError("The cursor does not belong to this list. Reload the list from the first page.")
    if payload.get("filters") != dict(filters or {}):
        raise CursorError("The cursor does not match the current filters. Reload the filtered list.")
    key = payload.get("key")
    if not isinstance(key, dict):
        raise CursorError("The cursor has no valid position. Reload the list from the first page.")
    return key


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


__all__ = [
    "CursorError",
    "cursor_int",
    "cursor_text",
    "decode_cursor",
    "encode_cursor",
]
