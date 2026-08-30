"""Private crash-safe persistence primitives for learning artifacts."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path


def exact_int_or_none(value: object) -> int | None:
    """Return an exact JSON integer, excluding booleans and coercion."""

    return value if type(value) is int else None


def atomic_json_write(path: Path, payload: dict[str, object]) -> None:
    """Replace one canonical JSON artifact after flushing its contents."""

    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(descriptor, "w", encoding="ascii") as stream:
            json.dump(
                payload,
                stream,
                ensure_ascii=True,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, path)
    except BaseException:
        try:
            os.close(descriptor)
        except OSError:
            pass
        Path(temporary_name).unlink(missing_ok=True)
        raise


__all__ = ["atomic_json_write", "exact_int_or_none"]
