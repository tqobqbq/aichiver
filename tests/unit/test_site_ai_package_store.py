from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
from threading import Event
import time

import pytest

import webarchiver.site_ai.package_tree as package_tree_module
import webarchiver.site_ai.package_layout as package_layout_module
import webarchiver.site_ai.package_releases as package_releases_module
import webarchiver.site_ai.package_repository as package_repository_module
from webarchiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN
from webarchiver.site_ai.errors import SitePackageError
from webarchiver.site_ai.package_layout import PackageLayout, PackageLayoutError
from webarchiver.site_ai.package_releases import (
    PackageReleaseError,
    PackageReleaseStore,
    RuntimePointerConflict,
)
from webarchiver.site_ai.package_repository import (
    AcceptedRefState,
    GitMaintenanceStatus,
    PackageRefConflict,
    PackageRepository,
    PackageRepositoryError,
    PackageRepositoryTimeout,
    repository_operation_lock,
)
from webarchiver.site_ai.package_tree import (
    EXECUTABLE_FILE_MODE,
    PackageTree,
    PackageTreeCaptureLimits,
    PackageTreeChanged,
    PackageTreeEntry,
    PackageTreeError,
    PackageTreeLimitExceeded,
    REGULAR_FILE_MODE,
    SITE_AI_CANDIDATE_TREE_LIMITS,
)


def _store(
    tmp_path: Path,
) -> tuple[PackageLayout, PackageRepository, PackageReleaseStore]:
    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=default,
        project_root=project,
    )
    repository = PackageRepository(layout)
    repository.ensure()
    return layout, repository, PackageReleaseStore(layout, repository)


def _tree(*entries: tuple[str, bytes, int]) -> PackageTree:
    return PackageTree.from_entries(
        PackageTreeEntry(path=path, data=data, mode=mode)
        for path, data, mode in entries
    )


def _prepare(
    repository: PackageRepository,
    package_id: int,
    job_id: str,
    tree: PackageTree,
    *,
    is_new_package: bool = True,
):
    return repository.prepare_accepted(
        package_id=package_id,
        job_id=job_id,
        candidate=tree,
        expected_digest=tree.digest,
        is_new_package=is_new_package,
    )


def _prepare_existing(
    repository: PackageRepository,
    package_id: int,
    job_id: str,
    tree: PackageTree,
):
    if repository.publishing_base(package_id, job_id) is None:
        repository.retain_publication_base(package_id, job_id)
    return _prepare(
        repository,
        package_id,
        job_id,
        tree,
        is_new_package=False,
    )


def test_layout_resolves_parent_symlinks_before_enforcing_store_separation(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    alias = tmp_path / "outside-looking-alias"
    alias.symlink_to(project, target_is_directory=True)

    with pytest.raises(PackageLayoutError, match="outside the main project"):
        PackageLayout(
            state_root=alias / "package-state",
            default_package_root=default,
            project_root=project,
        )


def test_layout_requires_default_package_to_belong_to_main_project(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    default = tmp_path / "other-project" / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)

    with pytest.raises(PackageLayoutError, match="inside the main project"):
        PackageLayout(
            state_root=tmp_path / "package-state",
            default_package_root=default,
            project_root=project,
        )


def test_package_ids_use_full_signed_int32_with_zero_reserved_for_default(
    tmp_path: Path,
) -> None:
    layout, _repository, _releases = _store(tmp_path)

    for value in (SIGNED_INT32_MIN, -1, 0, 1, SIGNED_INT32_MAX):
        assert package_layout_module.package_id(value) == value
        assert package_layout_module.package_id(str(value)) == value
        if value != 0:
            assert package_layout_module.nondefault_package_id(value) == value

    assert layout.accepted_ref(SIGNED_INT32_MIN) == (
        f"refs/packages/{SIGNED_INT32_MIN}/accepted"
    )
    assert layout.package_releases(SIGNED_INT32_MIN).name == str(SIGNED_INT32_MIN)
    assert layout.pointer(SIGNED_INT32_MIN).name == f"{SIGNED_INT32_MIN}.json"
    assert layout.pointer_lock(SIGNED_INT32_MIN).name == f"{SIGNED_INT32_MIN}.lock"
    assert layout.candidate(str(SIGNED_INT32_MIN)).name == str(SIGNED_INT32_MIN)
    assert layout.publishing_ref(
        SIGNED_INT32_MIN,
        str(SIGNED_INT32_MIN),
        "candidate",
    ) == (
        f"refs/packages/{SIGNED_INT32_MIN}/publishing/"
        f"{SIGNED_INT32_MIN}/candidate"
    )

    with pytest.raises(PackageLayoutError, match="package 0"):
        package_layout_module.nondefault_package_id(0)
    with pytest.raises(PackageLayoutError, match="package 0"):
        layout.accepted_ref(0)
    for invalid in (
        True,
        SIGNED_INT32_MIN - 1,
        SIGNED_INT32_MAX + 1,
        "-01",
        "-0",
        "+1",
        " -1",
        "-1 ",
    ):
        with pytest.raises(PackageLayoutError):
            package_layout_module.package_id(invalid)
    for invalid_job in (
        "-0",
        "-01",
        str(SIGNED_INT32_MIN - 1),
        "-unsafe",
        "../-1",
    ):
        with pytest.raises(PackageLayoutError):
            package_layout_module.normalize_job_id(invalid_job)


def test_layout_durably_creates_every_missing_ancestor_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "outer" / "inner" / "package-state",
        default_package_root=default,
        project_root=project,
    )
    synced: list[Path] = []
    monkeypatch.setattr(
        package_layout_module,
        "_sync_directory",
        lambda path: synced.append(path),
    )

    layout.ensure_directories()

    assert synced[:8] == [
        tmp_path,
        tmp_path.parent,
        tmp_path / "outer",
        tmp_path,
        tmp_path / "outer" / "inner",
        tmp_path / "outer",
        layout.state_root,
        tmp_path / "outer" / "inner",
    ]
    first_pass = tuple(synced)
    layout.ensure_directories()
    assert tuple(synced) == first_pass


def test_repository_operation_lock_serializes_independent_instances(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    first = PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=default,
        project_root=project,
    )
    second = PackageLayout(
        state_root=first.state_root,
        default_package_root=default,
        project_root=project,
    )
    holder_entered = Event()
    release_holder = Event()
    contender_started = Event()
    contender_entered = Event()

    def hold() -> None:
        with repository_operation_lock(first):
            holder_entered.set()
            assert release_holder.wait(timeout=2)

    def contend() -> None:
        contender_started.set()
        with repository_operation_lock(second):
            contender_entered.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        holder = pool.submit(hold)
        assert holder_entered.wait(timeout=2)
        contender = pool.submit(contend)
        assert contender_started.wait(timeout=2)
        assert not contender_entered.wait(timeout=0.1)
        release_holder.set()
        holder.result(timeout=2)
        contender.result(timeout=2)
    assert contender_entered.is_set()


def test_repository_operation_lock_supports_shared_holders_and_rejects_symlink(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=default,
        project_root=project,
    )
    shared_entered = Event()

    def share() -> None:
        with repository_operation_lock(layout, exclusive=False):
            shared_entered.set()

    with repository_operation_lock(layout, exclusive=False):
        with ThreadPoolExecutor(max_workers=1) as pool:
            shared = pool.submit(share)
            assert shared_entered.wait(timeout=2)
            shared.result(timeout=2)

    layout.repository_lock.unlink()
    outside = tmp_path / "outside.lock"
    outside.touch()
    layout.repository_lock.symlink_to(outside)
    with pytest.raises(PackageRepositoryError, match="lock cannot be opened"):
        with repository_operation_lock(layout):
            pass


def test_repository_operation_lock_rejects_replacement_during_use(
    tmp_path: Path,
) -> None:
    layout, _repository, _releases = _store(tmp_path)

    with pytest.raises(PackageRepositoryError, match=r"lock (?:path )?changed"):
        with repository_operation_lock(layout):
            layout.repository_lock.unlink()
            layout.repository_lock.write_bytes(b"replacement")


def test_git_child_retains_repository_lock_after_parent_sigkill(
    tmp_path: Path,
) -> None:
    layout, _repository, _releases = _store(tmp_path)
    child_pid_file = tmp_path / "orphan-git-child.pid"
    child_code = (
        "from pathlib import Path; import os, time; "
        f"Path({str(child_pid_file)!r}).write_text(str(os.getpid())); "
        "time.sleep(60)"
    )
    parent_code = (
        "import sys; from pathlib import Path; "
        "from webarchiver.site_ai.package_layout import PackageLayout; "
        "from webarchiver.site_ai.package_repository import "
        "PackageRepository, repository_operation_lock; "
        f"layout=PackageLayout(state_root=Path({str(layout.state_root)!r}), "
        f"default_package_root=Path({str(layout.default_package_root)!r}), "
        f"project_root=Path({str(layout.project_root)!r})); "
        "repository=PackageRepository(layout); "
        "guard=repository_operation_lock(layout, exclusive=False); "
        "guard.__enter__(); "
        f"repository._run(sys.executable, '-c', {child_code!r})"
    )
    environment = os.environ.copy()
    source_root = str(Path.cwd() / "src")
    environment["PYTHONPATH"] = os.pathsep.join(
        value
        for value in (source_root, environment.get("PYTHONPATH"))
        if value
    )
    parent = subprocess.Popen(
        [sys.executable, "-c", parent_code],
        cwd=Path.cwd(),
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    child_pid: int | None = None
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if child_pid_file.exists():
                child_pid = int(child_pid_file.read_text())
                break
            if parent.poll() is not None:
                raise AssertionError("lock-holder parent exited before its Git child")
            time.sleep(0.01)
        assert child_pid is not None

        os.kill(parent.pid, signal.SIGKILL)
        parent.wait(timeout=2)
        with repository_operation_lock(
            layout,
            exclusive=True,
            blocking=False,
        ) as blocked:
            assert blocked.acquired is False
    finally:
        if parent.poll() is None:
            parent.kill()
            parent.wait(timeout=2)
        if child_pid is not None:
            try:
                os.kill(child_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    acquired = False
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        with repository_operation_lock(
            layout,
            exclusive=True,
            blocking=False,
        ) as recovered:
            acquired = recovered.acquired
        if acquired:
            break
        time.sleep(0.01)
    assert acquired is True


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
    sync_tree = package_repository_module.sync_directory_tree_durably
    attempts = 0

    def lose_first_barrier(path: Path) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise SitePackageError("simulated repository fsync failure")
        sync_tree(path)

    monkeypatch.setattr(
        package_repository_module,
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


def test_tree_captures_nested_unicode_bytes_and_executable_mode(
    tmp_path: Path,
) -> None:
    root = tmp_path / "candidate"
    nested = root / "模块 with space" / "deep"
    nested.mkdir(parents=True)
    script = nested / "抓取.py"
    script.write_bytes(b"#!/usr/bin/env python3\r\nprint('ok')\r\n")
    script.chmod(0o750)
    (root / "router.py").write_bytes(b"def run(ctx, request):\n    return None\n")

    captured = PackageTree.capture(root)

    entry = captured.get("模块 with space/deep/抓取.py")
    assert entry is not None
    assert entry.data.endswith(b"\r\n")
    assert entry.mode == EXECUTABLE_FILE_MODE
    assert len(captured.digest) == 64


@pytest.mark.parametrize(
    "field_name",
    [
        "max_files",
        "max_entries",
        "max_file_bytes",
        "max_total_bytes",
        "max_depth",
        "max_total_path_bytes",
    ],
)
@pytest.mark.parametrize("invalid", [-1, True, 1.5])
def test_tree_capture_limits_require_non_negative_integers(
    field_name: str,
    invalid: object,
) -> None:
    with pytest.raises(ValueError, match=rf"^{field_name} must be"):
        PackageTreeCaptureLimits(**{field_name: invalid})  # type: ignore[arg-type]


def test_tree_capture_file_size_boundary_is_exact(tmp_path: Path) -> None:
    root = tmp_path / "candidate"
    root.mkdir()
    payload = root / "PRIVATE_FILE_LIMIT_SENTINEL.bin"
    payload.write_bytes(b"1234")
    limits = replace(SITE_AI_CANDIDATE_TREE_LIMITS, max_file_bytes=4)

    assert PackageTree.capture(root, limits=limits).get(payload.name) is not None
    payload.write_bytes(b"12345")

    with pytest.raises(PackageTreeLimitExceeded) as captured:
        PackageTree.capture(root, limits=limits)
    assert str(captured.value) == "package tree exceeds capture limits"
    assert payload.name not in str(captured.value)
    assert os.fspath(root) not in str(captured.value)


def test_tree_capture_total_size_boundary_is_exact(tmp_path: Path) -> None:
    root = tmp_path / "candidate"
    root.mkdir()
    (root / "a.bin").write_bytes(b"12")
    second = root / "b.bin"
    second.write_bytes(b"345")
    limits = replace(
        SITE_AI_CANDIDATE_TREE_LIMITS,
        max_file_bytes=4,
        max_total_bytes=5,
    )

    assert len(PackageTree.capture(root, limits=limits).entries) == 2
    second.write_bytes(b"3456")

    with pytest.raises(PackageTreeLimitExceeded):
        PackageTree.capture(root, limits=limits)


def test_tree_capture_file_and_entry_count_boundaries_are_exact(
    tmp_path: Path,
) -> None:
    root = tmp_path / "candidate"
    nested = root / "nested"
    nested.mkdir(parents=True)
    (nested / "a.py").write_bytes(b"")
    file_limits = replace(SITE_AI_CANDIDATE_TREE_LIMITS, max_files=1)
    entry_limits = replace(SITE_AI_CANDIDATE_TREE_LIMITS, max_entries=2)

    assert len(PackageTree.capture(root, limits=file_limits).entries) == 1
    assert len(PackageTree.capture(root, limits=entry_limits).entries) == 1
    (root / "b.py").write_bytes(b"")

    with pytest.raises(PackageTreeLimitExceeded):
        PackageTree.capture(root, limits=file_limits)
    with pytest.raises(PackageTreeLimitExceeded):
        PackageTree.capture(root, limits=entry_limits)


def test_tree_capture_depth_boundary_is_exact(tmp_path: Path) -> None:
    root = tmp_path / "candidate"
    nested = root / "one" / "two"
    nested.mkdir(parents=True)
    (nested / "payload.py").write_bytes(b"")

    accepted = replace(SITE_AI_CANDIDATE_TREE_LIMITS, max_depth=3)
    rejected = replace(SITE_AI_CANDIDATE_TREE_LIMITS, max_depth=2)
    assert len(PackageTree.capture(root, limits=accepted).entries) == 1
    with pytest.raises(PackageTreeLimitExceeded):
        PackageTree.capture(root, limits=rejected)


def test_tree_capture_cumulative_path_bytes_boundary_is_exact(
    tmp_path: Path,
) -> None:
    root = tmp_path / "candidate"
    root.mkdir()
    (root / "a").write_bytes(b"")
    (root / "é").write_bytes(b"")

    accepted = replace(SITE_AI_CANDIDATE_TREE_LIMITS, max_total_path_bytes=3)
    rejected = replace(SITE_AI_CANDIDATE_TREE_LIMITS, max_total_path_bytes=2)
    assert len(PackageTree.capture(root, limits=accepted).entries) == 2
    with pytest.raises(PackageTreeLimitExceeded):
        PackageTree.capture(root, limits=rejected)


def test_tree_capture_reads_one_byte_past_stat_budget_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "candidate"
    root.mkdir()
    payload = root / "payload.bin"
    payload.write_bytes(b"1234")
    limits = replace(
        SITE_AI_CANDIDATE_TREE_LIMITS,
        max_file_bytes=4,
        max_total_bytes=4,
    )
    real_open = package_tree_module.os.open
    real_read = package_tree_module.os.read
    payload_descriptor: int | None = None
    grew = False

    def track_open(
        path: str | Path,
        flags: int,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal payload_descriptor
        descriptor = real_open(path, flags, dir_fd=dir_fd)
        if path == payload.name and dir_fd is not None:
            payload_descriptor = descriptor
        return descriptor

    def grow_before_read(descriptor: int, size: int) -> bytes:
        nonlocal grew
        if descriptor == payload_descriptor and not grew:
            grew = True
            with payload.open("ab") as stream:
                stream.write(b"5")
        return real_read(descriptor, size)

    monkeypatch.setattr(package_tree_module.os, "open", track_open)
    monkeypatch.setattr(package_tree_module.os, "read", grow_before_read)
    with pytest.raises(PackageTreeLimitExceeded):
        PackageTree.capture(root, limits=limits)
    assert grew


def test_tree_capture_rejects_file_to_symlink_open_race(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "candidate"
    root.mkdir()
    payload = root / "payload.bin"
    moved = root / "moved.bin"
    payload.write_bytes(b"payload")
    real_open = package_tree_module.os.open
    swapped = False

    def swap_before_open(
        path: str | Path,
        flags: int,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal swapped
        if path == payload.name and dir_fd is not None and not swapped:
            swapped = True
            payload.rename(moved)
            payload.symlink_to(moved)
        return real_open(path, flags, dir_fd=dir_fd)

    monkeypatch.setattr(package_tree_module.os, "open", swap_before_open)
    with pytest.raises(PackageTreeChanged):
        PackageTree.capture(root)
    assert swapped


def test_tree_capture_bounded_and_unbounded_digests_match(tmp_path: Path) -> None:
    root = tmp_path / "candidate"
    nested = root / "unicode-模块"
    nested.mkdir(parents=True)
    (root / "router.py").write_bytes(b"router")
    (nested / "payload.bin").write_bytes(b"payload")

    assert PackageTree.capture(root).digest == PackageTree.capture(
        root,
        limits=None,
    ).digest


@pytest.mark.parametrize(
    "changed",
    [
        _tree(("renamed.py", b"one", REGULAR_FILE_MODE)),
        _tree(("a.py", b"two", REGULAR_FILE_MODE)),
        _tree(("a.py", b"one", EXECUTABLE_FILE_MODE)),
        _tree(
            ("a.py", b"one", REGULAR_FILE_MODE),
            ("nested/new file.txt", b"", REGULAR_FILE_MODE),
        ),
    ],
)
def test_tree_digest_covers_path_content_mode_and_membership(
    changed: PackageTree,
) -> None:
    original = _tree(("a.py", b"one", REGULAR_FILE_MODE))
    assert changed.digest != original.digest


@pytest.mark.parametrize(
    ("relative", "kind"),
    [
        (".git/config", "file"),
        ("nested/__pycache__/module.pyc", "file"),
        ("nested/.tox/result.txt", "file"),
        ("nested/empty", "directory"),
        ("linked.py", "symlink"),
        ("pipe", "fifo"),
    ],
)
def test_tree_rejects_non_publishable_entries(
    tmp_path: Path,
    relative: str,
    kind: str,
) -> None:
    root = tmp_path / "candidate"
    root.mkdir()
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    if kind == "file":
        target.write_bytes(b"generated")
    elif kind == "directory":
        target.mkdir()
    elif kind == "symlink":
        target.symlink_to(root / "missing")
    else:
        os.mkfifo(target)

    with pytest.raises(PackageTreeError):
        PackageTree.capture(root)


def test_tree_rejects_top_level_python_cache_with_exact_error(
    tmp_path: Path,
) -> None:
    root = tmp_path / "package-zero"
    cache = root / "__pycache__"
    cache.mkdir(parents=True)
    marker = cache / "router.cpython-313.pyc"
    marker.write_bytes(b"generated")

    with pytest.raises(
        PackageTreeError,
        match=r"^generated cache directory is not accepted: __pycache__$",
    ):
        PackageTree.capture(root)

    assert marker.read_bytes() == b"generated"


def test_tree_rejects_cache_paths_and_file_prefix_collisions_from_entries() -> None:
    with pytest.raises(PackageTreeError):
        _tree(("nested/__pycache__/x.py", b"", REGULAR_FILE_MODE))

    with pytest.raises(PackageTreeError, match="file/directory collision"):
        _tree(
            ("module", b"file", REGULAR_FILE_MODE),
            ("module/child.py", b"child", REGULAR_FILE_MODE),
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
        ("router.py", b"def run(ctx, request): return None\n", REGULAR_FILE_MODE),
        ("lifecycle.py", b"def prepare(ctx): pass\n", REGULAR_FILE_MODE),
    )
    initial = _prepare(repository, 8, "initial", initial_tree)
    repository.advance_accepted(initial)

    changed_tree = _tree(
        ("router.py", b"def run(ctx, request): return None\n", REGULAR_FILE_MODE),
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
        merge = repository._git(
            "commit-tree",
            first.tree_oid,
            "-p",
            first.commit_oid,
            "-p",
            other.commit_oid,
            "-m",
            "forged merge",
        ).stdout.decode("ascii").strip()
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
    assert repository.rewind_unadvanced_candidate(
        25,
        "create",
        is_new_package=True,
    ) is AcceptedRefState.UNCHANGED
    assert repository.publishing_candidate(25, "create") is None
    assert repository.accepted_commit(25) is None

    first = _prepare(
        repository,
        25,
        "create",
        _tree(("router.py", b"first", REGULAR_FILE_MODE)),
    )
    repository.advance_accepted(first)
    assert repository.rewind_unadvanced_candidate(
        25,
        "create",
        is_new_package=True,
    ) is AcceptedRefState.ADVANCED
    assert repository.publishing_candidate(25, "create") == first.commit_oid

    second = _prepare(
        repository,
        25,
        "create",
        _tree(("router.py", b"second", REGULAR_FILE_MODE)),
    )
    assert repository.publishing_candidate(25, "create") == second.commit_oid
    assert repository.rewind_unadvanced_candidate(
        25,
        "create",
        is_new_package=True,
    ) is AcceptedRefState.ADVANCED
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
    assert repository.rewind_unadvanced_candidate(
        26,
        "change",
        is_new_package=False,
    ) is AcceptedRefState.UNCHANGED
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
    assert repository.rewind_unadvanced_candidate(
        26,
        "change",
        is_new_package=False,
    ) is AcceptedRefState.ADVANCED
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

    assert repository.rewind_unadvanced_candidate(
        27,
        "initial",
        is_new_package=False,
    ) is AcceptedRefState.UNKNOWN
    repository.retain_publication_base(27, "existing")
    assert repository.rewind_unadvanced_candidate(
        27,
        "existing",
        is_new_package=True,
    ) is AcceptedRefState.UNKNOWN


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

    def timeout(*_args, **kwargs):
        observed.append(kwargs["timeout"])
        raise package_repository_module.subprocess.TimeoutExpired(
            "git", kwargs["timeout"]
        )

    monkeypatch.setattr(package_repository_module.subprocess, "run", timeout)
    repository = PackageRepository(layout, git_timeout_seconds=0.25)

    with pytest.raises(PackageRepositoryTimeout, match="Git deadline"):
        repository.ensure()
    assert observed == [0.25]


def test_package_repository_ignores_ambient_git_namespace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GIT_NAMESPACE", "ambient-shadow")
    layout, repository, _releases = _store(tmp_path)
    prepared = _prepare(
        repository,
        15,
        "namespace",
        _tree(("router.py", b"canonical ref", REGULAR_FILE_MODE)),
    )
    repository.advance_accepted(prepared)

    monkeypatch.delenv("GIT_NAMESPACE")
    clean_process_view = PackageRepository(layout)
    assert clean_process_view.accepted_commit(15) == prepared.commit_oid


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


def test_tree_for_commit_is_strictly_read_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _layout, repository, _releases = _store(tmp_path)
    tree = _tree(("router.py", b"read only", REGULAR_FILE_MODE))
    prepared = _prepare(repository, 28, "read-only", tree)

    def reject_write(_tree: PackageTree) -> str:
        raise AssertionError("tree_for_commit attempted an object write")

    monkeypatch.setattr(repository, "_write_tree_locked", reject_write)
    assert repository.tree_for_commit(prepared.commit_oid) == tree


def test_tree_for_commit_accepts_exact_git_tree_capture_boundaries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _layout, repository, _releases = _store(tmp_path)
    tree = _tree(
        ("b", b"345", REGULAR_FILE_MODE),
        ("nested/a", b"12", EXECUTABLE_FILE_MODE),
    )
    prepared = _prepare(repository, 30, "bounded-read", tree)
    exact = PackageTreeCaptureLimits(
        max_files=2,
        max_entries=3,
        max_file_bytes=3,
        max_total_bytes=5,
        max_depth=2,
        max_total_path_bytes=15,
    )
    monkeypatch.setattr(
        package_repository_module,
        "SITE_AI_CANDIDATE_TREE_LIMITS",
        exact,
    )

    assert repository.tree_for_commit(prepared.commit_oid) == tree


@pytest.mark.parametrize(
    ("field_name", "rejected_value"),
    [
        ("max_files", 1),
        ("max_entries", 2),
        ("max_file_bytes", 2),
        ("max_total_bytes", 4),
        ("max_depth", 1),
        ("max_total_path_bytes", 14),
    ],
)
def test_tree_for_commit_preflights_every_git_tree_capture_limit_before_blobs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    field_name: str,
    rejected_value: int,
) -> None:
    _layout, repository, _releases = _store(tmp_path)
    tree = _tree(
        ("b", b"345", REGULAR_FILE_MODE),
        ("nested/a", b"12", EXECUTABLE_FILE_MODE),
    )
    prepared = _prepare(repository, 31, f"reject-{field_name}", tree)
    exact = PackageTreeCaptureLimits(
        max_files=2,
        max_entries=3,
        max_file_bytes=3,
        max_total_bytes=5,
        max_depth=2,
        max_total_path_bytes=15,
    )
    monkeypatch.setattr(
        package_repository_module,
        "SITE_AI_CANDIDATE_TREE_LIMITS",
        replace(exact, **{field_name: rejected_value}),
    )
    bounded_git = repository._git_bounded_stdout
    commands: list[str] = []

    def observe_bounded_git(*arguments: str, **kwargs):
        commands.append(arguments[0])
        return bounded_git(*arguments, **kwargs)

    monkeypatch.setattr(repository, "_git_bounded_stdout", observe_bounded_git)

    with pytest.raises(PackageTreeLimitExceeded) as captured:
        repository.tree_for_commit(prepared.commit_oid)
    assert str(captured.value) == "package tree exceeds capture limits"
    assert field_name not in str(captured.value)
    assert commands == ["ls-tree"]


def test_bounded_git_reader_stops_one_byte_past_tree_listing_budget(
    tmp_path: Path,
) -> None:
    _layout, repository, _releases = _store(tmp_path)
    sentinel = "PRIVATE_GIT_TREE_OUTPUT_SENTINEL"

    with pytest.raises(PackageTreeLimitExceeded) as captured:
        repository._run_bounded_stdout(
            sys.executable,
            "-c",
            f"import os; os.write(1, {sentinel!r}.encode())",
            max_stdout_bytes=4,
            tree_limit_on_stdout=True,
        )

    assert str(captured.value) == "package tree exceeds capture limits"
    assert sentinel not in str(captured.value)


def test_bounded_git_blob_reader_rejects_declared_size_mismatch(
    tmp_path: Path,
) -> None:
    _layout, repository, _releases = _store(tmp_path)

    with pytest.raises(
        PackageRepositoryError,
        match=r"^Git package blob size is inconsistent$",
    ):
        repository._run_bounded_stdout(
            sys.executable,
            "-c",
            "import os; os.write(1, b'12345')",
            max_stdout_bytes=4,
            tree_limit_on_stdout=False,
        )


def test_bounded_git_reader_enforces_repository_deadline(tmp_path: Path) -> None:
    layout, _repository, _releases = _store(tmp_path)
    repository = PackageRepository(layout, git_timeout_seconds=0.05)

    with pytest.raises(PackageRepositoryTimeout, match="Git deadline"):
        repository._run_bounded_stdout(
            sys.executable,
            "-c",
            "import time; time.sleep(10)",
            max_stdout_bytes=4,
            tree_limit_on_stdout=True,
        )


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
    synchronize = package_repository_module.sync_directory_durably
    synchronized: list[Path] = []

    def observe(path: Path) -> None:
        synchronized.append(path)
        synchronize(path)

    monkeypatch.setattr(
        package_repository_module,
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
    synchronize = package_repository_module.sync_directory_durably
    failed = False
    job_parent = layout.repository / "refs/packages/34/publishing/recovery"

    def fail_once(path: Path) -> None:
        nonlocal failed
        if path == job_parent and not failed:
            failed = True
            raise SitePackageError("simulated ref parent fsync failure")
        synchronize(path)

    monkeypatch.setattr(
        package_repository_module,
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


def test_repository_ensure_removes_only_canonical_stale_managed_ref_locks(
    tmp_path: Path,
) -> None:
    layout, _repository, _releases = _store(tmp_path)
    package_refs = layout.repository / "refs/packages/35"
    package_refs.mkdir(parents=True)
    accepted_lock = package_refs / "accepted.lock"
    accepted_lock.write_bytes(b"stale")
    packed_lock = layout.repository / "packed-refs.lock"
    packed_lock.write_bytes(b"stale")

    PackageRepository(layout).ensure()
    assert not accepted_lock.exists()
    assert not packed_lock.exists()

    invalid = package_refs / "unexpected.lock"
    invalid.write_bytes(b"do not guess")
    with pytest.raises(PackageRepositoryError, match="invalid managed Git ref lock"):
        PackageRepository(layout).ensure()
    assert invalid.read_bytes() == b"do not guess"


def test_stale_ref_lock_cleanup_retries_directory_barrier_after_unlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout, _repository, _releases = _store(tmp_path)
    package_refs = layout.repository / "refs/packages/36"
    package_refs.mkdir(parents=True)
    stale = package_refs / "accepted.lock"
    stale.write_bytes(b"stale")
    synchronize = package_repository_module.sync_directory_durably
    failed = False

    def fail_once(path: Path) -> None:
        nonlocal failed
        if path == package_refs and not failed:
            failed = True
            raise SitePackageError("simulated stale-lock parent fsync failure")
        synchronize(path)

    monkeypatch.setattr(
        package_repository_module,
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
    layout, repository, _releases = _store(tmp_path)
    accepted = _prepare(
        repository,
        30,
        "accepted",
        _tree(("router.py", b"accepted", REGULAR_FILE_MODE)),
    )
    repository.advance_accepted(accepted)
    repository.delete_job_refs(30, "accepted")
    with repository_operation_lock(layout, exclusive=False):
        orphan = repository._git(
            "hash-object",
            "-w",
            "--stdin",
            input_bytes=b"young orphan",
        ).stdout.decode("ascii").strip()

    started = datetime.now(UTC)
    first = repository.maybe_maintain(
        now=started,
        min_interval=timedelta(days=1),
        unreachable_grace=timedelta(days=14),
    )
    assert first.status is GitMaintenanceStatus.COMPLETED
    assert repository.object_type(orphan) == "blob"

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
    with pytest.raises(PackageRepositoryError, match="missing or corrupt"):
        repository.object_type(orphan)
    assert repository.object_type(accepted.commit_oid) == "commit"


def test_repository_ensure_cleans_only_strict_crash_temporaries(
    tmp_path: Path,
) -> None:
    layout, repository, _releases = _store(tmp_path)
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
    layout, repository, _releases = _store(tmp_path)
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


def test_git_blobs_preserve_raw_bytes_without_attribute_filters(
    tmp_path: Path,
) -> None:
    _layout, repository, _releases = _store(tmp_path)
    raw = b"first\r\nsecond\r\n"
    tree = _tree(
        (".gitattributes", b"*.txt text eol=lf\n", REGULAR_FILE_MODE),
        ("payload.txt", raw, REGULAR_FILE_MODE),
    )
    prepared = _prepare(repository, 11, "raw-bytes", tree)

    restored = repository.tree_for_commit(prepared.commit_oid)
    assert restored.get("payload.txt") is not None
    assert restored.get("payload.txt").data == raw  # type: ignore[union-attr]
    assert restored.digest == tree.digest


def test_release_is_exact_read_only_and_pointer_requires_accepted_ref(
    tmp_path: Path,
) -> None:
    layout, repository, releases = _store(tmp_path)
    tree = _tree(
        ("router.py", b"def run(ctx, request): return None\n", REGULAR_FILE_MODE),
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


def test_release_cleanup_rejects_broken_symlink_assets(tmp_path: Path) -> None:
    layout, _repository, releases = _store(tmp_path)
    missing = tmp_path / "missing-release-target"

    package_root = layout.package_releases(31)
    package_root.symlink_to(missing, target_is_directory=True)
    with pytest.raises(PackageReleaseError, match="not a plain directory"):
        releases.discard_package(31)

    package_root.unlink()
    package_root.mkdir()
    commit = "a" * 40
    layout.release(31, commit).symlink_to(missing, target_is_directory=True)
    with pytest.raises(PackageReleaseError, match="not a plain directory"):
        releases.discard_release(31, commit_oid=commit)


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


def test_default_package_zero_reads_project_source_without_git_or_pointer(
    tmp_path: Path,
) -> None:
    layout, repository, releases = _store(tmp_path)
    (layout.default_package_root / "router.py").write_bytes(b"default")

    snapshot = releases.current(0)

    assert snapshot.package_id == 0
    assert snapshot.source == layout.default_package_root
    assert snapshot.commit_oid is None
    assert snapshot.tree_oid is None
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
    assert snapshot.source == (
        layout.release(package, prepared.commit_oid) / "source"
    )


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
