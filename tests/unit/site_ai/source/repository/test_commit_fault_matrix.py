from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
import shutil
import subprocess

import pytest

import aichiver.site_ai.source.repository.exports as repository_exports_module
import aichiver.site_ai.source.repository.refs as repository_refs_module
from aichiver.site_ai.package.errors import SitePackageError
from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.source.repository import (
    PackageRefConflict,
    PackageRepository,
    PackageRepositoryError,
)


def _layout(tmp_path: Path) -> PackageLayout:
    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    return PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=default,
        project_root=project,
    )


def _repository(
    tmp_path: Path,
    *,
    object_format: str | None = None,
) -> tuple[PackageLayout, PackageRepository]:
    layout = _layout(tmp_path)
    layout.ensure_directories()
    if object_format is not None:
        subprocess.run(
            [
                "git",
                "init",
                "--bare",
                "--quiet",
                f"--object-format={object_format}",
                str(layout.repository),
            ],
            check=True,
            capture_output=True,
        )
    repository = PackageRepository(layout)
    repository.ensure()
    return layout, repository


def _workspace(
    layout: PackageLayout,
    job_id: str,
    claim_epoch: int,
) -> Path:
    work = layout.candidate_workspace(job_id, claim_epoch)
    work.mkdir(parents=True)
    return work


def _commit(
    repository: PackageRepository,
    *,
    package_id: int,
    job_id: str,
    claim_epoch: int,
    expected_current: str | None = None,
    base_commit: str | None = None,
):
    return repository.commit_candidate(
        package_id=package_id,
        job_id=job_id,
        claim_epoch=claim_epoch,
        expected_current=expected_current,
        base_commit=base_commit,
    )


def _assert_no_export_transients(parent: Path, destination_name: str) -> None:
    assert tuple(parent.glob(f".{destination_name}.*")) == ()


def test_stale_private_index_lock_is_removed_before_claim_retry(
    tmp_path: Path,
) -> None:
    layout, repository = _repository(tmp_path)
    work = _workspace(layout, "stale-index", 1)
    (work / "router.py").write_text("revision = 1\n")
    index_lock = Path(str(layout.candidate_index("stale-index", 1)) + ".lock")
    index_lock.write_bytes(b"crash leftover")

    committed = _commit(
        repository,
        package_id=1,
        job_id="stale-index",
        claim_epoch=1,
    )

    assert repository.candidate_commit("stale-index", 1) == committed.commit_oid
    assert not index_lock.exists()


def test_candidate_ref_fsync_ack_unknown_is_read_back_and_resynchronized(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout, repository = _repository(tmp_path)
    work = _workspace(layout, "candidate-ack", 4)
    (work / "router.py").write_text("revision = 1\n")
    ref_parent = layout.repository / "refs/jobs/candidate-ack/4"
    synchronize = repository_refs_module.sync_directory_durably
    attempts = 0

    def fail_first_ref_parent_sync(path: Path) -> None:
        nonlocal attempts
        if path == ref_parent:
            attempts += 1
            if attempts == 1:
                raise SitePackageError("simulated candidate ref fsync ACK loss")
        synchronize(path)

    monkeypatch.setattr(
        repository_refs_module,
        "sync_directory_durably",
        fail_first_ref_parent_sync,
    )

    committed = _commit(
        repository,
        package_id=2,
        job_id="candidate-ack",
        claim_epoch=4,
    )

    assert attempts == 2
    assert repository.candidate_commit("candidate-ack", 4) == committed.commit_oid


@pytest.mark.parametrize("kind", ["best", "revision"])
def test_reachability_ref_fsync_ack_unknown_converges_to_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    layout, repository = _repository(tmp_path)
    work = _workspace(layout, "reachability-ack", 7)
    (work / "router.py").write_text("revision = 1\n")
    committed = _commit(
        repository,
        package_id=3,
        job_id="reachability-ack",
        claim_epoch=7,
    )
    ref_parent = (
        layout.repository / "refs/jobs/reachability-ack/7"
        if kind == "best"
        else layout.repository / "refs/packages/3/revisions"
    )
    synchronize = repository_refs_module.sync_directory_durably
    attempts = 0

    def fail_first_ref_parent_sync(path: Path) -> None:
        nonlocal attempts
        if path == ref_parent:
            attempts += 1
            if attempts == 1:
                raise SitePackageError("simulated reachability ref fsync ACK loss")
        synchronize(path)

    monkeypatch.setattr(
        repository_refs_module,
        "sync_directory_durably",
        fail_first_ref_parent_sync,
    )

    if kind == "best":
        result = repository.retain_best(
            job_id="reachability-ack",
            claim_epoch=7,
            commit_oid=committed.commit_oid,
            expected=None,
        )
        retained = repository.candidate_commit("reachability-ack", 7, kind="best")
        assert result == committed.commit_oid
    else:
        result = repository.retain_revision(3, committed.commit_oid)
        retained = repository.read_ref(result, require_commit=True)

    assert attempts == 2
    assert retained == committed.commit_oid


def test_claim_epoch_ref_isolation_prevents_old_claim_aba(
    tmp_path: Path,
) -> None:
    layout, repository = _repository(tmp_path)
    old_work = _workspace(layout, "epoch-aba", 1)
    (old_work / "router.py").write_text("revision = 1\n")
    old = _commit(
        repository,
        package_id=4,
        job_id="epoch-aba",
        claim_epoch=1,
    )

    current_work = _workspace(layout, "epoch-aba", 2)
    (current_work / "router.py").write_text("revision = 2\n")
    current = _commit(
        repository,
        package_id=4,
        job_id="epoch-aba",
        claim_epoch=2,
        base_commit=old.commit_oid,
    )

    (old_work / "router.py").write_text("stale claim revision\n")
    stale = _commit(
        repository,
        package_id=4,
        job_id="epoch-aba",
        claim_epoch=1,
        expected_current=old.commit_oid,
        base_commit=old.commit_oid,
    )

    assert stale.commit_oid not in {old.commit_oid, current.commit_oid}
    assert repository.candidate_commit("epoch-aba", 1) == stale.commit_oid
    assert repository.candidate_commit("epoch-aba", 2) == current.commit_oid
    assert repository.delete_job_claim_refs("epoch-aba", 1) == (
        layout.job_ref("epoch-aba", 1, "current"),
    )
    assert repository.candidate_commit("epoch-aba", 1) is None
    assert repository.candidate_commit("epoch-aba", 2) == current.commit_oid


def test_stale_expected_candidate_ref_cannot_overwrite_current(
    tmp_path: Path,
) -> None:
    layout, repository = _repository(tmp_path)
    work = _workspace(layout, "candidate-cas", 1)
    (work / "router.py").write_text("revision = 1\n")
    current = _commit(
        repository,
        package_id=5,
        job_id="candidate-cas",
        claim_epoch=1,
    )
    (work / "router.py").write_text("revision = 2\n")

    with pytest.raises(PackageRefConflict, match="changed before compare-and-swap"):
        _commit(
            repository,
            package_id=5,
            job_id="candidate-cas",
            claim_epoch=1,
            expected_current=None,
            base_commit=None,
        )

    assert repository.candidate_commit("candidate-cas", 1) == current.commit_oid


def test_ref_ahead_of_database_can_be_reconciled_without_a_second_commit(
    tmp_path: Path,
) -> None:
    layout, repository = _repository(tmp_path)
    work = _workspace(layout, "db-reconcile", 1)
    (work / "router.py").write_text("revision = 1\n")
    ref_ahead = _commit(
        repository,
        package_id=6,
        job_id="db-reconcile",
        claim_epoch=1,
    )

    reconciled = _commit(
        repository,
        package_id=6,
        job_id="db-reconcile",
        claim_epoch=1,
        expected_current=ref_ahead.commit_oid,
        base_commit=ref_ahead.commit_oid,
    )

    assert reconciled.commit_oid == ref_ahead.commit_oid
    assert reconciled.created_commit is False


def test_force_add_makes_gitignored_workspace_files_part_of_exact_commit(
    tmp_path: Path,
) -> None:
    layout, repository = _repository(tmp_path)
    work = _workspace(layout, "ignored-file", 1)
    (work / ".gitignore").write_text("generated.py\n")
    (work / "generated.py").write_text("VALUE = 42\n")
    (work / "router.py").write_text("revision = 1\n")
    committed = _commit(
        repository,
        package_id=7,
        job_id="ignored-file",
        claim_epoch=1,
    )

    destination = tmp_path / "ignored-export"
    repository.export_commit(committed.commit_oid, destination)

    assert (destination / ".gitignore").read_text() == "generated.py\n"
    assert (destination / "generated.py").read_text() == "VALUE = 42\n"


def test_sha256_repository_uses_full_width_refs_and_exports(
    tmp_path: Path,
) -> None:
    layout, repository = _repository(tmp_path, object_format="sha256")
    work = _workspace(layout, "sha256", 1)
    (work / "router.py").write_text("revision = 256\n")
    committed = _commit(
        repository,
        package_id=8,
        job_id="sha256",
        claim_epoch=1,
    )

    assert repository.object_id_length == 64
    assert len(committed.commit_oid) == 64
    revision_ref = repository.retain_revision(8, committed.commit_oid)
    assert revision_ref.endswith(committed.commit_oid)
    destination = tmp_path / "sha256-export"
    repository.export_commit(committed.commit_oid, destination)
    assert (destination / "router.py").read_text() == "revision = 256\n"


@pytest.mark.parametrize("entry_kind", ["symlink", "gitlink"])
def test_export_rejects_non_file_git_entries_and_cleans_transients(
    tmp_path: Path,
    entry_kind: str,
) -> None:
    layout, repository = _repository(tmp_path)
    work = _workspace(layout, f"reject-{entry_kind}", 1)
    (work / "router.py").write_text("revision = 1\n")
    if entry_kind == "symlink":
        (work / "linked.py").symlink_to("router.py")
    else:
        nested = work / "nested"
        subprocess.run(
            ["git", "init", "--quiet", str(nested)],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [
                "git",
                "-C",
                str(nested),
                "-c",
                "user.name=Aichiver Test",
                "-c",
                "user.email=test@aichiver.invalid",
                "commit",
                "--allow-empty",
                "--quiet",
                "-m",
                "nested",
            ],
            check=True,
            capture_output=True,
        )
    committed = _commit(
        repository,
        package_id=9,
        job_id=f"reject-{entry_kind}",
        claim_epoch=1,
    )
    destination = tmp_path / f"reject-{entry_kind}-export"

    with pytest.raises(
        PackageRepositoryError,
        match="symlink, gitlink, or special entry",
    ):
        repository.export_commit(committed.commit_oid, destination)

    assert not destination.exists()
    _assert_no_export_transients(destination.parent, destination.name)


def test_export_destination_race_never_replaces_peer_and_cleans_staging(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout, repository = _repository(tmp_path)
    work = _workspace(layout, "export-race", 1)
    (work / "router.py").write_text("revision = 1\n")
    committed = _commit(
        repository,
        package_id=10,
        job_id="export-race",
        claim_epoch=1,
    )
    destination = tmp_path / "raced-export"
    publish = repository_exports_module.publish_directory_durably

    def create_peer_before_publish(source: Path, target: Path) -> None:
        target.mkdir()
        (target / "peer.txt").write_text("peer won\n")
        publish(source, target)

    monkeypatch.setattr(
        repository_exports_module,
        "publish_directory_durably",
        create_peer_before_publish,
    )

    with pytest.raises(PackageRepositoryError):
        repository.export_commit(committed.commit_oid, destination)

    assert (destination / "peer.txt").read_text() == "peer won\n"
    assert not (destination / "router.py").exists()
    _assert_no_export_transients(destination.parent, destination.name)


def test_export_uses_exact_blob_bytes_without_checkout_filters(
    tmp_path: Path,
) -> None:
    layout, repository = _repository(tmp_path)
    work = _workspace(layout, "export-exact-blob", 1)
    (work / ".gitattributes").write_text(
        "payload.txt ident eol=crlf filter=host-command\n"
    )
    (work / "payload.txt").write_bytes(b"$Id$\nline\n")
    committed = _commit(
        repository,
        package_id=11,
        job_id="export-exact-blob",
        claim_epoch=1,
    )
    marker = tmp_path / "filter-executed"
    subprocess.run(
        [
            "git",
            f"--git-dir={layout.repository}",
            "config",
            "filter.host-command.smudge",
            f"sh -c 'touch {marker}; cat'",
        ],
        check=True,
        capture_output=True,
    )
    blob_oid = subprocess.run(
        [
            "git",
            f"--git-dir={layout.repository}",
            "rev-parse",
            f"{committed.commit_oid}:payload.txt",
        ],
        check=True,
        capture_output=True,
    ).stdout.strip()
    expected = subprocess.run(
        [
            "git",
            f"--git-dir={layout.repository}",
            "cat-file",
            "blob",
            blob_oid,
        ],
        check=True,
        capture_output=True,
    ).stdout
    destination = tmp_path / "exact-blob-export"

    exported = repository.export_commit(committed.commit_oid, destination)

    assert exported.source == destination
    assert (destination / "payload.txt").read_bytes() == expected
    assert not marker.exists()
    _assert_no_export_transients(destination.parent, destination.name)


def test_export_post_rename_ack_unknown_converges_to_exact_final(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout, repository = _repository(tmp_path)
    work = _workspace(layout, "export-ack", 1)
    (work / "router.py").write_text("revision = 1\n")
    committed = _commit(
        repository,
        package_id=12,
        job_id="export-ack",
        claim_epoch=1,
    )
    destination = tmp_path / "ack-export"
    publish = repository_exports_module.publish_directory_durably

    def publish_then_lose_ack(source: Path, target: Path) -> None:
        publish(source, target)
        raise SitePackageError("simulated post-rename export ACK loss")

    monkeypatch.setattr(
        repository_exports_module,
        "publish_directory_durably",
        publish_then_lose_ack,
    )

    exported = repository.export_commit(committed.commit_oid, destination)

    assert exported.commit_oid == committed.commit_oid
    assert exported.source == destination
    assert (destination / "router.py").read_text() == "revision = 1\n"
    _assert_no_export_transients(destination.parent, destination.name)


def test_export_post_rename_ack_unknown_rejects_replaced_final(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout, repository = _repository(tmp_path)
    work = _workspace(layout, "export-replaced", 1)
    (work / "router.py").write_text("revision = 1\n")
    committed = _commit(
        repository,
        package_id=13,
        job_id="export-replaced",
        claim_epoch=1,
    )
    destination = tmp_path / "replaced-export"
    publish = repository_exports_module.publish_directory_durably

    def publish_replace_and_lose_ack(source: Path, target: Path) -> None:
        publish(source, target)
        target.chmod(0o700)
        (target / "router.py").chmod(0o600)
        shutil.rmtree(target)
        target.mkdir()
        (target / "peer.txt").write_text("replacement\n")
        raise SitePackageError("simulated replaced post-rename export")

    monkeypatch.setattr(
        repository_exports_module,
        "publish_directory_durably",
        publish_replace_and_lose_ack,
    )

    with pytest.raises(PackageRepositoryError, match="outcome is unknown"):
        repository.export_commit(committed.commit_oid, destination)

    assert (destination / "peer.txt").read_text() == "replacement\n"
    assert not (destination / "router.py").exists()
    _assert_no_export_transients(destination.parent, destination.name)


def test_revision_ref_keeps_commit_reachable_after_job_refs_are_deleted(
    tmp_path: Path,
) -> None:
    layout, repository = _repository(tmp_path)
    work = _workspace(layout, "revision-reachable", 1)
    (work / "router.py").write_text("revision = 1\n")
    committed = _commit(
        repository,
        package_id=14,
        job_id="revision-reachable",
        claim_epoch=1,
    )
    revision_ref = repository.retain_revision(14, committed.commit_oid)

    assert repository.delete_job_claim_refs("revision-reachable") == (
        layout.job_ref("revision-reachable", 1, "current"),
    )
    report = repository.maybe_maintain(
        now=datetime.now(UTC),
        min_interval=timedelta(0),
        unreachable_grace=timedelta(days=1),
    )

    assert report.prune_before is not None
    assert (
        repository.read_ref(revision_ref, require_commit=True) == committed.commit_oid
    )
    assert repository.require_commit(committed.commit_oid) == committed.commit_oid
