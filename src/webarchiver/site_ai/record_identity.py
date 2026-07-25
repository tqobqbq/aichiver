from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence


def canonical_record_key(
    record: Mapping[str, object],
    fields: Sequence[str],
) -> str:
    """Encode a complete, type-preserving record identity without delimiters."""

    names = [str(field).strip() for field in fields if str(field).strip()]
    if not names:
        names = [
            field
            for field in ("source_url", "url")
            if _present(record.get(field))
        ][:1]
    if not names:
        raise ValueError("record identity has no key field or source URL")

    encoded: list[list[object]] = []
    for name in names:
        value = record.get(name)
        if not _present(value):
            raise ValueError(f"record identity field is missing or empty: {name}")
        encoded.append([name, _typed_json(value)])
    return "record-key-v1:" + json.dumps(
        encoded,
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _present(value: object) -> bool:
    return value is not None and (not isinstance(value, str) or bool(value.strip()))


def _typed_json(value: object) -> list[object]:
    if value is None:
        return ["null", None]
    if isinstance(value, bool):
        return ["bool", value]
    if isinstance(value, int):
        return ["int", str(value)]
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("record identity numbers must be finite")
        return ["float", value.hex()]
    if isinstance(value, str):
        return ["str", value.strip()]
    if isinstance(value, Mapping):
        items: list[list[object]] = []
        if not all(isinstance(key, str) for key in value):
            raise TypeError("record identity object keys must be strings")
        for key in sorted(value):
            items.append([key, _typed_json(value[key])])
        return ["object", items]
    if isinstance(value, (list, tuple)):
        return ["array", [_typed_json(item) for item in value]]
    raise TypeError(
        "record identity values must be JSON scalars, arrays, or string-keyed objects"
    )


__all__ = ["canonical_record_key"]
