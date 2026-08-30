from __future__ import annotations

import os
from pathlib import Path


def _host_authoring_cgroup_root(
    value: str | os.PathLike[str] | None,
) -> Path | None:
    """Validate the explicit host-only cgroup root without environment fallback."""

    if value is None:
        return None
    try:
        raw = os.fspath(value)
    except TypeError:
        return None
    if not isinstance(raw, str) or not raw or raw != raw.strip() or "\x00" in raw:
        return None
    path = Path(raw)
    if not path.is_absolute() or path in {Path("/"), Path("/sys/fs/cgroup")}:
        return None
    return path


__all__ = ["_host_authoring_cgroup_root"]
