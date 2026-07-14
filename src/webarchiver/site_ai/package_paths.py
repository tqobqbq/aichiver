from __future__ import annotations

import re
from pathlib import Path

from webarchiver.paths import SITE_PACKAGES_DIRNAME, site_packages_root_in
from webarchiver.script_runtime.loader import get_script_root

SITE_AI_STAGING_DIRNAME = ".site_ai_staging"
_SAFE_APEX_RE = re.compile(r"[^a-z0-9.-]+")


def site_packages_root() -> Path:
    return site_packages_root_in(get_script_root())


def staging_packages_root() -> Path:
    """Non-production root for not-yet-approved packages."""
    return get_script_root() / SITE_AI_STAGING_DIRNAME


def site_package_dir(script_id: int, *, root: Path | None = None) -> Path:
    return (root or site_packages_root()) / str(nonnegative_script_id(script_id))


def nonnegative_script_id(value: int) -> int:
    if isinstance(value, bool):
        raise ValueError("script_id must be a non-negative integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("script_id must be a non-negative integer") from exc
    if parsed < 0:
        raise ValueError("script_id must be a non-negative integer")
    return parsed


def positive_apex_domain_id(value: int) -> int:
    if isinstance(value, bool):
        raise ValueError("apex_domain_id must be a positive integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("apex_domain_id must be a positive integer") from exc
    if parsed <= 0:
        raise ValueError("apex_domain_id must be a positive integer")
    return parsed


def safe_apex_folder(apex_hostname: str) -> str:
    text = str(apex_hostname or "").strip().lower().strip(".")
    if "://" in text:
        text = text.split("://", 1)[1]
    text = text.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    text = text.split(":", 1)[0].strip(".")
    text = _SAFE_APEX_RE.sub("-", text).strip(".-")
    if not text or text in {".", ".."} or ".." in text:
        raise ValueError("apex_hostname must resolve to a safe folder name")
    return text


__all__ = [
    "SITE_AI_STAGING_DIRNAME",
    "SITE_PACKAGES_DIRNAME",
    "nonnegative_script_id",
    "positive_apex_domain_id",
    "safe_apex_folder",
    "site_package_dir",
    "site_packages_root",
    "staging_packages_root",
]
