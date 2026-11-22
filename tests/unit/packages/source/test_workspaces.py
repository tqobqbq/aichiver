from __future__ import annotations

from pathlib import Path


def test_workspace_is_a_workflow_private_writable_copy(store, tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.joinpath("bin").mkdir(parents=True)
    source.joinpath("router.py").write_text("old\n")
    executable = source / "bin" / "tool"
    executable.write_text("#!/bin/sh\n")
    executable.chmod(0o500)

    workspace = store.workspaces.prepare(job_id=7, source=source)
    workspace.joinpath("router.py").write_text("new\n")

    assert source.joinpath("router.py").read_text() == "old\n"
    assert workspace.joinpath("bin", "tool").stat().st_mode & 0o100
    assert store.workspaces.prepare(job_id=7, source=None) == workspace


def test_repeated_prepare_preserves_interrupted_edits(store) -> None:
    previous = store.workspaces.prepare(job_id=7, source=None)
    previous.joinpath("pixiv.py").write_text("model edits\n")

    resumed = store.workspaces.prepare(job_id=7, source=None)

    assert resumed == previous
    assert resumed.joinpath("pixiv.py").read_text() == "model edits\n"


def test_takeover_removes_only_other_claims(store) -> None:
    for epoch in (1, 2, 3):
        store.commit(7, epoch, {"router.py": b"candidate"})

    assert store.workspaces.discard_other_claims(7, keep_claim_epoch=3) == [1, 2]
    assert store.layout.candidate_workspace(7).is_dir()
    assert not store.layout.candidate_index(7, 1).exists()
    assert store.workspaces.job_ids() == [7]


def test_recovery_marker_survives_for_an_explicit_retry(store) -> None:
    assert not store.workspaces.recovery_available(7)
    store.workspaces.mark_recovery(7)
    assert store.workspaces.recovery_available(7)
    assert (store.layout.candidate(7) / "recovery").read_bytes() == b""
    assert store.workspaces.discard_job(7) is True
    assert not store.workspaces.recovery_available(7)
