from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
import stat
from threading import Event

import pytest

import aichiver.site_ai.source.releases.store as package_releases_module
from aichiver.integer_limits import SIGNED_INT32_MIN
from aichiver.site_ai.package.errors import SitePackageError
from aichiver.site_ai.package.tree import EXECUTABLE_FILE_MODE, REGULAR_FILE_MODE
from aichiver.site_ai.source.contracts import (
    PackageReleaseError,
    RuntimePointerConflict,
)
from tests.unit.site_ai.source.support import (
    _prepare,
    _prepare_existing,
    _store,
    _tree,
)


def test_release_is_exact_read_only_and_pointer_requires_accepted_ref(
    tmp_path: Path,
) -> None:
    layout, repository, releases = _store(tmp_path)
    tree = _tree(
        ("router.py", b"def route(ctx, url): return object()\n", REGULAR_FILE_MODE),
        ("bin/helper", b"#!/bin/sh\n", EXECUTABLE_FILE_MODE),
    )
    prepared = _prepare(repository, 5, "publish", tree)
    release = releases.materialize_prepared(prepared)

    assert release.source.joinpath("router.py").read_bytes() == tree.get("router.py").data  # type: ignore[union-attr]
    assert stat.S_IMODE(release.source.stat().st_mode) == 0o555
    assert stat.S_IMODE(release.source.joinpath("router.py").stat().st_mode) == 0o444
    assert stat.S_IMODE(release.source.joinpath("bin/helper").stat().st_mode) == 0o555
    manifest = json.loads((release.root / "release.json").read_bytes())
    assert manifest == {
        "candidate_digest": tree.digest,
        "commit_oid": prepared.commit_oid,
        "package_id": 5,
        "profile": "site-ai-package-release-v1",
        "tree_oid": prepared.tree_oid,
    }
    assert (release.root / "COMPLETE").is_file()
    assert not layout.pointer(5).exists()

    with pytest.raises(PackageReleaseError, match="accepted Git ref"):
        releases.activate(release, expected_current=None)

    repository.advance_accepted(prepared)
    snapshot = releases.activate(release, expected_current=None)
    assert snapshot.source == release.source
    assert releases.current(5) == snapshot


def test_existing_release_retry_reestablishes_durability_barriers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout, repository, releases = _store(tmp_path)
    prepared = _prepare(
        repository,
        6,
        "publish-crash",
        _tree(("router.py", b"durable", REGULAR_FILE_MODE)),
    )
    publish = package_releases_module.publish_directory_durably

    def publish_then_fail(source: Path, target: Path) -> None:
        publish(source, target)
        raise SitePackageError("simulated failure after rename")

    monkeypatch.setattr(
        package_releases_module,
        "publish_directory_durably",
        publish_then_fail,
    )
    with pytest.raises(SitePackageError, match="after rename"):
        releases.materialize_prepared(prepared)

    final = layout.release(6, prepared.commit_oid)
    assert final.is_dir()
    tree_syncs: list[Path] = []
    directory_syncs: list[Path] = []
    sync_tree = package_releases_module.sync_directory_tree_durably
    sync_directory = package_releases_module.sync_directory_durably

    def record_tree(path: Path) -> None:
        tree_syncs.append(path)
        sync_tree(path)

    def record_directory(path: Path) -> None:
        directory_syncs.append(path)
        sync_directory(path)

    monkeypatch.setattr(
        package_releases_module,
        "publish_directory_durably",
        publish,
    )
    monkeypatch.setattr(
        package_releases_module,
        "sync_directory_tree_durably",
        record_tree,
    )
    monkeypatch.setattr(
        package_releases_module,
        "sync_directory_durably",
        record_directory,
    )

    recovered = releases.materialize_prepared(prepared)

    assert recovered.root == final
    assert tree_syncs == [final]
    assert directory_syncs == [final.parent, final.parent.parent]


def test_cleanup_transients_removes_crash_staging_and_pointer_temporary(
    tmp_path: Path,
) -> None:
    layout, _repository, releases = _store(tmp_path)
    staging = layout.staged_release(17, "a" * 32)
    staging.mkdir()
    (staging / "partial").write_bytes(b"crash")
    pointer_temporary = layout.pointers / f".17.json.{'b' * 32}.tmp"
    pointer_temporary.write_bytes(b"partial")

    assert releases.transient_package_ids() == (17,)
    removed_staging, removed_pointers = releases.cleanup_transients(17)

    assert removed_staging == (staging.name,)
    assert removed_pointers == (pointer_temporary.name,)
    assert not staging.exists()
    assert not pointer_temporary.exists()


def test_cleanup_transients_waits_for_live_materialization_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout, repository, releases = _store(tmp_path)
    prepared = _prepare(
        repository,
        18,
        "live-materialize",
        _tree(("router.py", b"live", REGULAR_FILE_MODE)),
    )
    publish = package_releases_module.publish_directory_durably
    publish_entered = Event()
    allow_publish = Event()

    def delayed_publish(source: Path, target: Path) -> None:
        publish_entered.set()
        assert allow_publish.wait(timeout=2)
        publish(source, target)

    monkeypatch.setattr(
        package_releases_module,
        "publish_directory_durably",
        delayed_publish,
    )
    original_lock = releases._pointer_lock

    with ThreadPoolExecutor(max_workers=2) as pool:
        materializing = pool.submit(releases.materialize_prepared, prepared)
        assert publish_entered.wait(timeout=2)
        staged = tuple(layout.release_staging.iterdir())
        assert len(staged) == 1

        cleanup_waiting = Event()

        @contextmanager
        def observed_lock(package: int):
            cleanup_waiting.set()
            with original_lock(package):
                yield

        monkeypatch.setattr(releases, "_pointer_lock", observed_lock)
        cleaning = pool.submit(releases.cleanup_transients, 18)
        assert cleanup_waiting.wait(timeout=2)
        assert not cleaning.done()

        allow_publish.set()
        release = materializing.result(timeout=2)
        removed_staging, removed_pointers = cleaning.result(timeout=2)

    assert release.root == layout.release(18, prepared.commit_oid)
    assert removed_staging == ()
    assert removed_pointers == ()
    assert not staged[0].exists()


@pytest.mark.parametrize("kind", ["staging-symlink", "pointer-symlink", "bad-name"])
def test_cleanup_transients_rejects_untrusted_entries(
    tmp_path: Path,
    kind: str,
) -> None:
    layout, _repository, releases = _store(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    if kind == "staging-symlink":
        entry = layout.staged_release(19, "c" * 32)
        entry.symlink_to(outside, target_is_directory=True)
    elif kind == "pointer-symlink":
        entry = layout.pointers / f".19.json.{'d' * 32}.tmp"
        entry.symlink_to(outside / "pointer")
    else:
        entry = layout.release_staging / "not-a-staging-name"
        entry.mkdir()

    with pytest.raises(PackageReleaseError):
        releases.cleanup_transients(19)

    assert entry.is_symlink() or entry.exists()
    assert outside.is_dir()


def test_release_operation_proves_asset_lock_stability(tmp_path: Path) -> None:
    layout, _repository, releases = _store(tmp_path)

    with pytest.raises(PackageReleaseError, match="lock is unavailable"):
        with releases._pointer_lock(32):
            layout.pointer_lock(32).unlink()
            layout.pointer_lock(32).write_bytes(b"replacement")


def test_cleanup_transients_retries_parent_durability_after_unlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout, _repository, releases = _store(tmp_path)
    staging = layout.staged_release(20, "e" * 32)
    staging.mkdir()
    sync_directory = package_releases_module.sync_directory_durably
    failed = False
    calls: list[Path] = []

    def fail_first_staging_sync(path: Path) -> None:
        nonlocal failed
        calls.append(path)
        if path == layout.release_staging and not failed:
            failed = True
            raise SitePackageError("simulated staging parent fsync failure")
        sync_directory(path)

    monkeypatch.setattr(
        package_releases_module,
        "sync_directory_durably",
        fail_first_staging_sync,
    )

    with pytest.raises(SitePackageError, match="staging parent fsync"):
        releases.cleanup_transients(20)
    assert not staging.exists()

    calls.clear()
    assert releases.cleanup_transients(20) == ((), ())
    assert layout.release_staging in calls
    assert layout.pointers in calls
    assert layout.releases in calls


def test_pointer_retry_reestablishes_file_and_parent_durability(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout, repository, releases = _store(tmp_path)
    prepared = _prepare(
        repository,
        8,
        "pointer-crash",
        _tree(("router.py", b"pointer", REGULAR_FILE_MODE)),
    )
    release = releases.materialize_prepared(prepared)
    repository.advance_accepted(prepared)
    sync_directory = package_releases_module.sync_directory_durably
    pointer_sync_attempts = 0

    def fail_first_pointer_parent_sync(path: Path) -> None:
        nonlocal pointer_sync_attempts
        if path == layout.pointers:
            pointer_sync_attempts += 1
            if pointer_sync_attempts == 1:
                raise SitePackageError("simulated pointer parent fsync failure")
        sync_directory(path)

    monkeypatch.setattr(
        package_releases_module,
        "sync_directory_durably",
        fail_first_pointer_parent_sync,
    )

    with pytest.raises(SitePackageError, match="pointer parent fsync"):
        releases.activate(release, expected_current=None)
    assert layout.pointer(8).is_file()

    snapshot = releases.activate(release, expected_current=None)

    assert snapshot.commit_oid == prepared.commit_oid
    assert pointer_sync_attempts == 2
    assert releases.current(8) == snapshot


def test_pointer_cas_and_current_fail_closed_when_accepted_ref_moves(
    tmp_path: Path,
) -> None:
    _layout, repository, releases = _store(tmp_path)
    first = _prepare(
        repository,
        9,
        "first",
        _tree(("router.py", b"first", REGULAR_FILE_MODE)),
    )
    first_release = releases.materialize_prepared(first)
    repository.advance_accepted(first)
    releases.activate(first_release, expected_current=None)

    second = _prepare_existing(
        repository,
        9,
        "second",
        _tree(("router.py", b"second", REGULAR_FILE_MODE)),
    )
    second_release = releases.materialize_prepared(second)
    repository.advance_accepted(second)

    with pytest.raises(PackageReleaseError, match="differs from accepted"):
        releases.current(9)
    with pytest.raises(RuntimePointerConflict):
        releases.activate(second_release, expected_current=None)

    second_snapshot = releases.activate(
        second_release,
        expected_current=first.commit_oid,
    )
    assert releases.current(9) == second_snapshot


def test_default_package_zero_uses_persistent_digest_addressed_deployments(
    tmp_path: Path,
) -> None:
    layout, repository, releases = _store(tmp_path)
    (layout.default_package_root / "router.py").write_bytes(b"default")

    first = releases.deploy_default()

    assert first.package_id == 0
    assert first.source != layout.default_package_root
    assert first.source == layout.default_deployment(first.digest) / "source"
    assert first.source.joinpath("router.py").read_bytes() == b"default"
    assert first.commit_oid is None
    assert first.tree_oid is None
    assert releases.current(0) == first
    assert releases.deploy_default() == first

    (layout.default_package_root / "router.py").write_bytes(b"next deployment")
    assert releases.current(0) == first
    assert first.source.joinpath("router.py").read_bytes() == b"default"

    second = releases.deploy_default()
    assert second.digest != first.digest
    assert second.source.joinpath("router.py").read_bytes() == b"next deployment"
    assert releases.current(0) == second
    assert first.source.is_dir()
    assert first.source.joinpath("router.py").read_bytes() == b"default"
    assert repository.accepted_commit(1) is None


def test_negative_package_round_trips_through_git_release_and_runtime_storage(
    tmp_path: Path,
) -> None:
    layout, repository, releases = _store(tmp_path)
    package = SIGNED_INT32_MIN
    tree = _tree(("router.py", b"negative package", REGULAR_FILE_MODE))
    job = str(SIGNED_INT32_MIN)
    prepared = _prepare(repository, package, job, tree)
    release = releases.materialize_prepared(prepared)

    assert prepared.accepted_ref == f"refs/packages/{package}/accepted"
    assert prepared.candidate_ref == (
        f"refs/packages/{package}/publishing/{job}/candidate"
    )
    assert repository.publishing_refs()[0].package_id == package
    repository.advance_accepted(prepared)
    snapshot = releases.activate(release, expected_current=None)

    assert repository.accepted_refs() == ((package, prepared.commit_oid),)
    assert releases.runtime_package_ids() == (package,)
    assert releases.current(package) == snapshot
    assert snapshot.package_id == package
    assert snapshot.source == (layout.release(package, prepared.commit_oid) / "source")


def test_negative_package_runtime_transient_names_round_trip(tmp_path: Path) -> None:
    layout, _repository, releases = _store(tmp_path)
    package = -1
    staging = layout.staged_release(package, "a" * 32)
    staging.mkdir()
    pointer = layout.pointers / f".{layout.pointer(package).name}.{'b' * 32}.tmp"
    pointer.write_bytes(b"temporary")

    assert releases.transient_package_ids() == (package,)
    removed_staging, removed_pointers = releases.cleanup_transients(package)
    assert removed_staging == (staging.name,)
    assert removed_pointers == (pointer.name,)
    assert releases.transient_package_ids() == ()


def test_incomplete_or_corrupt_release_cannot_be_used(
    tmp_path: Path,
) -> None:
    layout, repository, releases = _store(tmp_path)
    prepared = _prepare(
        repository,
        13,
        "incomplete",
        _tree(("router.py", b"ok", REGULAR_FILE_MODE)),
    )
    incomplete = layout.release(13, prepared.commit_oid)
    (incomplete / "source").mkdir(parents=True)

    with pytest.raises(PackageReleaseError, match="metadata is missing"):
        releases.verify_release(
            package_id=13,
            commit_oid=prepared.commit_oid,
            expected_digest=prepared.digest,
        )

    (incomplete / "source").rmdir()
    incomplete.rmdir()
    release = releases.materialize_prepared(prepared)
    router = release.source / "router.py"
    router.chmod(0o644)
    router.write_bytes(b"tampered")
    router.chmod(0o444)

    with pytest.raises(PackageReleaseError, match="source digest"):
        releases.verify_release(
            package_id=13,
            commit_oid=prepared.commit_oid,
            expected_digest=prepared.digest,
        )


def test_runtime_release_rejects_owner_only_modes_before_child_execution(
    tmp_path: Path,
) -> None:
    _layout, repository, releases = _store(tmp_path)
    prepared = _prepare(
        repository,
        14,
        "owner-only",
        _tree(("router.py", b"ok", REGULAR_FILE_MODE)),
    )
    release = releases.materialize_prepared(prepared)
    (release.source / "router.py").chmod(0o400)

    with pytest.raises(PackageReleaseError, match="permissions are not canonical"):
        releases.verify_release(
            package_id=14,
            commit_oid=prepared.commit_oid,
            expected_digest=prepared.digest,
        )
