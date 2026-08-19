from __future__ import annotations

from collections.abc import Mapping, Sequence
import math
import re
from typing import TypeAlias
from urllib.parse import urlsplit

JsonScalar: TypeAlias = None | bool | int | float | str
JsonValue: TypeAlias = JsonScalar | list["JsonValue"] | dict[str, "JsonValue"]

_REASON_CODE_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}\Z")
_STABLE_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")


def require_int(
    value: object,
    *,
    label: str,
    minimum: int,
    maximum: int,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{label} must be an integer")
    if not minimum <= value <= maximum:
        raise ValueError(f"{label} must be in {minimum}..{maximum}")
    return value


def require_text(
    value: object,
    *,
    label: str,
    max_bytes: int,
    allow_empty: bool = False,
) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{label} must be text")
    if not allow_empty and not value:
        raise ValueError(f"{label} must not be empty")
    if len(value.encode("utf-8")) > max_bytes:
        raise ValueError(f"{label} exceeds {max_bytes} UTF-8 bytes")
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise ValueError(f"{label} must not contain control characters")
    return value


def require_absolute_http_url(value: object, *, label: str) -> str:
    text = require_text(value, label=label, max_bytes=16_384)
    parts = urlsplit(text)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError(f"{label} must be an absolute HTTP(S) URL")
    if parts.username is not None or parts.password is not None:
        raise ValueError(f"{label} must not contain user information")
    return text


def require_reason_code(value: object) -> str:
    if not isinstance(value, str) or _REASON_CODE_RE.fullmatch(value) is None:
        raise ValueError("reason_code has an invalid shape")
    return value


def require_stable_name(value: object, *, label: str) -> str:
    if not isinstance(value, str) or _STABLE_NAME_RE.fullmatch(value) is None:
        raise ValueError(f"{label} has an invalid shape")
    return value


def require_bytes(value: object, *, label: str) -> bytes:
    if type(value) is not bytes:
        raise TypeError(f"{label} must be bytes")
    return value


def require_json(value: object, *, label: str = "JSON value") -> JsonValue:
    _validate_json(value, label=label, depth=0, seen=set())
    return value  # type: ignore[return-value]


def _validate_json(
    value: object,
    *,
    label: str,
    depth: int,
    seen: set[int],
) -> None:
    if depth > 64:
        raise ValueError(f"{label} exceeds the maximum nesting depth")
    if value is None or isinstance(value, (bool, str)):
        return
    if isinstance(value, int):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{label} contains a non-finite number")
        return
    if isinstance(value, Mapping):
        identity = id(value)
        if identity in seen:
            raise ValueError(f"{label} contains a cycle")
        seen.add(identity)
        try:
            for key, item in value.items():
                if not isinstance(key, str):
                    raise TypeError(f"{label} object keys must be text")
                _validate_json(item, label=label, depth=depth + 1, seen=seen)
        finally:
            seen.remove(identity)
        return
    if isinstance(value, Sequence) and not isinstance(
        value, (str, bytes, bytearray, memoryview, tuple)
    ):
        identity = id(value)
        if identity in seen:
            raise ValueError(f"{label} contains a cycle")
        seen.add(identity)
        try:
            for item in value:
                _validate_json(item, label=label, depth=depth + 1, seen=seen)
        finally:
            seen.remove(identity)
        return
    raise TypeError(f"{label} contains a non-JSON value: {type(value).__name__}")


__all__ = ["JsonValue"]
