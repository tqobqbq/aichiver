from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from webarchiver.paths import site_packages_root_in
from webarchiver.script_runtime.loader import get_script_root


GLOBAL_ASSETS = {
    "global_prompt": Path("global_prompt.md"),
    "global_notes": Path("global_notes.md"),
}

PACKAGE_ASSETS = {
    "local_prompt": Path("prompts") / "local_prompt.md",
    "local_notes": Path("notes") / "local_notes.md",
    "route_notes": Path("notes") / "route_notes.md",
    "known_failures": Path("notes") / "known_failures.md",
}


def read_global_assets() -> dict[str, str]:
    root = _site_packages_root()
    return {key: _read_text(root / relative) for key, relative in GLOBAL_ASSETS.items()}


def write_global_asset(key: str, content: str) -> str:
    if key not in GLOBAL_ASSETS:
        raise ValueError(f"unsupported global asset: {key}")
    path = _site_packages_root() / GLOBAL_ASSETS[key]
    _write_text(path, content)
    return str(path)


def read_package_assets(package_path: str) -> dict[str, str]:
    root = Path(package_path)
    return {key: _read_text(root / relative) for key, relative in PACKAGE_ASSETS.items()}


def write_package_asset(package_path: str, key: str, content: str) -> str:
    if key not in PACKAGE_ASSETS:
        raise ValueError(f"unsupported package asset: {key}")
    path = Path(package_path) / PACKAGE_ASSETS[key]
    _write_text(path, content)
    return str(path)


def append_review_event(package_path: str, *, event: str, payload: dict[str, object]) -> None:
    path = Path(package_path) / "reviews" / "review_history.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {"event": event, "recorded_at": datetime.now(UTC).isoformat(), **payload}
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, sort_keys=True) + "\n")


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def _site_packages_root() -> Path:
    return site_packages_root_in(get_script_root())


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(content), encoding="utf-8")
