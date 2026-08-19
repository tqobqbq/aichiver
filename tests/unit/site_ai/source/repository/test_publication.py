from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import aichiver.site_ai.source.repository.refs as repository_refs_module
from aichiver.site_ai.package.errors import SitePackageError
from aichiver.site_ai.package.tree import PackageTree, REGULAR_FILE_MODE
from aichiver.site_ai.source.repository import (
    AcceptedRefState,
    GitMaintenanceStatus,
    PackageRefConflict,
    PackageRepository,
    PackageRepositoryError,
    PackageRepositoryTimeout,
    repository_operation_lock,
)
from tests.unit.site_ai.source.support import (
    _prepare,
    _prepare_existing,
    _store,
    _tree,
)


def test_shared_repository_keeps_independent_linear_package_histories(
    tmp_path: Path,
) -> None:
    _layout, repository, _releases = _store(tmp_path)
    one_v1 = _tree(("router.py", b"package one", REGULAR_FILE_MODE))
    two_v1 = _tree(("router.py", b"package two", REGULAR_FILE_MODE))

    first_one = _prepare(repository, 1, "one-v1", one_v1)
    assert repository.accepted_commit(1) is None
    assert repository.read_ref(first_one.candidate_ref) == first_one.commit_oid
    assert repository.read_ref(first_one.base_ref) is None
    assert repository.commit_parents(first_one.commit_oid) == ()
    repository.advance_accepted(first_one)

    first_two = _prepare(repository, 2, "two-v1", two_v1)
    assert repository.commit_parents(first_two.commit_oid) == ()
    repository.advance_accepted(first_two)

    one_v2 = _tree(("router.py", b"package one v2", REGULAR_FILE_MODE))
    second_one = _prepare_existing(repository, 1, "one-v2", one_v2)
    assert second_one.base_oid == first_one.commit_oid
    assert repository.commit_parents(second_one.commit_oid) == (first_one.commit_oid,)
    repository.advance_accepted(second_one)

    assert repository.accepted_commit(1) == second_one.commit_oid
    assert repository.accepted_commit(2) == first_two.commit_oid
    repository.fsck()


def test_prepare_retains_only_publishing_refs_until_accepted_cas(
    tmp_path: Path,
) -> None:
    layout, repository, _releases = _store(tmp_path)
    initial = _prepare(
        repository,
        7,
        "initial",
        _tree(("router.py", b"initial", REGULAR_FILE_MODE)),
    )

    assert repository.accepted_commit(7) is None
    assert repository.read_ref(layout.publishing_ref(7, "initial", "candidate")) == (
        initial.commit_oid
    )
    repository.advance_accepted(initial)

    unchanged = _prepare_existing(
        repository,
        7,
        "unchanged",
        _tree(("router.py", b"initial", REGULAR_FILE_MODE)),
    )
    assert unchanged.created_commit is False
    assert unchanged.commit_oid == initial.commit_oid
    assert repository.advance_accepted(unchanged) == initial.commit_oid
    assert set(repository.delete_job_refs(7, "unchanged")) == {
        unchanged.base_ref,
        unchanged.candidate_ref,
    }


def test_runtime_predecessor_survives_ref_advance_and_multiple_revisions(
    tmp_path: Path,
) -> None:
    _layout, repository, _releases = _store(tmp_path)

    created_tree = _tree(("router.py", b"created", REGULAR_FILE_MODE))
    created = _prepare(repository, 1, "create", created_tree)
    assert created.runtime_predecessor_oid is None
    repository.advance_accepted(created)
    recovered_create = _prepare(repository, 1, "create", created_tree)
    assert recovered_create.runtime_predecessor_oid is None

    active = _prepare(
        repository,
        2,
        "active",
        _tree(("router.py", b"A", REGULAR_FILE_MODE)),
    )
    repository.advance_accepted(active)
    tree_b = _tree(("router.py", b"B", REGULAR_FILE_MODE))
    revision_b = _prepare_existing(repository, 2, "revision", tree_b)
    assert revision_b.runtime_predecessor_oid == active.commit_oid
    repository.advance_accepted(revision_b)
    recovered_b = _prepare_existing(repository, 2, "revision", tree_b)
    assert recovered_b.runtime_predecessor_oid == active.commit_oid

    tree_c = _tree(("router.py", b"C", REGULAR_FILE_MODE))
    revision_c = _prepare_existing(repository, 2, "revision", tree_c)
    assert revision_c.runtime_predecessor_oid == revision_b.commit_oid
    repository.advance_accepted(revision_c)
    recovered_c = _prepare_existing(repository, 2, "revision", tree_c)
    assert recovered_c.runtime_predecessor_oid == revision_b.commit_oid


def test_lifecycle_only_change_is_a_real_accepted_commit(tmp_path: Path) -> None:
    _layout, repository, _releases = _store(tmp_path)
    initial_tree = _tree(
        ("router.py", b"def route(ctx, url): return object()\n", REGULAR_FILE_MODE),
        ("lifecycle.py", b"def prepare(ctx): pass\n", REGULAR_FILE_MODE),
    )
    initial = _prepare(repository, 8, "initial", initial_tree)
    repository.advance_accepted(initial)

    changed_tree = _tree(
        ("router.py", b"def route(ctx, url): return object()\n", REGULAR_FILE_MODE),
        ("lifecycle.py", b"def prepare(ctx): return 1\n", REGULAR_FILE_MODE),
    )
    changed = _prepare_existing(repository, 8, "lifecycle-only", changed_tree)

    assert changed.created_commit is True
    assert changed.commit_oid != initial.commit_oid
    assert repository.commit_parents(changed.commit_oid) == (initial.commit_oid,)


def test_publishing_ref_cannot_be_overwritten_before_accepted_cas(
    tmp_path: Path,
) -> None:
    _layout, repository, _releases = _store(tmp_path)
    initial = _prepare(
        repository,
        12,
        "initial",
        _tree(("router.py", b"initial", REGULAR_FILE_MODE)),
    )
    repository.advance_accepted(initial)
    repository.delete_job_refs(12, "initial")
    repository.retain_publication_base(12, "change")
    retained = _prepare_existing(
        repository,
        12,
        "change",
        _tree(("router.py", b"first reviewed tree", REGULAR_FILE_MODE)),
    )

    with pytest.raises(PackageRefConflict, match="cannot be replaced"):
        _prepare_existing(
            repository,
            12,
            "change",
            _tree(("router.py", b"different reviewed tree", REGULAR_FILE_MODE)),
        )

    assert repository.publishing_candidate(12, "change") == retained.commit_oid
    assert repository.accepted_commit(12) == initial.commit_oid


def test_one_recovery_job_builds_a_linear_multi_revision_history(
    tmp_path: Path,
) -> None:
    _layout, repository, _releases = _store(tmp_path)
    initial = _prepare(
        repository,
        14,
        "initial",
        _tree(("router.py", b"initial", REGULAR_FILE_MODE)),
    )
    repository.advance_accepted(initial)
    repository.delete_job_refs(14, "initial")
    repository.retain_publication_base(14, "recovery")

    second = _prepare_existing(
        repository,
        14,
        "recovery",
        _tree(("router.py", b"accepted but prepare failed", REGULAR_FILE_MODE)),
    )
    repository.advance_accepted(second)
    third = _prepare_existing(
        repository,
        14,
        "recovery",
        _tree(("router.py", b"reviewed repair", REGULAR_FILE_MODE)),
    )

    assert repository.commit_parents(third.commit_oid) == (second.commit_oid,)
    repository.advance_accepted(third)
    assert repository.accepted_advanced(14, "recovery") is AcceptedRefState.ADVANCED


def test_accepted_ref_compare_and_swap_rejects_a_stale_writer(
    tmp_path: Path,
) -> None:
    _layout, repository, _releases = _store(tmp_path)
    initial = _prepare(
        repository,
        3,
        "initial",
        _tree(("value.txt", b"initial", REGULAR_FILE_MODE)),
    )
    repository.advance_accepted(initial)
    left = _prepare_existing(
        repository,
        3,
        "left",
        _tree(("value.txt", b"left", REGULAR_FILE_MODE)),
    )
    right = _prepare_existing(
        repository,
        3,
        "right",
        _tree(("value.txt", b"right", REGULAR_FILE_MODE)),
    )

    repository.advance_accepted(left)
    with pytest.raises(PackageRefConflict):
        repository.advance_accepted(right)
    assert repository.accepted_commit(3) == left.commit_oid


def test_accepted_ref_state_is_tristate_and_missing_base_is_unknown(
    tmp_path: Path,
) -> None:
    _layout, repository, _releases = _store(tmp_path)
    initial = _prepare(
        repository,
        5,
        "initial",
        _tree(("router.py", b"initial", REGULAR_FILE_MODE)),
    )
    repository.advance_accepted(initial)
    repository.delete_job_refs(5, "initial")
    base = repository.retain_publication_base(5, "change")

    assert repository.accepted_advanced(5, "change") is AcceptedRefState.UNCHANGED

    changed = _prepare_existing(
        repository,
        5,
        "change",
        _tree(("router.py", b"changed", REGULAR_FILE_MODE)),
    )
    repository.advance_accepted(changed)
    assert repository.accepted_advanced(5, "change") is AcceptedRefState.ADVANCED

    repository.delete_ref(changed.base_ref, expected=base)
    assert repository.accepted_advanced(5, "change") is AcceptedRefState.UNKNOWN


def test_divergent_accepted_ref_is_unknown_not_advanced(tmp_path: Path) -> None:
    _layout, repository, _releases = _store(tmp_path)
    initial = _prepare(
        repository,
        6,
        "initial",
        _tree(("router.py", b"initial", REGULAR_FILE_MODE)),
    )
    repository.advance_accepted(initial)
    repository.delete_job_refs(6, "initial")
    repository.retain_publication_base(6, "waiting")
    competing = _prepare_existing(
        repository,
        6,
        "competing",
        _tree(("router.py", b"competing", REGULAR_FILE_MODE)),
    )
    repository.advance_accepted(competing)

    assert repository.accepted_advanced(6, "waiting") is AcceptedRefState.UNKNOWN
    with pytest.raises(PackageRefConflict, match="without this job's candidate"):
        _prepare_existing(
            repository,
            6,
            "waiting",
            _tree(("router.py", b"stale waiting job", REGULAR_FILE_MODE)),
        )


def test_prepare_requires_explicit_new_or_existing_history(tmp_path: Path) -> None:
    _layout, repository, _releases = _store(tmp_path)
    tree = _tree(("router.py", b"initial", REGULAR_FILE_MODE))
    initial = _prepare(repository, 20, "initial", tree)
    repository.advance_accepted(initial)
    repository.delete_job_refs(20, "initial")

    with pytest.raises(PackageRefConflict, match="missing its activation base"):
        repository.prepare_accepted(
            package_id=20,
            job_id="existing-without-base",
            candidate=tree,
            expected_digest=tree.digest,
            is_new_package=False,
        )
    with pytest.raises(PackageRefConflict, match="no candidate ownership"):
        repository.prepare_accepted(
            package_id=20,
            job_id="not-a-new-package",
            candidate=tree,
            expected_digest=tree.digest,
            is_new_package=True,
        )
    with pytest.raises(TypeError, match="is_new_package"):
        repository.prepare_accepted(
            package_id=21,
            job_id="bad-kind",
            candidate=tree,
            expected_digest=tree.digest,
            is_new_package=1,  # type: ignore[arg-type]
        )


def test_new_package_revisions_remain_rooted_and_linear(tmp_path: Path) -> None:
    _layout, repository, _releases = _store(tmp_path)
    first = _prepare(
        repository,
        21,
        "create",
        _tree(("router.py", b"first", REGULAR_FILE_MODE)),
    )
    repository.advance_accepted(first)
    second = _prepare(
        repository,
        21,
        "create",
        _tree(("router.py", b"second", REGULAR_FILE_MODE)),
    )
    repository.advance_accepted(second)

    assert repository.commit_parents(first.commit_oid) == ()
    assert repository.commit_parents(second.commit_oid) == (first.commit_oid,)


def test_new_package_rejects_merge_candidate_and_merge_accepted_history(
    tmp_path: Path,
) -> None:
    layout, repository, _releases = _store(tmp_path)
    first = _prepare(
        repository,
        22,
        "create",
        _tree(("router.py", b"first", REGULAR_FILE_MODE)),
    )
    repository.advance_accepted(first)
    other = _prepare(
        repository,
        23,
        "other",
        _tree(("router.py", b"other", REGULAR_FILE_MODE)),
    )
    repository.advance_accepted(other)
    with repository_operation_lock(layout, exclusive=False):
        merge = (
            repository._git(
                "commit-tree",
                first.tree_oid,
                "-p",
                first.commit_oid,
                "-p",
                other.commit_oid,
                "-m",
                "forged merge",
            )
            .stdout.decode("ascii")
            .strip()
        )
        repository._update_ref_locked(
            first.candidate_ref,
            new=merge,
            expected=first.commit_oid,
        )

    with pytest.raises(PackageRefConflict, match="outside the accepted"):
        _prepare(
            repository,
            22,
            "create",
            _tree(("router.py", b"first", REGULAR_FILE_MODE)),
        )

    with repository_operation_lock(layout, exclusive=False):
        repository._update_ref_locked(
            first.accepted_ref,
            new=merge,
            expected=first.commit_oid,
        )
    with pytest.raises(PackageRefConflict, match="not rooted and linear"):
        _prepare(
            repository,
            22,
            "create",
            _tree(("router.py", b"first", REGULAR_FILE_MODE)),
        )


def test_atomic_advance_requires_candidate_and_existing_base(tmp_path: Path) -> None:
    _layout, repository, _releases = _store(tmp_path)
    initial = _prepare(
        repository,
        24,
        "initial",
        _tree(("router.py", b"initial", REGULAR_FILE_MODE)),
    )
    repository.advance_accepted(initial)
    repository.delete_job_refs(24, "initial")
    changed = _prepare_existing(
        repository,
        24,
        "change",
        _tree(("router.py", b"changed", REGULAR_FILE_MODE)),
    )
    assert changed.base_oid == initial.commit_oid
    repository.delete_ref(changed.base_ref, expected=changed.base_oid)

    with pytest.raises(PackageRefConflict):
        repository.advance_accepted(changed)
    assert repository.accepted_commit(24) == initial.commit_oid

    repository.retain_publication_base(24, "change-2")
    changed_again = _prepare_existing(
        repository,
        24,
        "change-2",
        _tree(("router.py", b"changed again", REGULAR_FILE_MODE)),
    )
    repository.delete_publishing_candidate(24, "change-2")
    with pytest.raises(PackageRefConflict):
        repository.advance_accepted(changed_again)
    assert repository.accepted_commit(24) == initial.commit_oid


def test_rewind_new_package_preserves_only_advanced_ownership(tmp_path: Path) -> None:
    _layout, repository, _releases = _store(tmp_path)
    first = _prepare(
        repository,
        25,
        "create",
        _tree(("router.py", b"first", REGULAR_FILE_MODE)),
    )
    assert (
        repository.rewind_unadvanced_candidate(
            25,
            "create",
            is_new_package=True,
        )
        is AcceptedRefState.UNCHANGED
    )
    assert repository.publishing_candidate(25, "create") is None
    assert repository.accepted_commit(25) is None

    first = _prepare(
        repository,
        25,
        "create",
        _tree(("router.py", b"first", REGULAR_FILE_MODE)),
    )
    repository.advance_accepted(first)
    assert (
        repository.rewind_unadvanced_candidate(
            25,
            "create",
            is_new_package=True,
        )
        is AcceptedRefState.ADVANCED
    )
    assert repository.publishing_candidate(25, "create") == first.commit_oid

    second = _prepare(
        repository,
        25,
        "create",
        _tree(("router.py", b"second", REGULAR_FILE_MODE)),
    )
    assert repository.publishing_candidate(25, "create") == second.commit_oid
    assert (
        repository.rewind_unadvanced_candidate(
            25,
            "create",
            is_new_package=True,
        )
        is AcceptedRefState.ADVANCED
    )
    assert repository.accepted_commit(25) == first.commit_oid
    assert repository.publishing_candidate(25, "create") == first.commit_oid


def test_rewind_existing_package_discards_only_unadvanced_revision(
    tmp_path: Path,
) -> None:
    _layout, repository, _releases = _store(tmp_path)
    initial = _prepare(
        repository,
        26,
        "initial",
        _tree(("router.py", b"initial", REGULAR_FILE_MODE)),
    )
    repository.advance_accepted(initial)
    repository.delete_job_refs(26, "initial")
    second = _prepare_existing(
        repository,
        26,
        "change",
        _tree(("router.py", b"second", REGULAR_FILE_MODE)),
    )
    assert (
        repository.rewind_unadvanced_candidate(
            26,
            "change",
            is_new_package=False,
        )
        is AcceptedRefState.UNCHANGED
    )
    assert repository.accepted_commit(26) == initial.commit_oid
    assert repository.publishing_candidate(26, "change") is None

    second = _prepare_existing(
        repository,
        26,
        "change",
        _tree(("router.py", b"second", REGULAR_FILE_MODE)),
    )
    repository.advance_accepted(second)
    third = _prepare_existing(
        repository,
        26,
        "change",
        _tree(("router.py", b"third", REGULAR_FILE_MODE)),
    )
    assert (
        repository.rewind_unadvanced_candidate(
            26,
            "change",
            is_new_package=False,
        )
        is AcceptedRefState.ADVANCED
    )
    assert repository.accepted_commit(26) == second.commit_oid
    assert repository.publishing_candidate(26, "change") == second.commit_oid
    assert repository.commit_parents(third.commit_oid) == (second.commit_oid,)


def test_rewind_fails_closed_when_package_kind_or_base_is_wrong(tmp_path: Path) -> None:
    _layout, repository, _releases = _store(tmp_path)
    initial = _prepare(
        repository,
        27,
        "initial",
        _tree(("router.py", b"initial", REGULAR_FILE_MODE)),
    )
    repository.advance_accepted(initial)

    assert (
        repository.rewind_unadvanced_candidate(
            27,
            "initial",
            is_new_package=False,
        )
        is AcceptedRefState.UNKNOWN
    )
    repository.retain_publication_base(27, "existing")
    assert (
        repository.rewind_unadvanced_candidate(
            27,
            "existing",
            is_new_package=True,
        )
        is AcceptedRefState.UNKNOWN
    )


def test_symbolic_managed_ref_fails_closed(tmp_path: Path) -> None:
    layout, repository, _releases = _store(tmp_path)
    prepared = _prepare(
        repository,
        16,
        "source",
        _tree(("router.py", b"source", REGULAR_FILE_MODE)),
    )
    repository.advance_accepted(prepared)
    repository._git(
        "symbolic-ref",
        layout.accepted_ref(17),
        layout.accepted_ref(16),
    )

    with pytest.raises(PackageRepositoryError, match="must not be symbolic"):
        repository.accepted_commit(17)


def test_accepted_ref_reply_loss_is_safely_recoverable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _layout, repository, _releases = _store(tmp_path)
    prepared = _prepare(
        repository,
        18,
        "lost-reply",
        _tree(("router.py", b"accepted", REGULAR_FILE_MODE)),
    )
    git = repository._git
    lose_reply = True

    def git_with_lost_update_reply(*arguments, **kwargs):
        nonlocal lose_reply
        result = git(*arguments, **kwargs)
        if arguments[:2] == ("update-ref", "--stdin") and lose_reply:
            lose_reply = False
            raise PackageRepositoryTimeout("simulated lost update-ref reply")
        return result

    monkeypatch.setattr(repository, "_git", git_with_lost_update_reply)
    with pytest.raises(PackageRepositoryTimeout, match="lost update-ref reply"):
        repository.advance_accepted(prepared)
    monkeypatch.setattr(repository, "_git", git)

    assert repository.accepted_commit(18) == prepared.commit_oid
    assert repository.advance_accepted(prepared) == prepared.commit_oid


def test_prepare_holds_shared_lock_through_candidate_ref_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout, repository, _releases = _store(tmp_path)
    contender = PackageRepository(layout)
    observed = []
    write_tree = repository._write_tree_locked

    def observe_lock(tree: PackageTree) -> str:
        observed.append(
            contender.maybe_maintain(
                now=datetime.now(UTC),
                min_interval=timedelta(0),
            ).status
        )
        return write_tree(tree)

    monkeypatch.setattr(repository, "_write_tree_locked", observe_lock)
    prepared = _prepare(
        repository,
        29,
        "locked-prepare",
        _tree(("router.py", b"locked", REGULAR_FILE_MODE)),
    )

    assert observed == [GitMaintenanceStatus.BUSY]
    assert repository.publishing_candidate(29, "locked-prepare") == (
        prepared.commit_oid
    )


def test_ref_transactions_sync_parent_directories_on_normal_and_recovery_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout, repository, _releases = _store(tmp_path)
    synchronize = repository_refs_module.sync_directory_durably
    synchronized: list[Path] = []

    def observe(path: Path) -> None:
        synchronized.append(path)
        synchronize(path)

    monkeypatch.setattr(
        repository_refs_module,
        "sync_directory_durably",
        observe,
    )
    tree = _tree(("router.py", b"durable refs", REGULAR_FILE_MODE))
    prepared = _prepare(repository, 33, "durable", tree)
    job_parent = layout.repository / "refs/packages/33/publishing/durable"
    package_parent = layout.repository / "refs/packages/33"
    assert job_parent in synchronized
    assert layout.repository in synchronized

    synchronized.clear()
    reconstructed = _prepare(repository, 33, "durable", tree)
    assert reconstructed.commit_oid == prepared.commit_oid
    assert job_parent in synchronized

    synchronized.clear()
    repository.advance_accepted(prepared)
    assert package_parent in synchronized
    assert job_parent in synchronized

    synchronized.clear()
    # The stale expected value forces advance_accepted through its exact
    # three-ref verification recovery transaction.
    repository.advance_accepted(prepared)
    assert package_parent in synchronized
    assert job_parent in synchronized

    repository.delete_job_refs(33, "durable")
    synchronized.clear()
    assert repository.delete_job_refs(33, "durable") == ()
    assert layout.repository in synchronized
    assert any(
        path == package_parent or package_parent in path.parents
        for path in synchronized
    )


def test_ref_directory_sync_failure_recovers_without_a_second_commit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout, repository, _releases = _store(tmp_path)
    synchronize = repository_refs_module.sync_directory_durably
    failed = False
    job_parent = layout.repository / "refs/packages/34/publishing/recovery"

    def fail_once(path: Path) -> None:
        nonlocal failed
        if path == job_parent and not failed:
            failed = True
            raise SitePackageError("simulated ref parent fsync failure")
        synchronize(path)

    monkeypatch.setattr(
        repository_refs_module,
        "sync_directory_durably",
        fail_once,
    )
    tree = _tree(("router.py", b"recover ref fsync", REGULAR_FILE_MODE))
    with pytest.raises(PackageRepositoryError, match="could not be synchronized"):
        _prepare(repository, 34, "recovery", tree)
    retained = repository.publishing_candidate(34, "recovery")
    assert retained is not None

    recovered = _prepare(repository, 34, "recovery", tree)
    assert recovered.commit_oid == retained
    repository.advance_accepted(recovered)
