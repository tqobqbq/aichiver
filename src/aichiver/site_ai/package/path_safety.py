from __future__ import annotations

import shutil
from pathlib import Path


class PathSafetyError(RuntimeError):
    pass


def path_is_under(path: str | Path, root: str | Path) -> bool:
    resolved = Path(path).expanduser().resolve(strict=False)
    resolved_root = Path(root).expanduser().resolve(strict=False)
    try:
        resolved.relative_to(resolved_root)
    except ValueError:
        return False
    return True


def require_outside(path: str | Path, forbidden_root: str | Path, *, label: str = "path") -> Path:
    resolved = Path(path).expanduser().resolve(strict=False)
    root = Path(forbidden_root).expanduser().resolve(strict=False)
    if path_is_under(resolved, root):
        raise PathSafetyError(f"{label} must be outside repository root: {resolved}")
    return resolved


def resolve_under(root: str | Path, child: str | Path, *, label: str = "path") -> Path:
    resolved_root = Path(root).expanduser().resolve(strict=False)
    raw = Path(child).expanduser()
    candidate = raw.resolve(strict=False) if raw.is_absolute() else (resolved_root / raw).resolve(strict=False)
    if not path_is_under(candidate, resolved_root):
        raise PathSafetyError(f"{label} escapes root: {candidate}")
    return candidate


def assert_no_symlinks(root: str | Path, *, label: str = "tree") -> None:
    base = Path(root)
    if base.is_symlink():
        raise PathSafetyError(f"{label} contains a symlink: {base}")
    if not base.exists():
        return
    for path in base.rglob("*"):
        if path.is_symlink():
            raise PathSafetyError(f"{label} contains a symlink: {path}")


def tree_size_bytes(root: str | Path) -> int:
    assert_no_symlinks(root, label="draft")
    base = Path(root)
    if not base.exists():
        return 0
    total = 0
    for path in base.rglob("*"):
        if path.is_file():
            total += path.stat().st_size
    return total


def copytree_no_symlinks(source: str | Path, target: str | Path) -> None:
    assert_no_symlinks(source, label="source tree")
    shutil.copytree(source, target, symlinks=False)
