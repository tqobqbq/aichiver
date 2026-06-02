from __future__ import annotations

import re
import subprocess
from pathlib import Path


def snapshot_candidate_package(*, package_path: str, apex_hostname: str, package_id: int) -> dict[str, object]:
    context = _git_context(package_path)
    if context is None:
        return {"managed": False, "reason": "not_in_git_worktree"}
    root, relative = context
    status_before = _git(root, "status", "--porcelain", "--", relative).stdout.strip()
    if status_before:
        _git(root, "add", "--", relative)
        commit = _git(
            root,
            "commit",
            "-m",
            f"Generate site AI package for {apex_hostname} #{package_id}",
            "--",
            relative,
            check=False,
        )
        if commit.returncode != 0:
            return {
                "managed": True,
                "committed": False,
                "error": _compact_error(commit),
                "path": relative,
            }
    return {
        "managed": True,
        "committed": bool(status_before),
        "commit": _head_commit(root),
        "path": relative,
    }


def tag_approved_package(*, package_path: str, apex_hostname: str, package_id: int) -> dict[str, object]:
    snapshot = snapshot_candidate_package(
        package_path=package_path,
        apex_hostname=apex_hostname,
        package_id=package_id,
    )
    if not snapshot.get("managed") or not snapshot.get("commit"):
        return snapshot
    root = _git_root(package_path)
    if root is None:
        return {"managed": False, "reason": "not_in_git_worktree"}
    tag = approved_tag_name(apex_hostname=apex_hostname, package_id=package_id)
    existing = _git(root, "rev-parse", "-q", "--verify", f"refs/tags/{tag}", check=False)
    if existing.returncode != 0:
        created = _git(root, "tag", tag, str(snapshot["commit"]), check=False)
        if created.returncode != 0:
            return {
                **snapshot,
                "approved_tag": tag,
                "tagged": False,
                "error": _compact_error(created),
            }
    return {
        **snapshot,
        "approved_tag": tag,
        "approved_commit": snapshot["commit"],
        "tagged": True,
    }


def package_diff_summary(*, package_path: str, base_ref: str | None) -> dict[str, object]:
    context = _git_context(package_path)
    if context is None:
        return {"managed": False, "reason": "not_in_git_worktree"}
    root, relative = context
    if not base_ref:
        status = _git(root, "status", "--porcelain", "--", relative).stdout.strip().splitlines()
        return {"managed": True, "base_ref": None, "path": relative, "status": status}
    verified = _git(root, "rev-parse", "-q", "--verify", base_ref, check=False)
    if verified.returncode != 0:
        return {"managed": True, "base_ref": base_ref, "path": relative, "error": "base_ref_not_found"}
    stat = _git(root, "diff", "--stat", base_ref, "--", relative).stdout.strip()
    names = _git(root, "diff", "--name-status", base_ref, "--", relative).stdout.strip().splitlines()
    return {"managed": True, "base_ref": base_ref, "path": relative, "stat": stat, "name_status": names}


def approved_tag_name(*, apex_hostname: str, package_id: int) -> str:
    safe_apex = re.sub(r"[^a-z0-9.-]+", "-", apex_hostname.lower()).strip(".-") or "unknown"
    return f"site-ai/{safe_apex}/approved/{package_id}"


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


def _head_commit(root: Path) -> str | None:
    result = _git(root, "rev-parse", "HEAD", check=False)
    return result.stdout.strip() if result.returncode == 0 else None


def _git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=check)


def _compact_error(result: subprocess.CompletedProcess[str]) -> str:
    return (result.stderr or result.stdout or "").strip()[:500]
