from __future__ import annotations

import shutil
from pathlib import Path

from webarchiver.db.identifiers import safe_sql_identifier
from webarchiver.db.session import current_trial_schema
from webarchiver.settings import get_settings
from webarchiver.storage.local_backend import LocalArtifactStorage


TRIAL_ARTIFACT_DIRECTORY = "trials"


def trial_artifact_storage_root(base_root: str | Path, schema_name: str) -> Path:
    """Return a path-confined local storage root for one trial schema."""
    schema = safe_sql_identifier(schema_name)
    base = Path(base_root).expanduser().resolve(strict=False)
    raw_parent = base / TRIAL_ARTIFACT_DIRECTORY
    if raw_parent.is_symlink():
        raise ValueError("Unsafe trial artifact root: trials directory cannot be a symlink")
    parent = raw_parent.resolve(strict=False)
    try:
        parent.relative_to(base)
    except ValueError as exc:
        raise ValueError("Unsafe trial artifact root outside configured storage") from exc

    raw_target = parent / schema
    if raw_target.is_symlink():
        raise ValueError("Unsafe trial artifact root: schema directory cannot be a symlink")
    target = raw_target.resolve(strict=False)
    try:
        target.relative_to(parent)
    except ValueError as exc:
        raise ValueError("Unsafe trial artifact root outside trials directory") from exc
    return target


def remove_trial_artifact_storage(
    schema_name: str,
    *,
    base_root: str | Path | None = None,
) -> None:
    configured_root = get_settings().local_artifact_root if base_root is None else base_root
    target = trial_artifact_storage_root(configured_root, schema_name)
    if target.exists():
        shutil.rmtree(target)


def build_artifact_storage():
    settings = get_settings()
    schema_name = current_trial_schema()
    root = (
        trial_artifact_storage_root(settings.local_artifact_root, schema_name)
        if schema_name is not None
        else Path(settings.local_artifact_root).expanduser()
    )
    return LocalArtifactStorage(
        str(root),
        packfile_max_bytes=settings.local_artifact_packfile_max_bytes,
    )
