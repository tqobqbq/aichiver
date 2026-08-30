from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
import subprocess
import sys

import pytest

import aichiver.site_ai.source.repository.maintenance as repository_maintenance_module
import aichiver.site_ai.source.repository.process as repository_process_module
import aichiver.site_ai.source.repository.refs as repository_refs_module
from aichiver.site_ai.package.errors import SitePackageError
from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.source.repository import (
    GitMaintenanceStatus,
    PackageRepository,
    PackageRepositoryError,
    PackageRepositoryTimeout,
    repository_operation_lock,
)
from aichiver.site_ai.source.workspaces import CandidateWorkspaceStore


def _store(tmp_path: Path) -> tuple[PackageLayout, PackageRepository]:
    project = tmp_path / "project"
    default = project / "scripts/site_packages/0"
    default.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=default,
        project_root=project,
    )
    repository = PackageRepository(layout)
    repository.ensure()
    return layout, repository


def _commit(
    repository: PackageRepository,
    *,
    package_id: int,
    job_id: str,
    payload: bytes,
) -> str:
    workspace = CandidateWorkspaceStore(repository.layout).prepare(
        job_id=job_id,
        claim_epoch=1,
        source=None,
    )
    workspace.joinpath("router.py").write_bytes(payload)
    return repository.commit_candidate(
        package_id=package_id,
        job_id=job_id,
        claim_epoch=1,
        expected_current=None,
        base_commit=None,
    ).commit_oid


def _git_object_exists(
    layout: PackageLayout,
    oid: str,
    *,
    kind: str,
) -> bool:
    result = subprocess.run(
        [
            "git",
            f"--git-dir={layout.repository}",
            "cat-file",
            "-e",
            f"{oid}^{{{kind}}}",
        ],
        check=False,
        capture_output=True,
    )
    return result.returncode == 0


def test_missing_repository_ready_marker_recovers_across_instances(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=default,
        project_root=project,
    )
    repository = PackageRepository(layout)
    sync_tree = repository_maintenance_module.sync_directory_tree_durably
    attempts = 0

    def lose_first_barrier(path: Path) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise SitePackageError("simulated repository fsync failure")
        sync_tree(path)

    monkeypatch.setattr(
        repository_maintenance_module,
        "sync_directory_tree_durably",
        lose_first_barrier,
    )
    with pytest.raises(PackageRepositoryError, match="could not be synchronized"):
        repository.ensure()
    assert layout.repository.is_dir()
    assert not layout.repository_ready.exists()

    PackageRepository(layout).ensure()
    assert attempts == 2
    assert layout.repository_ready.is_file()


def test_every_git_subprocess_has_separate_configurable_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=default,
        project_root=project,
    )
    observed: list[float] = []

    class TimedOutProcess:
        pid = 12345

        def communicate(self, *, input, timeout):
            del input
            observed.append(timeout)
            raise repository_process_module.subprocess.TimeoutExpired("git", timeout)

    monkeypatch.setattr(
        repository_process_module.subprocess,
        "Popen",
        lambda *_args, **_kwargs: TimedOutProcess(),
    )
    repository = PackageRepository(layout, git_timeout_seconds=0.25)
    monkeypatch.setattr(
        repository,
        "_terminate_process_group",
        lambda _process: None,
    )

    with pytest.raises(PackageRepositoryTimeout, match="Git deadline"):
        repository.ensure()
    assert observed == [0.25]


def test_package_repository_ignores_ambient_git_namespace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GIT_NAMESPACE", "ambient-shadow")
    layout, repository = _store(tmp_path)
    commit = _commit(
        repository,
        package_id=15,
        job_id="namespace",
        payload=b"canonical ref",
    )

    monkeypatch.delenv("GIT_NAMESPACE")
    clean_process_view = PackageRepository(layout)
    assert clean_process_view.candidate_commit("namespace", 1) == commit


def test_repository_ensure_removes_only_canonical_stale_managed_ref_locks(
    tmp_path: Path,
) -> None:
    layout, _repository = _store(tmp_path)
    ref_parent = layout.repository / "refs/jobs/stale-lock/1"
    ref_parent.mkdir(parents=True)
    current_lock = ref_parent / "current.lock"
    current_lock.write_bytes(b"stale")
    packed_lock = layout.repository / "packed-refs.lock"
    packed_lock.write_bytes(b"stale")

    PackageRepository(layout).ensure()
    assert not current_lock.exists()
    assert not packed_lock.exists()

    invalid = ref_parent / "unexpected.lock"
    invalid.write_bytes(b"do not guess")
    with pytest.raises(PackageRepositoryError, match="invalid managed Git ref lock"):
        PackageRepository(layout).ensure()
    assert invalid.read_bytes() == b"do not guess"


def test_stale_ref_lock_cleanup_retries_directory_barrier_after_unlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout, _repository = _store(tmp_path)
    ref_parent = layout.repository / "refs/jobs/retry-lock/1"
    ref_parent.mkdir(parents=True)
    stale = ref_parent / "current.lock"
    stale.write_bytes(b"stale")
    synchronize = repository_refs_module.sync_directory_durably
    failed = False

    def fail_once(path: Path) -> None:
        nonlocal failed
        if path == ref_parent and not failed:
            failed = True
            raise SitePackageError("simulated stale-lock parent fsync failure")
        synchronize(path)

    monkeypatch.setattr(
        repository_refs_module,
        "sync_directory_durably",
        fail_once,
    )
    repository = PackageRepository(layout)
    with pytest.raises(PackageRepositoryError, match="could not be synchronized"):
        repository.ensure()
    assert not stale.exists()

    repository.ensure()


def test_delayed_maintenance_respects_due_marker_and_unreachable_grace(
    tmp_path: Path,
) -> None:
    layout, repository = _store(tmp_path)
    commit = _commit(
        repository,
        package_id=30,
        job_id="reachable",
        payload=b"reachable",
    )
    repository.retain_revision(30, commit)
    repository.delete_job_claim_refs("reachable")
    with repository_operation_lock(layout, exclusive=False):
        orphan = (
            repository._git(
                "hash-object",
                "-w",
                "--stdin",
                input_bytes=b"young orphan",
            )
            .stdout.decode("ascii")
            .strip()
        )

    started = datetime.now(UTC)
    first = repository.maybe_maintain(
        now=started,
        min_interval=timedelta(days=1),
        unreachable_grace=timedelta(days=14),
    )
    assert first.status is GitMaintenanceStatus.COMPLETED
    assert _git_object_exists(layout, orphan, kind="blob")

    skipped = repository.maybe_maintain(
        now=started + timedelta(hours=1),
        min_interval=timedelta(days=1),
        unreachable_grace=timedelta(days=14),
    )
    assert skipped.status is GitMaintenanceStatus.NOT_DUE

    expired = repository.maybe_maintain(
        now=started + timedelta(days=15),
        min_interval=timedelta(days=1),
        unreachable_grace=timedelta(days=14),
    )
    assert expired.status is GitMaintenanceStatus.COMPLETED
    assert not _git_object_exists(layout, orphan, kind="blob")
    assert _git_object_exists(layout, commit, kind="commit")


def test_repository_ensure_cleans_only_strict_crash_temporaries(
    tmp_path: Path,
) -> None:
    layout, repository = _store(tmp_path)
    stale_ready = layout.state_root / ".repository.ready.0123456789abcdef.tmp"
    stale_maintenance = (
        layout.state_root / ".repository.maintenance.fedcba9876543210.tmp"
    )
    stale_ready.write_bytes(b"partial")
    stale_maintenance.write_bytes(b"partial")

    PackageRepository(layout).ensure()
    assert not stale_ready.exists()
    assert not stale_maintenance.exists()

    invalid = layout.state_root / ".repository.ready.not-canonical.tmp"
    invalid.write_bytes(b"do not guess")
    with pytest.raises(PackageRepositoryError, match="invalid.*temporary"):
        PackageRepository(layout).ensure()
    assert invalid.read_bytes() == b"do not guess"


def test_maintenance_timeout_reaps_group_and_next_run_recovers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout, repository = _store(tmp_path)
    original_command = repository._gc_command
    script = (
        "from pathlib import Path; import subprocess, sys, time; "
        f"root=Path({str(layout.repository)!r}); "
        "(root/'packed-refs.lock').write_bytes(b'stale'); "
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
        "time.sleep(60)"
    )
    monkeypatch.setattr(
        repository,
        "_gc_command",
        lambda _cutoff: (sys.executable, "-c", script),
    )
    repository.git_timeout_seconds = 1.0
    now = datetime.now(UTC)

    with pytest.raises(PackageRepositoryTimeout, match="maintenance exceeded"):
        repository.maybe_maintain(
            now=now,
            min_interval=timedelta(0),
        )
    assert not (layout.repository / "packed-refs.lock").exists()
    assert not repository._maintenance_marker.exists()

    monkeypatch.setattr(repository, "_gc_command", original_command)
    repository.git_timeout_seconds = 30.0
    recovered = repository.maybe_maintain(
        now=now + timedelta(minutes=1),
        min_interval=timedelta(0),
    )
    assert recovered.status is GitMaintenanceStatus.COMPLETED
