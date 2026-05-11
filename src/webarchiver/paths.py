from __future__ import annotations

from pathlib import Path


DEFAULT_PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SCRIPTS_ROOT = DEFAULT_PROJECT_ROOT / "scripts"
DEFAULT_GENERATED_SCRIPTS_DIR = DEFAULT_SCRIPTS_ROOT / "generated"
DEFAULT_ROUTER_FILE_PATH = DEFAULT_SCRIPTS_ROOT / "router.py"
DEFAULT_LOCAL_ARTIFACT_ROOT = DEFAULT_PROJECT_ROOT / ".artifacts"


def project_root() -> Path:
    return DEFAULT_PROJECT_ROOT


def scripts_root() -> Path:
    from webarchiver.settings import get_settings

    return Path(get_settings().scripts_root).expanduser().resolve(strict=False)


def generated_scripts_dir() -> Path:
    from webarchiver.settings import get_settings

    return Path(get_settings().generated_scripts_dir).expanduser().resolve(strict=False)


def router_file_path() -> Path:
    from webarchiver.settings import get_settings

    return Path(get_settings().router_file_path).expanduser().resolve(strict=False)


def local_artifact_root() -> Path:
    from webarchiver.settings import get_settings

    return Path(get_settings().local_artifact_root).expanduser().resolve(strict=False)
