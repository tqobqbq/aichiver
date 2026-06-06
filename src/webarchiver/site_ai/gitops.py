from __future__ import annotations

import subprocess
from pathlib import Path


def snapshot_candidate_package(
    *,
    package_path: str,
    apex_hostname: str,
    package_id: int,
    message: str | None = None,
) -> dict[str, object]:
    context = _git_context(package_path)
    if context is None:
        return {"managed": False, "reason": "not_in_git_worktree"}
    root, relative = context
    relatives = _managed_relatives(root, relative)
    status_before = _git(root, "status", "--porcelain", "--", *relatives).stdout.strip()
    if status_before:
        _git(root, "add", "--", *relatives)
        commit = _git(
            root,
            "commit",
            "-m",
            message or f"Generate site AI package for {apex_hostname} #{package_id}",
            "--",
            *relatives,
            check=False,
        )
        if commit.returncode != 0:
            return {
                "managed": True,
                "committed": False,
                "error": _compact_error(commit),
                "path": relative,
                "managed_paths": relatives,
            }
    return {
        "managed": True,
        "committed": bool(status_before),
        "commit": _head_commit(root),
        "path": relative,
        "managed_paths": relatives,
    }


def package_git_baseline(*, package_path: str) -> dict[str, object]:
    context = _git_context(package_path)
    if context is None:
        return {"managed": False, "reason": "not_in_git_worktree"}
    root, relative = context
    relatives = _managed_relatives(root, relative)
    status = _git(root, "status", "--porcelain", "--", *relatives).stdout.strip().splitlines()
    return {
        "managed": True,
        "commit": _head_commit(root),
        "path": relative,
        "managed_paths": relatives,
        "status": status,
    }


def package_diff_summary(*, package_path: str, base_ref: str | None) -> dict[str, object]:
    context = _git_context(package_path)
    if context is None:
        return {"managed": False, "reason": "not_in_git_worktree"}
    root, relative = context
    relatives = _managed_relatives(root, relative)
    if not base_ref:
        status = _git(root, "status", "--porcelain", "--", *relatives).stdout.strip().splitlines()
        return {"managed": True, "base_ref": None, "path": relative, "managed_paths": relatives, "status": status}
    verified = _git(root, "rev-parse", "-q", "--verify", base_ref, check=False)
    if verified.returncode != 0:
        return {"managed": True, "base_ref": base_ref, "path": relative, "managed_paths": relatives, "error": "base_ref_not_found"}
    stat = _git(root, "diff", "--stat", base_ref, "--", *relatives).stdout.strip()
    names = _git(root, "diff", "--name-status", base_ref, "--", *relatives).stdout.strip().splitlines()
    return {"managed": True, "base_ref": base_ref, "path": relative, "managed_paths": relatives, "stat": stat, "name_status": names}


def _git_context(package_path: str) -> tuple[Path, str] | None:
    root = _git_root(package_path)
    if root is None:
        return None
    path = Path(package_path).resolve(strict=False)
    try:
        relative = path.relative_to(root).as_posix()
    except ValueError:
        return None
    return root, relative


def _git_root(path: str) -> Path | None:
    result = subprocess.run(
        ["git", "-C", str(Path(path).resolve(strict=False)), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    return Path(result.stdout.strip()).resolve(strict=False)


def _managed_relatives(root: Path, package_relative: str) -> list[str]:
    values = [package_relative]
    parent = str(Path(package_relative).parent)
    for name in ("global_prompt.md", "global_notes.md"):
        relative = (Path(parent) / name).as_posix()
        if (root / relative).exists() and relative not in values:
            values.append(relative)
    return values


def _head_commit(root: Path) -> str | None:
    result = _git(root, "rev-parse", "HEAD", check=False)
    return result.stdout.strip() if result.returncode == 0 else None


def _git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=check)


def _compact_error(result: subprocess.CompletedProcess[str]) -> str:
    return (result.stderr or result.stdout or "").strip()[:500]
