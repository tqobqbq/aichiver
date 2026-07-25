from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import subprocess
from pathlib import Path

import pytest

from webarchiver.site_ai.gitops import (
    PackageGitError,
    PackageGitRefConflict,
    discard_prepared_package_commit,
    package_diff_summary,
    package_git_baseline,
    prepare_approval_package_commit,
    publish_prepared_package_commit,
    snapshot_review_package,
)


def test_ignored_package_is_prepared_from_unborn_repo_without_touching_head_or_index(
    tmp_path: Path,
) -> None:
    repo, package = _repo(tmp_path)
    (repo / ".gitignore").write_text("site_packages/\n", encoding="utf-8")
    (package / "manifest.json").write_text('{"status":"candidate"}\n', encoding="utf-8")
    _git(repo, "add", ".gitignore")
    index_before = _index_bytes(repo)
    assert index_before is not None

    prepared = prepare_approval_package_commit(
        package_path=str(package),
        apex_hostname="example.com",
        package_id=7,
    )

    assert prepared is not None
    assert _ref(repo, prepared.prepared_ref) == prepared.commit
    assert _show(repo, prepared.commit, "site_packages/7/manifest.json") == '{"status":"candidate"}\n'
    assert _ref(repo, "HEAD") is None
    assert _index_bytes(repo) == index_before

    publish_prepared_package_commit(prepared)

    assert _ref(repo, prepared.final_ref) == prepared.commit
    assert _ref(repo, prepared.prepared_ref) is None
    assert _ref(repo, "HEAD") is None
    assert _index_bytes(repo) == index_before


def test_package_deletion_is_exactly_recorded_in_next_commit(tmp_path: Path) -> None:
    repo, package = _repo(tmp_path)
    (package / "manifest.json").write_text("manifest\n", encoding="utf-8")
    retired = package / "retired.py"
    retired.write_text("retired\n", encoding="utf-8")
    first = prepare_approval_package_commit(
        package_path=str(package),
        apex_hostname="example.com",
        package_id=7,
    )
    assert first is not None
    publish_prepared_package_commit(first)
    retired.unlink()

    second = prepare_approval_package_commit(
        package_path=str(package),
        apex_hostname="example.com",
        package_id=7,
    )

    assert second is not None
    publish_prepared_package_commit(second)
    names = _git(repo, "ls-tree", "-r", "--name-only", second.commit).stdout.splitlines()
    assert "site_packages/7/manifest.json" in names
    assert "site_packages/7/retired.py" not in names


def test_approval_refuses_a_missing_package_directory(tmp_path: Path) -> None:
    _repo_root, package = _repo(tmp_path)
    package.rmdir()

    with pytest.raises(PackageGitError, match="existing directory"):
        prepare_approval_package_commit(
            package_path=str(package),
            apex_hostname="example.com",
            package_id=7,
        )


def test_final_ref_cas_cannot_overwrite_a_newer_package_commit(tmp_path: Path) -> None:
    repo, package = _repo(tmp_path)
    manifest = package / "manifest.json"
    manifest.write_text("base\n", encoding="utf-8")
    base = prepare_approval_package_commit(
        package_path=str(package), apex_hostname="example.com", package_id=7
    )
    assert base is not None
    publish_prepared_package_commit(base)

    manifest.write_text("older worker\n", encoding="utf-8")
    older = prepare_approval_package_commit(
        package_path=str(package), apex_hostname="example.com", package_id=7
    )
    assert older is not None
    manifest.write_text("newer worker\n", encoding="utf-8")
    newer = prepare_approval_package_commit(
        package_path=str(package), apex_hostname="example.com", package_id=7
    )
    assert newer is not None

    publish_prepared_package_commit(newer)
    with pytest.raises(PackageGitRefConflict):
        publish_prepared_package_commit(older)

    assert _ref(repo, newer.final_ref) == newer.commit
    assert _ref(repo, newer.prepared_ref) is None
    assert _ref(repo, older.prepared_ref) == older.commit
    discard_prepared_package_commit(older)


def test_private_indexes_are_unique_and_real_index_never_locks(tmp_path: Path) -> None:
    repo, package = _repo(tmp_path)
    (package / "manifest.json").write_text("candidate\n", encoding="utf-8")
    index_before = _index_bytes(repo)

    def prepare(package_id: int):
        return prepare_approval_package_commit(
            package_path=str(package),
            apex_hostname="example.com",
            package_id=package_id,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        prepared = list(executor.map(prepare, (7, 8)))

    assert all(item is not None for item in prepared)
    assert _index_bytes(repo) == index_before
    assert not (repo / ".git" / "index.lock").exists()
    for item in prepared:
        assert item is not None
        assert _ref(repo, item.prepared_ref) == item.commit
        discard_prepared_package_commit(item)


def test_review_copy_on_write_temporary_files_are_never_committed(
    tmp_path: Path,
) -> None:
    repo, package = _repo(tmp_path)
    reviews = package / "reviews"
    reviews.mkdir()
    (package / "manifest.json").write_text("candidate\n", encoding="utf-8")
    (reviews / "review_history.jsonl").write_text("{}\n", encoding="utf-8")
    (reviews / ".review_history.deadbeef.tmp").write_text("partial", encoding="utf-8")

    result = snapshot_review_package(
        package_path=str(package),
        apex_hostname="example.com",
        package_id=7,
    )

    names = _git(repo, "ls-tree", "-r", "--name-only", str(result["commit"])).stdout.splitlines()
    assert "site_packages/7/reviews/review_history.jsonl" in names
    assert "site_packages/7/reviews/.review_history.deadbeef.tmp" not in names
    assert _ref(repo, "HEAD") is None
    assert _ref(repo, "refs/webarchiver/site-ai/reviews/7") == result["commit"]


def test_site_ai_git_baseline_and_diff_are_read_only(tmp_path: Path) -> None:
    repo, package = _repo(tmp_path)
    manifest = package / "manifest.json"
    manifest.write_text("candidate\n", encoding="utf-8")
    prepared = prepare_approval_package_commit(
        package_path=str(package), apex_hostname="example.com", package_id=7
    )
    assert prepared is not None
    publish_prepared_package_commit(prepared)
    manifest.write_text("changed\n", encoding="utf-8")
    index_before = _index_bytes(repo)

    baseline = package_git_baseline(package_path=str(package))
    diff = package_diff_summary(package_path=str(package), base_ref=prepared.commit)

    assert baseline["managed"] is True
    assert baseline["commit"] is None
    assert baseline["status"]
    assert "manifest.json" in "\n".join(diff["name_status"])
    assert _index_bytes(repo) == index_before
    assert _ref(repo, "HEAD") is None


def _repo(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    package = repo / "site_packages" / "7"
    package.mkdir(parents=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    return repo, package


def _index_bytes(repo: Path) -> bytes | None:
    path = repo / ".git" / "index"
    return path.read_bytes() if path.exists() else None


def _ref(repo: Path, ref: str) -> str | None:
    result = _git(repo, "rev-parse", "--verify", "--quiet", ref, check=False)
    return result.stdout.strip() if result.returncode == 0 else None


def _show(repo: Path, commit: str, path: str) -> str:
    return _git(repo, "show", f"{commit}:{path}").stdout


def _git(
    repo: Path,
    *args: str,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    repo.mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=check,
        capture_output=True,
        text=True,
    )
