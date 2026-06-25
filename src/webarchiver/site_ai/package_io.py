from __future__ import annotations

import json
from pathlib import Path

from webarchiver.site_ai.errors import SitePackageError
from webarchiver.site_ai.review_assets import GLOBAL_ASSETS

RETIRED_SHARED_ARTIFACTS = (
    Path("contracts") / "template.json",
    Path("contracts") / "codec.html",
)
QUALITY_CASES_PATH = "quality_cases.jsonl"


def ensure_package_dirs(package_dir: Path) -> None:
    for relative in ("scripts", "prompts", "notes", "reviews"):
        (package_dir / relative).mkdir(parents=True, exist_ok=True)


def remove_retired_shared_artifacts(package_dir: Path) -> None:
    for relative in RETIRED_SHARED_ARTIFACTS:
        path = package_dir / relative
        if path.is_file():
            path.unlink()
    for relative in (Path("contracts"), Path("templates")):
        path = package_dir / relative
        try:
            path.rmdir()
        except OSError:
            pass


def ensure_global_assets(root: Path) -> None:
    for key, relative in GLOBAL_ASSETS.items():
        label = key.replace("_", " ").title()
        ensure_text(root / relative, f"# {label}\n")


def write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def read_json(path: Path) -> dict[str, object]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SitePackageError(f"site package file does not exist: {path}") from exc
    except json.JSONDecodeError as exc:
        raise SitePackageError(f"site package file is invalid JSON: {path}") from exc
    if not isinstance(payload, dict):
        raise SitePackageError(f"site package file must contain a JSON object: {path}")
    return payload


def ensure_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(content, encoding="utf-8")


def write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def path_is_under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def migrations_source() -> str:
    return (
        "from __future__ import annotations\n\n"
        "def migration_plan() -> dict[str, object]:\n"
        "    return {\n"
        "        'profile': 'site-ai-migration-plan-v1',\n"
        "        'production_data_action': 'none',\n"
        "        'recrawl_needed': False,\n"
        "        'custom_tables': [],\n"
        "    }\n"
    )


def autonomous_daemon_source() -> str:
    return (
        "from __future__ import annotations\n\n"
        "def autonomous_plan() -> dict[str, object]:\n"
        "    return {\n"
        "        'profile': 'site-ai-autonomous-daemon-plan-v1',\n"
        "        'enabled': True,\n"
        "        'requires_review_before_start': True,\n"
        "        'owns_queue': True,\n"
        "    }\n\n"
        "def run_once() -> dict[str, object]:\n"
        "    return {'status': 'idle', 'reason': 'no_autonomous_queue_item'}\n"
    )


__all__ = [
    "QUALITY_CASES_PATH",
    "autonomous_daemon_source",
    "ensure_global_assets",
    "ensure_package_dirs",
    "ensure_text",
    "migrations_source",
    "path_is_under",
    "read_json",
    "remove_retired_shared_artifacts",
    "write_json",
    "write_text",
]
