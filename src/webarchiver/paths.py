from __future__ import annotations

from pathlib import Path


DEFAULT_PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SCRIPTS_ROOT = DEFAULT_PROJECT_ROOT / "scripts"
DEFAULT_GENERATED_SCRIPTS_DIR = DEFAULT_SCRIPTS_ROOT / "generated"
DEFAULT_LOCAL_ARTIFACT_ROOT = DEFAULT_PROJECT_ROOT / ".artifacts"

# The one place the on-disk layout of registered site packages is spelled out.
# 10^5–10^6 packages live under here; a future sharding scheme (e.g. fanned-out
# subdirs) changes only these two helpers.
SITE_PACKAGES_DIRNAME = "site_packages"


def site_packages_root_in(scripts_root: Path | str) -> Path:
    return Path(scripts_root) / SITE_PACKAGES_DIRNAME


def site_package_dir_in(scripts_root: Path | str, script_id: int) -> Path:
    return site_packages_root_in(scripts_root) / str(script_id)


def scripts_root() -> Path:
    from webarchiver.settings import get_settings

    return Path(get_settings().scripts_root).expanduser().resolve(strict=False)


def generated_scripts_dir() -> Path:
    from webarchiver.settings import get_settings

    return Path(get_settings().generated_scripts_dir).expanduser().resolve(strict=False)


def local_artifact_root() -> Path:
    from webarchiver.settings import get_settings

    return Path(get_settings().local_artifact_root).expanduser().resolve(strict=False)
