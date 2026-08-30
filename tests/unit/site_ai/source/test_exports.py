from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from threading import Event
import time

import pytest

import aichiver.site_ai.source.exports as exports_module
from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.source.exports import CommitExportStore
from aichiver.site_ai.source.repository import PackageRepository
from aichiver.site_ai.source.workspaces import CandidateWorkspaceStore


def _committed_export_store(
    tmp_path: Path,
) -> tuple[PackageLayout, PackageRepository, CommitExportStore, str]:
    project = tmp_path / "project"
    default = project / "scripts/site_packages/0"
    default.mkdir(parents=True)
    layout = PackageLayout(
        tmp_path / "state",
        default,
        project_root=project,
    )
    repository = PackageRepository(layout)
    repository.ensure()
    workspace = CandidateWorkspaceStore(layout).prepare(
        job_id=1,
        claim_epoch=1,
        source=None,
    )
    workspace.joinpath("router.py").write_bytes(b"exact revision\n")
    commit = repository.commit_candidate(
        package_id=7,
        job_id=1,
        claim_epoch=1,
        expected_current=None,
        base_commit=None,
    ).commit_oid
    repository.retain_revision(7, commit)
    return layout, repository, CommitExportStore(layout, repository), commit


def test_materialize_reuses_one_commit_addressed_read_only_export(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout, repository, exports, commit = _committed_export_store(tmp_path)

    first = exports.materialize(package_id=7, commit_oid=commit)
    assert first.source == layout.release(7, commit)
    assert first.revision == commit
    assert first.source.joinpath("router.py").read_bytes() == b"exact revision\n"
    assert first.source.stat().st_mode & 0o222 == 0
    assert first.source.joinpath("router.py").stat().st_mode & 0o222 == 0

    monkeypatch.setattr(
        repository,
        "export_commit",
        lambda *_args, **_kwargs: pytest.fail("existing export was rebuilt"),
    )
    assert exports.materialize(package_id=7, commit_oid=commit) == first
    assert exports.locate(package_id=7, commit_oid=commit) == first
    assert exports.package_ids() == (7,)
    assert exports.revisions(7) == (commit,)


def test_discard_detaches_before_deletion_so_a_rebuild_cannot_be_removed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _layout, _repository, exports, commit = _committed_export_store(tmp_path)
    exports.materialize(package_id=7, commit_oid=commit)
    deletion_started = Event()
    allow_deletion = Event()
    discard_staged = exports_module._discard_staged

    def pause_after_detach(path: Path) -> None:
        deletion_started.set()
        assert allow_deletion.wait(timeout=10)
        discard_staged(path)

    monkeypatch.setattr(exports_module, "_discard_staged", pause_after_detach)
    with ThreadPoolExecutor(max_workers=2) as pool:
        discarded = pool.submit(exports.discard, package_id=7, commit_oid=commit)
        assert deletion_started.wait(timeout=10)
        rebuilt = exports.materialize(package_id=7, commit_oid=commit)
        allow_deletion.set()
        assert discarded.result(timeout=10) is True

    assert rebuilt.source.joinpath("router.py").read_bytes() == b"exact revision\n"
    assert exports.locate(package_id=7, commit_oid=commit) == rebuilt


def test_cleanup_transients_removes_only_old_owned_crash_names(
    tmp_path: Path,
) -> None:
    layout, _repository, exports, commit = _committed_export_store(tmp_path)
    package_root = layout.package_releases(7)
    package_root.mkdir()
    old_export = package_root / f".{commit}.{'a' * 32}.staging"
    old_export.mkdir()
    old_export.joinpath("partial").write_bytes(b"partial")
    fresh_export = package_root / f".{commit}.{'b' * 32}.staging"
    fresh_export.mkdir()
    old_discard = layout.export_staging / (
        f"discard-7-{commit}-{'c' * 32}"
    )
    old_discard.mkdir()
    unknown = layout.export_staging / "operator-owned"
    unknown.write_bytes(b"keep")
    old = time.time() - 60
    os.utime(old_export, (old, old))
    os.utime(old_discard, (old, old))

    removed = exports.cleanup_transients(minimum_age_seconds=30)

    assert removed == tuple(sorted((old_export, old_discard)))
    assert not old_export.exists()
    assert not old_discard.exists()
    assert fresh_export.is_dir()
    assert unknown.read_bytes() == b"keep"

