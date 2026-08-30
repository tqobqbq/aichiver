from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import signal
import subprocess
import sys
from threading import Event
import time

import pytest

import aichiver.site_ai.package.layout as package_layout_module
from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN
from aichiver.site_ai.package.layout import PackageLayout, PackageLayoutError
from aichiver.site_ai.source.repository import (
    PackageRepository,
    PackageRepositoryError,
    repository_operation_lock,
)


def _store(tmp_path: Path) -> tuple[PackageLayout, PackageRepository]:
    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=default,
        project_root=project,
    )
    layout.ensure_directories()
    repository = PackageRepository(layout)
    repository.ensure()
    return layout, repository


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
    layout, _repository = _store(tmp_path)

    for value in (SIGNED_INT32_MIN, -1, 0, 1, SIGNED_INT32_MAX):
        assert package_layout_module.package_id(value) == value
        assert package_layout_module.package_id(str(value)) == value
        if value != 0:
            assert package_layout_module.nondefault_package_id(value) == value

    assert layout.package_releases(SIGNED_INT32_MIN).name == str(SIGNED_INT32_MIN)
    assert layout.asset_lock(SIGNED_INT32_MIN).name == f"{SIGNED_INT32_MIN}.lock"
    assert layout.candidate(str(SIGNED_INT32_MIN)).name == str(SIGNED_INT32_MIN)
    assert layout.revision_ref(SIGNED_INT32_MIN, "a" * 40) == (
        f"refs/packages/{SIGNED_INT32_MIN}/revisions/{'a' * 40}"
    )

    with pytest.raises(PackageLayoutError, match="package 0"):
        package_layout_module.nondefault_package_id(0)
    with pytest.raises(PackageLayoutError, match="package 0"):
        layout.asset_lock(0)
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
    layout, _repository = _store(tmp_path)

    with pytest.raises(PackageRepositoryError, match=r"lock (?:path )?changed"):
        with repository_operation_lock(layout):
            layout.repository_lock.unlink()
            layout.repository_lock.write_bytes(b"replacement")


def test_git_child_retains_repository_lock_after_parent_sigkill(
    tmp_path: Path,
) -> None:
    layout, _repository = _store(tmp_path)
    child_pid_file = tmp_path / "orphan-git-child.pid"
    child_code = (
        "from pathlib import Path; import os, time; "
        f"Path({str(child_pid_file)!r}).write_text(str(os.getpid())); "
        "time.sleep(60)"
    )
    parent_code = (
        "import sys; from pathlib import Path; "
        "from aichiver.site_ai.package.layout import PackageLayout; "
        "from aichiver.site_ai.source.repository import "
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
        value for value in (source_root, environment.get("PYTHONPATH")) if value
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
