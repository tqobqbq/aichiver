from __future__ import annotations

from pathlib import Path

import pytest

from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.source.workspaces import (
    CandidateWorkspaceError,
    CandidateWorkspaceStore,
)


def _store(tmp_path: Path) -> CandidateWorkspaceStore:
    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    return CandidateWorkspaceStore(
        PackageLayout(
            state_root=tmp_path / "state",
            default_package_root=default,
            project_root=project,
        )
    )


def test_workspace_is_an_epoch_private_writable_copy(tmp_path: Path) -> None:
    store = _store(tmp_path)
    source = tmp_path / "source"
    source.mkdir()
    source.joinpath("router.py").write_text("old\n", encoding="utf-8")
    source.joinpath("bin").mkdir()
    executable = source / "bin" / "tool"
    executable.write_text("#!/bin/sh\n", encoding="utf-8")
    executable.chmod(0o500)

    workspace = store.prepare(job_id=7, claim_epoch=2, source=source)
    workspace.joinpath("router.py").write_text("new\n", encoding="utf-8")

    assert source.joinpath("router.py").read_text(encoding="utf-8") == "old\n"
    assert workspace.joinpath("router.py").read_text(encoding="utf-8") == "new\n"
    assert workspace.joinpath("bin", "tool").stat().st_mode & 0o100
    assert store.prepare(job_id=7, claim_epoch=2, source=None) == workspace


def test_takeover_removes_only_prior_claim_directories(tmp_path: Path) -> None:
    store = _store(tmp_path)
    for epoch in (1, 2, 3):
        store.prepare(job_id=7, claim_epoch=epoch, source=None)

    assert store.discard_other_claims(7, keep_claim_epoch=3) == (1, 2)
    assert not store.layout.candidate_claim("7", 1).exists()
    assert not store.layout.candidate_claim("7", 2).exists()
    assert store.layout.candidate_workspace("7", 3).is_dir()


def test_workspace_store_rejects_noncanonical_claim_entries(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.prepare(job_id=7, claim_epoch=2, source=None)
    malformed = store.layout.candidate("7") / "claims" / "01"
    malformed.mkdir()

    with pytest.raises(CandidateWorkspaceError, match="claim epoch"):
        store.discard_other_claims(7, keep_claim_epoch=2)
