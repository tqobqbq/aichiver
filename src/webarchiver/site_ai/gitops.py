from __future__ import annotations

import re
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


def tag_reviewed_package(*, package_path: str, apex_hostname: str, package_id: int, label: str) -> dict[str, object]:
    snapshot = snapshot_candidate_package(
        package_path=package_path,
        apex_hostname=apex_hostname,
        package_id=package_id,
        message=f"Record site AI production review for {apex_hostname} #{package_id}",
    )
    commit = snapshot.get("commit")
    if not snapshot.get("managed") or not isinstance(commit, str) or not commit:
        return snapshot
    root = _git_root(package_path)
    if root is None:
        return {"managed": False, "reason": "not_in_git_worktree"}
    tag = reviewed_tag_name(apex_hostname=apex_hostname, package_id=package_id, label=label)
    existing = _git(root, "rev-parse", "-q", "--verify", f"refs/tags/{tag}", check=False)
    if existing.returncode == 0 and existing.stdout.strip() != commit:
        tag = reviewed_tag_name(apex_hostname=apex_hostname, package_id=package_id, label=f"{label}-{commit[:12]}")
    created = _git(root, "tag", tag, commit, check=False)
    if created.returncode != 0:
        verified = _git(root, "rev-parse", "-q", "--verify", f"{tag}^{{commit}}", check=False)
        if verified.returncode != 0 or verified.stdout.strip() != commit:
            return {
                **snapshot,
                "approved_tag": tag,
                "tagged": False,
                "error": _compact_error(created),
            }
    return {
        **snapshot,
        "approved_tag": tag,
        "approved_commit": commit,
        "tagged": True,
    }


def approved_package_runtime_status(*, package_path: str, approved_tag: str | None) -> dict[str, object]:
    context = _git_context(package_path)
    if context is None:
        return {"managed": False, "reason": "not_in_git_worktree"}
    root, relative = context
    relatives = _managed_relatives(root, relative)
    if not approved_tag:
        return {"managed": True, "runtime_approved": False, "reason": "missing_approved_git_tag", "path": relative}
    verified = _git(root, "rev-parse", "-q", "--verify", f"{approved_tag}^{{commit}}", check=False)
    if verified.returncode != 0:
        return {
            "managed": True,
            "runtime_approved": False,
            "reason": "approved_git_tag_not_found",
            "approved_git_tag": approved_tag,
            "path": relative,
        }
    tag_tree = _managed_tree_hashes(root, approved_tag, relatives)
    current_tree = _managed_tree_hashes(root, "HEAD", relatives)
    dirty = _git(root, "status", "--porcelain", "--", *relatives).stdout.strip().splitlines()
    runtime_approved = bool(tag_tree and current_tree and tag_tree == current_tree and not dirty)
    return {
        "managed": True,
        "runtime_approved": runtime_approved,
        "reason": "approved_tree_matches" if runtime_approved else "approved_tree_mismatch",
        "approved_git_tag": approved_tag,
        "approved_commit": verified.stdout.strip(),
        "approved_tree": tag_tree,
        "current_tree": current_tree,
        "dirty": dirty,
        "path": relative,
        "managed_paths": relatives,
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


def _tree_hash(root: Path, rev_path: str) -> str | None:
    result = _git(root, "rev-parse", "-q", "--verify", rev_path, check=False)
    return result.stdout.strip() if result.returncode == 0 else None


def _managed_tree_hashes(root: Path, rev: str, relatives: list[str]) -> dict[str, str] | None:
    hashes: dict[str, str] = {}
    for relative in relatives:
        tree_hash = _tree_hash(root, f"{rev}:{relative}")
        if tree_hash is None:
            return None
        hashes[relative] = tree_hash
    return hashes


def approved_tag_name(*, apex_hostname: str, package_id: int) -> str:
    safe_apex = re.sub(r"[^a-z0-9.-]+", "-", apex_hostname.lower()).strip(".-") or "unknown"
    return f"site-ai/{safe_apex}/approved/{package_id}"


def reviewed_tag_name(*, apex_hostname: str, package_id: int, label: str) -> str:
    safe_apex = re.sub(r"[^a-z0-9.-]+", "-", apex_hostname.lower()).strip(".-") or "unknown"
    return f"site-ai/{safe_apex}/approved-review/{package_id}/{_safe_tag_component(label)}"


def _safe_tag_component(value: str) -> str:
    text = re.sub(r"[^a-zA-Z0-9._-]+", "-", str(value or "").strip()).strip(".-_")
    return text or "review"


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
