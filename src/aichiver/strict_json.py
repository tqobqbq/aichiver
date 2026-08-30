"""Plane-neutral strict JSON decoding for trusted control boundaries."""

from __future__ import annotations

import json


def strict_json_loads(value: str | bytes | bytearray) -> object:
    """Decode JSON while rejecting duplicate keys and non-finite numbers."""

    return json.loads(
        value,
        object_pairs_hook=_unique_object,
        parse_constant=_reject_non_finite,
    )


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key: {key}")
        result[key] = value
    return result


def _reject_non_finite(value: str) -> object:
    raise ValueError(f"non-finite JSON value: {value}")


__all__ = ["strict_json_loads"]
