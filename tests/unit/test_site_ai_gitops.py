from __future__ import annotations

import subprocess

from webarchiver.site_ai.gitops import approved_package_runtime_status, package_diff_summary, snapshot_candidate_package, tag_approved_package


def test_site_ai_gitops_commits_tags_and_diffs_package(tmp_path) -> None:
    repo = tmp_path / "repo"
    package = repo / "scripts" / "site_packages" / "example.com"
    package.mkdir(parents=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    (package / "manifest.json").write_text('{"status":"staging"}\n', encoding="utf-8")

    snapshot = snapshot_candidate_package(package_path=str(package), apex_hostname="example.com", package_id=7)
    tagged = tag_approved_package(package_path=str(package), apex_hostname="example.com", package_id=7)
    approved_status = approved_package_runtime_status(package_path=str(package), approved_tag=str(tagged["approved_tag"]))
    (package / "manifest.json").write_text('{"status":"candidate"}\n', encoding="utf-8")
    diff = package_diff_summary(package_path=str(package), base_ref=str(tagged["approved_tag"]))

    assert snapshot["managed"] is True
    assert snapshot["commit"]
    assert tagged["approved_tag"] == "site-ai/example.com/approved/7"
    assert tagged["tagged"] is True
    assert approved_status["runtime_approved"] is True
    assert approved_package_runtime_status(package_path=str(package), approved_tag=str(tagged["approved_tag"]))["runtime_approved"] is False
    assert "manifest.json" in "\n".join(diff["name_status"])


def _git(repo, *args: str) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)
