from __future__ import annotations

import subprocess

from webarchiver.site_ai.gitops import package_diff_summary, package_git_baseline, snapshot_candidate_package


def test_site_ai_gitops_commits_and_diffs_package(tmp_path) -> None:
    repo = tmp_path / "repo"
    package = repo / "scripts" / "site_packages" / "example.com"
    package.mkdir(parents=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    (package / "manifest.json").write_text('{"status":"staging"}\n', encoding="utf-8")

    snapshot = snapshot_candidate_package(package_path=str(package), apex_hostname="example.com", package_id=7)
    (package / "manifest.json").write_text('{"status":"candidate"}\n', encoding="utf-8")
    diff = package_diff_summary(package_path=str(package), base_ref=str(snapshot["commit"]))

    assert snapshot["managed"] is True
    assert snapshot["commit"]
    assert "manifest.json" in "\n".join(diff["name_status"])


def test_site_ai_git_baseline_does_not_commit(tmp_path) -> None:
    repo = tmp_path / "repo"
    package = repo / "scripts" / "site_packages" / "example.com"
    package.mkdir(parents=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    (package / "manifest.json").write_text('{"status":"staging"}\n', encoding="utf-8")

    baseline = package_git_baseline(package_path=str(package))
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "-q", "--verify", "HEAD"], capture_output=True, text=True)

    assert baseline["managed"] is True
    assert baseline["commit"] is None
    assert baseline["status"]
    assert head.returncode != 0


def _git(repo, *args: str) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)
