"""Git object-id validation owned by the package repository."""

from __future__ import annotations

import re

from .errors import PackageRepositoryError

_OBJECT_ID_RE = re.compile(r"[0-9a-f]{40,64}\Z")


def normalize_object_id(value: object, *, width: int | None = None) -> str:
    """Normalize a Git object id before repository operations."""

    text = value if isinstance(value, str) else ""
    if not _OBJECT_ID_RE.fullmatch(text):
        raise PackageRepositoryError("Git object id must be canonical lowercase hex")
    if width is not None and len(text) != width:
        raise PackageRepositoryError("Git object id width does not match repository format")
    return text


__all__ = ["normalize_object_id"]
