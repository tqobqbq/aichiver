from __future__ import annotations

import json
import re


SCRIPT_TABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")


def _bounded_int(value: object, *, default: int, maximum: int, minimum: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return min(max(parsed, minimum), maximum)


def _required_int(value: object, name: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be an integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if parsed <= 0:
        raise ValueError(f"{name} must be positive")
    return parsed


def _required_text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} is required")
    return value


def _json_compact(value: object) -> object:
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def _allowed_filter_value(value: object) -> bool:
    return value is None or isinstance(value, (str, int, float, bool))


def _quote_ident(value: str) -> str:
    if not SCRIPT_TABLE_RE.fullmatch(value):
        raise ValueError(f"unsafe SQL identifier: {value!r}")
    return f'"{value}"'
