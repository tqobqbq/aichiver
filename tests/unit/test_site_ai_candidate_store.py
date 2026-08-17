from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shutil
import stat
from threading import Event

import pytest

import webarchiver.site_ai.candidate_store as candidate_store_module
from webarchiver.site_ai.candidate_store import (
    CandidateScope,
    CandidateStore,
    CandidateStoreError,
)
from webarchiver.site_ai.limits import LifecycleLimits


def _limits(wall_seconds: int) -> LifecycleLimits:
    return LifecycleLimits(
        validation={"wall_seconds": wall_seconds},
        runtime={"wall_seconds": wall_seconds},
    )


@pytest.mark.parametrize("job_id", (-(1 << 31), -1, 0, (1 << 31) - 1))
def test_candidate_store_accepts_full_signed_job_identity_range(
    tmp_path: Path,
    job_id: int,
) -> None:
    store = CandidateStore(tmp_path / "candidates")
    scope = CandidateScope(job_id=job_id, claim_epoch=1)

    work = store.create_workspace(scope, package_id=-1)

    assert str(job_id) in work.parts
    assert store.job_ids() == (job_id,)
    assert store.package_hint(job_id) == -1


@pytest.mark.parametrize("package_id", (-(1 << 31), -1, 1, (1 << 31) - 1))
def test_candidate_store_accepts_full_nonzero_package_identity_range(
    tmp_path: Path,
    package_id: int,
) -> None:
    store = CandidateStore(tmp_path / "candidates")
    scope = CandidateScope(job_id=0, claim_epoch=1)

    store.create_workspace(scope, package_id=package_id)

    assert store.package_hint(0) == package_id


@pytest.mark.parametrize("job_id", (True, 0.0, "0", -(1 << 31) - 1, 1 << 31))
def test_candidate_scope_rejects_non_signed_job_identity(
    job_id: object,
) -> None:
    with pytest.raises(CandidateStoreError, match="job_id"):
        CandidateScope(job_id=job_id, claim_epoch=1)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "package_id",
    (0, True, 1.0, "1", -(1 << 31) - 1, 1 << 31),
)
def test_candidate_store_rejects_invalid_nondefault_package_identity(
    tmp_path: Path,
    package_id: object,
) -> None:
    store = CandidateStore(tmp_path / "candidates")

    with pytest.raises(CandidateStoreError, match="package_id"):
        store.create_workspace(
            CandidateScope(job_id=0, claim_epoch=1),
            package_id=package_id,  # type: ignore[arg-type]
        )


def test_new_candidate_workspace_has_an_empty_creation_base(tmp_path: Path) -> None:
    store = CandidateStore(tmp_path / "candidates")
    scope = CandidateScope(job_id=1, claim_epoch=1)
    store.fence_claim(scope, package_id=11, retain_reviewed=False)

    work = store.create_workspace(scope, package_id=11)

    assert tuple(work.iterdir()) == ()


def test_snapshot_builds_nested_tree_before_sealing_directories(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = CandidateStore(tmp_path / "candidates")
    scope = CandidateScope(job_id=2, claim_epoch=1)
    store.fence_claim(scope, package_id=12, retain_reviewed=False)
    work = store.create_workspace(scope, package_id=12)
    nested = work / "helpers" / "deep"
    nested.mkdir(parents=True)
    (nested / "fetch.py").write_bytes(b"def fetch():\n    return None\n")
    write_new_file = candidate_store_module._write_new_file

    def require_writable_parent(path: Path, data: bytes, *, mode: int) -> None:
        assert path.parent.stat().st_mode & stat.S_IWUSR
        write_new_file(path, data, mode=mode)

    monkeypatch.setattr(
        candidate_store_module,
        "_write_new_file",
        require_writable_parent,
    )

    seal = store.freeze(scope)

    assert store.tree(seal).get("helpers/deep/fetch.py") is not None
    assert stat.S_IMODE(store.snapshot_path(seal).stat().st_mode) == 0o555


def test_find_rejects_manifest_redirect_to_another_job_and_digest(
    tmp_path: Path,
) -> None:
    store = CandidateStore(tmp_path / "candidates")

    def freeze(job_id: int, package_id: int, payload: bytes):
        scope = CandidateScope(job_id=job_id, claim_epoch=1)
        store.fence_claim(scope, package_id=package_id, retain_reviewed=False)
        work = store.create_workspace(scope, package_id=package_id)
        (work / "router.py").write_bytes(payload)
        return store.freeze(scope)

    requested = freeze(21, 31, b"def run(ctx, request):\n    return 1\n")
    redirected = freeze(22, 32, b"def run(ctx, request):\n    return 2\n")
    requested_root = store.snapshot_path(requested).parent
    redirected_manifest = store.snapshot_path(redirected).parent / "seal.json"
    requested_manifest = requested_root / "seal.json"
    requested_root.chmod(0o700)
    requested_manifest.chmod(0o600)
    requested_manifest.write_bytes(redirected_manifest.read_bytes())

    with pytest.raises(CandidateStoreError, match="manifest identity mismatch"):
        store.find(requested.job_id, requested.digest)


def test_one_claim_epoch_cannot_rewrite_frozen_review_limits(
    tmp_path: Path,
) -> None:
    store = CandidateStore(tmp_path / "candidates")
    scope = CandidateScope(job_id=3, claim_epoch=1)
    store.fence_claim(scope, package_id=13, retain_reviewed=False)
    store.create_workspace(scope, package_id=13)
    seal = store.freeze(scope)
    store.fence_claim(scope, package_id=13, retain_reviewed=False)

    first = store.mark_reviewed(
        seal,
        claim_scope=scope,
        effective_limits=_limits(10),
    )
    assert (
        store.mark_reviewed(
            seal,
            claim_scope=scope,
            effective_limits=_limits(10),
        )
        == first
    )

    with pytest.raises(CandidateStoreError, match="cannot change its reviewed proof"):
        store.mark_reviewed(
            seal,
            claim_scope=scope,
            effective_limits=_limits(20),
        )

    assert store.reviewed(scope.job_id) == first


def test_stable_job_lock_survives_asset_deletion_and_serializes_discard(
    tmp_path: Path,
) -> None:
    store = CandidateStore(tmp_path / "candidates")
    scope = CandidateScope(job_id=4, claim_epoch=1)
    store.fence_claim(scope, package_id=14, retain_reviewed=False)
    store.create_workspace(scope, package_id=14)
    lock_path = store._locks_root / "4.lock"
    lock_identity = lock_path.stat().st_dev, lock_path.stat().st_ino
    entered = Event()
    release = Event()

    def hold() -> None:
        with store._job_lock(4):
            entered.set()
            assert release.wait(timeout=2)

    with ThreadPoolExecutor(max_workers=2) as pool:
        holder = pool.submit(hold)
        assert entered.wait(timeout=2)
        deleting = pool.submit(
            store.discard_job,
            4,
            expected_package_id=14,
        )
        assert not deleting.done()
        release.set()
        holder.result(timeout=2)
        assert deleting.result(timeout=2) is True

    assert not (store.root / "4").exists()
    assert (lock_path.stat().st_dev, lock_path.stat().st_ino) == lock_identity
    assert store.package_hint(4) == 14
    assert store.job_ids() == ()


def test_candidate_discard_rechecks_package_owner_under_job_lock(
    tmp_path: Path,
) -> None:
    store = CandidateStore(tmp_path / "candidates")
    scope = CandidateScope(job_id=5, claim_epoch=1)
    store.fence_claim(scope, package_id=15, retain_reviewed=False)
    store.create_workspace(scope, package_id=15)

    assert store.package_hint(5) == 15
    with pytest.raises(CandidateStoreError, match="another package"):
        store.discard_job(5, expected_package_id=16)
    assert store.workspace_path(scope).is_dir()


def test_candidate_discard_rejects_broken_symlink_assets(tmp_path: Path) -> None:
    store = CandidateStore(tmp_path / "candidates")
    missing = tmp_path / "missing-candidate-target"

    first = CandidateScope(job_id=6, claim_epoch=1)
    store.fence_claim(first, package_id=16, retain_reviewed=False)
    shutil.rmtree(store.root / "6")
    (store.root / "6").symlink_to(missing, target_is_directory=True)
    with pytest.raises(CandidateStoreError, match="symlink|not a plain directory"):
        store.discard_job(6, expected_package_id=16)

    second = CandidateScope(job_id=7, claim_epoch=1)
    store.fence_claim(second, package_id=17, retain_reviewed=False)
    store.create_workspace(second, package_id=17)
    claim_root = store.workspace_path(second).parent
    shutil.rmtree(claim_root)
    claim_root.symlink_to(missing, target_is_directory=True)
    with pytest.raises(CandidateStoreError, match="symlink|not a plain directory"):
        store.discard_workspace(second, expected_package_id=17)


def test_candidate_job_lock_rejects_inode_replacement(tmp_path: Path) -> None:
    store = CandidateStore(tmp_path / "candidates")
    scope = CandidateScope(job_id=8, claim_epoch=1)
    store.fence_claim(scope, package_id=18, retain_reviewed=False)
    lock_path = store._locks_root / "8.lock"

    with pytest.raises(CandidateStoreError, match="lock changed"):
        with store._job_lock(8):
            lock_path.unlink()
            lock_path.write_bytes(b"replacement")


def test_orphan_discard_requires_fresh_proof_under_stable_lock(
    tmp_path: Path,
) -> None:
    store = CandidateStore(tmp_path / "candidates")
    scope = CandidateScope(job_id=9, claim_epoch=1)
    store.fence_claim(scope, package_id=19, retain_reviewed=False)
    store.create_workspace(scope, package_id=19)
    proofs: list[tuple[int, int]] = []

    with pytest.raises(CandidateStoreError, match="not freshly authorized"):
        store.discard_orphan_job(
            9,
            expected_package_id=19,
            prove_absent=lambda job_id, package_id: (
                proofs.append((job_id, package_id)) or False
            ),
        )
    assert proofs == [(9, 19)]
    assert store.workspace_path(scope).is_dir()

    assert store.discard_orphan_job(
        9,
        expected_package_id=19,
        prove_absent=lambda job_id, package_id: (
            proofs.append((job_id, package_id)) or True
        ),
    )
    assert proofs == [(9, 19), (9, 19)]


def test_owner_is_durable_before_numeric_job_assets_are_created(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = CandidateStore(tmp_path / "candidates")
    scope = CandidateScope(job_id=10, claim_epoch=1)
    write = candidate_store_module._write_new_file

    def fail_owner(path: Path, data: bytes, *, mode: int) -> None:
        if path == store._owner_path(10).with_name(".10.owner.json.pending"):
            raise OSError("simulated owner publication crash")
        write(path, data, mode=mode)

    monkeypatch.setattr(candidate_store_module, "_write_new_file", fail_owner)
    with pytest.raises(OSError, match="owner publication"):
        store.fence_claim(scope, package_id=20, retain_reviewed=False)

    assert not (store.root / "10").exists()
    assert (store._locks_root / "10.lock").is_file()
    with pytest.raises(CandidateStoreError, match="owner marker is missing"):
        store.package_hint(10)


def test_owner_publication_recovers_strict_pending_file(tmp_path: Path) -> None:
    store = CandidateStore(tmp_path / "candidates")
    store.ensure()
    pending = store._owner_path(11).with_name(".11.owner.json.pending")
    pending.write_bytes(b"partial")
    scope = CandidateScope(job_id=11, claim_epoch=1)

    store.fence_claim(scope, package_id=21, retain_reviewed=False)

    assert not pending.exists()
    assert store.package_hint(11) == 21
    assert (store.root / "11").is_dir()
