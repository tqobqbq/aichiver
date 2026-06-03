from __future__ import annotations

from pathlib import Path


SCRIPT_ID_BASE = 65_536


class SiteScriptIdentityError(ValueError):
    pass


def encode_site_script_id(folder_id: int, file_id: int) -> int:
    folder = _positive_int(folder_id, "folder_id")
    file = _non_negative_int(file_id, "file_id")
    if file >= SCRIPT_ID_BASE:
        raise SiteScriptIdentityError("file_id must be less than 65536")
    return folder * SCRIPT_ID_BASE + file


def decode_site_script_id(value: int) -> tuple[int, int]:
    encoded = _non_negative_int(value, "value")
    return encoded // SCRIPT_ID_BASE, encoded % SCRIPT_ID_BASE


def site_script_id_from_path(script_path: str | Path) -> int:
    path = Path(script_path).expanduser().resolve(strict=False)
    if path.suffix != ".py":
        raise SiteScriptIdentityError("site script path must be a Python file")
    try:
        folder_id = int(path.parent.name)
        file_id = int(path.stem)
    except ValueError as exc:
        raise SiteScriptIdentityError("site script path must be <folder_id>/<file_id>.py") from exc
    return encode_site_script_id(folder_id, file_id)


def _positive_int(value: int, name: str) -> int:
    if isinstance(value, bool):
        raise SiteScriptIdentityError(f"{name} must be an integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise SiteScriptIdentityError(f"{name} must be an integer") from exc
    if parsed <= 0:
        raise SiteScriptIdentityError(f"{name} must be positive")
    return parsed


def _non_negative_int(value: int, name: str) -> int:
    if isinstance(value, bool):
        raise SiteScriptIdentityError(f"{name} must be an integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise SiteScriptIdentityError(f"{name} must be an integer") from exc
    if parsed < 0:
        raise SiteScriptIdentityError(f"{name} must be non-negative")
    return parsed
