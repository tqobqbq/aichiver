from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import multiprocessing
import os
from pathlib import Path
import signal
import shutil
import subprocess
import sys
from threading import Event
import time

import pytest

from aichiver.site_ai.authoring.process.tree import run_process_tree
from aichiver.integer_limits import SIGNED_INT32_MIN
from aichiver.site_ai.package.asset_lock import (
    PackageAssetLockError,
    package_asset_lock,
)
from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.source.releases import PackageReleaseStore
from aichiver.site_ai.source.repository import PackageRepository
from aichiver.site_ai.package.tree import (
    PackageTree,
    PackageTreeEntry,
    REGULAR_FILE_MODE,
)


def _layout(tmp_path: Path) -> PackageLayout:
    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True, exist_ok=True)
    return PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=default,
        project_root=project,
    )


def _real_authoring_cgroup_root() -> Path:
    """Return this test process' exact writable cgroup-v2 subtree."""

    try:
        unified = next(
            line.split(":", 2)[2]
            for line in Path("/proc/self/cgroup")
            .read_text(encoding="ascii")
            .splitlines()
            if line.startswith("0::")
        )
        root = (Path("/sys/fs/cgroup") / unified.lstrip("/")).resolve(strict=True)
    except (OSError, StopIteration):
        pytest.skip("a delegated cgroup-v2 subtree is unavailable")
    required = ("cgroup.controllers", "cgroup.events", "cgroup.kill", "cgroup.procs")
    if (
        root == Path("/sys/fs/cgroup")
        or root.is_symlink()
        or not os.access(root, os.W_OK)
        or any(not (root / name).exists() for name in required)
        or not os.access(root / "cgroup.procs", os.W_OK)
        or not os.access(root / "cgroup.kill", os.W_OK)
    ):
        pytest.skip("a writable explicit cgroup-v2 subtree is unavailable")
    return root


def _hold_lock_through_child(
    state_root: str,
    default_root: str,
    project_root: str,
    package_id: int,
    connection: object,
) -> None:
    layout = PackageLayout(
        state_root=Path(state_root),
        default_package_root=Path(default_root),
        project_root=Path(project_root),
    )
    with package_asset_lock(layout, package_id) as lease:
        with lease.child_handoff() as handoff:
            child = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    (
                        "import os,sys,time; "
                        "os.fstat(int(sys.argv[1])); "
                        "print('ready', flush=True); "
                        "time.sleep(60)"
                    ),
                    str(handoff.fileno()),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                start_new_session=True,
                pass_fds=handoff.pass_fds,
            )
            assert child.stdout is not None
            assert child.stdout.readline().strip() == "ready"
            connection.send(child.pid)  # type: ignore[attr-defined]
        signal.pause()


def _hold_lock_through_runtime_child(
    state_root: str,
    default_root: str,
    project_root: str,
    asset_root: str,
    package_id: int,
    connection: object,
) -> None:
    layout = PackageLayout(
        state_root=Path(state_root),
        default_package_root=Path(default_root),
        project_root=Path(project_root),
    )

    def announce(line: str) -> None:
        if line.strip():
            child_pid, guardian_pid, fd_check = line.strip().split(":", 2)
            connection.send(  # type: ignore[attr-defined]
                (int(child_pid), int(guardian_pid), fd_check == "clean")
            )

    with package_asset_lock(layout, package_id) as lease:
        run_process_tree(
            [
                sys.executable,
                "-u",
                "-c",
                (
                    "import fcntl,os,pathlib,stat,sys,time; root=pathlib.Path(sys.argv[1]); "
                    "root.mkdir(parents=True, exist_ok=True); "
                    "(root/'writer').write_text('ready'); "
                    "found=[]; "
                    "\nfor name in os.listdir('/proc/self/fd'):"
                    "\n try:"
                    "\n  fd=int(name); mode=os.fstat(fd).st_mode; "
                    "access=fcntl.fcntl(fd,fcntl.F_GETFL)&os.O_ACCMODE"
                    "\n  if fd>2 and stat.S_ISREG(mode) and access in "
                    "(os.O_WRONLY,os.O_RDWR): found.append(fd)"
                    "\n except (OSError,ValueError): pass"
                    "\nprint(f'{os.getpid()}:{os.getppid()}:' + "
                    "('dirty' if found else 'clean'), flush=True); counter=0; "
                    "\nwhile True: counter+=1; "
                    "(root/'writer').write_text(str(counter)); time.sleep(0.01)"
                ),
                asset_root,
            ],
            input="",
            timeout=None,
            env=os.environ,
            stdout_line_observer=announce,
            authoring_handoff=lease.authoring_handoff(),
            authoring_cgroup_root=_real_authoring_cgroup_root(),
        )


def test_package_asset_lock_is_reentrant_in_one_thread(tmp_path: Path) -> None:
    layout = _layout(tmp_path)

    with package_asset_lock(layout, 1) as outer:
        with package_asset_lock(layout, 1) as inner:
            assert inner is outer
            assert inner.package_id == 1
            assert inner.path == layout.pointer_lock(1)

    with package_asset_lock(layout, 1):
        pass


def test_package_asset_lock_accepts_negative_signed_int32_identity(
    tmp_path: Path,
) -> None:
    layout = _layout(tmp_path)

    with package_asset_lock(layout, SIGNED_INT32_MIN) as lease:
        assert lease.package_id == SIGNED_INT32_MIN
        assert lease.path.name == f"{SIGNED_INT32_MIN}.lock"


def test_child_handoff_is_explicit_validated_and_closeable(tmp_path: Path) -> None:
    layout = _layout(tmp_path)

    with package_asset_lock(layout, 1) as lease:
        assert not os.get_inheritable(lease.fileno())
        with ThreadPoolExecutor(max_workers=1) as pool:
            moved = pool.submit(lease.child_handoff)
            with pytest.raises(PackageAssetLockError, match="between threads"):
                moved.result(timeout=2)
        with lease.child_handoff() as handoff:
            descriptor = handoff.fileno()
            identity = os.fstat(descriptor).st_dev, os.fstat(descriptor).st_ino
            assert handoff.pass_fds == (descriptor,)
            assert not os.get_inheritable(descriptor)

            ordinary = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    (
                        "import os,sys; fd=int(sys.argv[1]); expected=tuple(map(int,sys.argv[2:])); "
                        "\ntry: observed=os.fstat(fd); match=(observed.st_dev,observed.st_ino)==expected"
                        "\nexcept OSError: match=False"
                        "\nraise SystemExit(9 if match else 0)"
                    ),
                    str(descriptor),
                    str(identity[0]),
                    str(identity[1]),
                ],
                check=False,
            )
            assert ordinary.returncode == 0

            explicit = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    (
                        "import os,sys; observed=os.fstat(int(sys.argv[1])); "
                        "expected=tuple(map(int,sys.argv[2:])); "
                        "raise SystemExit(0 if (observed.st_dev,observed.st_ino)==expected else 9)"
                    ),
                    str(descriptor),
                    str(identity[0]),
                    str(identity[1]),
                ],
                check=False,
                pass_fds=handoff.pass_fds,
            )
            assert explicit.returncode == 0

        with pytest.raises(PackageAssetLockError, match="closed"):
            handoff.validate()


def test_authoring_handoff_can_open_only_while_owner_lease_is_held(
    tmp_path: Path,
) -> None:
    layout = _layout(tmp_path)

    with package_asset_lock(layout, 3) as lease:
        capability = lease.authoring_handoff()
        assert capability.package_id == 3
        with capability.open() as first:
            first_descriptor = first.fileno()
        with pytest.raises(OSError):
            os.fstat(first_descriptor)
        with capability.open() as second:
            assert second.pass_fds == (second.fileno(),)

    with pytest.raises(PackageAssetLockError, match="no longer held"):
        capability.open()


def test_child_handoff_keeps_lock_after_parent_sigkill(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    context = multiprocessing.get_context("fork")
    receiver, sender = context.Pipe(duplex=False)
    holder = context.Process(
        target=_hold_lock_through_child,
        args=(
            os.fspath(layout.state_root),
            os.fspath(layout.default_package_root),
            os.fspath(layout.project_root),
            8,
            sender,
        ),
    )
    child_pid: int | None = None
    entered = Event()

    def contend() -> None:
        with package_asset_lock(layout, 8):
            entered.set()

    try:
        holder.start()
        sender.close()
        assert receiver.poll(5)
        child_pid = int(receiver.recv())
        os.kill(holder.pid, signal.SIGKILL)
        holder.join(timeout=5)
        assert not holder.is_alive()

        with ThreadPoolExecutor(max_workers=1) as pool:
            contender = pool.submit(contend)
            assert not entered.wait(timeout=0.2)
            os.kill(child_pid, signal.SIGTERM)
            assert entered.wait(timeout=5)
            contender.result(timeout=5)
        child_pid = None
    finally:
        receiver.close()
        if holder.is_alive():
            os.kill(holder.pid, signal.SIGKILL)
            holder.join(timeout=5)
        if child_pid is not None:
            try:
                os.kill(child_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_runtime_orphan_writer_cannot_recreate_after_locked_delete(
    tmp_path: Path,
) -> None:
    layout = _layout(tmp_path)
    asset_root = tmp_path / "package-assets" / "9"
    context = multiprocessing.get_context("fork")
    receiver, sender = context.Pipe(duplex=False)
    holder = context.Process(
        target=_hold_lock_through_runtime_child,
        args=(
            os.fspath(layout.state_root),
            os.fspath(layout.default_package_root),
            os.fspath(layout.project_root),
            os.fspath(asset_root),
            9,
            sender,
        ),
    )
    child_pid: int | None = None
    guardian_pid: int | None = None
    deleted = Event()

    def delete_assets() -> None:
        with package_asset_lock(layout, 9):
            shutil.rmtree(asset_root)
            deleted.set()

    try:
        holder.start()
        sender.close()
        assert receiver.poll(5)
        child_pid, guardian_pid, child_fd_clean = receiver.recv()
        assert child_fd_clean is True
        assert guardian_pid > 1
        assert guardian_pid != holder.pid
        assert Path(f"/proc/{child_pid}/stat").is_file()
        assert Path(f"/proc/{guardian_pid}/stat").is_file()
        os.kill(holder.pid, signal.SIGKILL)
        holder.join(timeout=5)
        assert not holder.is_alive()

        with ThreadPoolExecutor(max_workers=1) as pool:
            contender = pool.submit(delete_assets)
            assert not deleted.wait(timeout=0.2)
            assert asset_root.is_dir()
            os.kill(child_pid, signal.SIGTERM)
            assert deleted.wait(timeout=5)
            contender.result(timeout=5)
        assert not asset_root.exists()
        deadline = time.monotonic() + 5
        while Path(f"/proc/{guardian_pid}").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not Path(f"/proc/{guardian_pid}").exists()
        child_pid = None
        guardian_pid = None
    finally:
        receiver.close()
        if holder.is_alive():
            os.kill(holder.pid, signal.SIGKILL)
            holder.join(timeout=5)
        if child_pid is not None:
            try:
                os.kill(child_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_package_asset_lock_serializes_threads_using_distinct_layouts(
    tmp_path: Path,
) -> None:
    first = _layout(tmp_path)
    second = _layout(tmp_path)
    holder_entered = Event()
    release_holder = Event()
    contender_started = Event()
    contender_entered = Event()

    def hold() -> None:
        with package_asset_lock(first, 2):
            holder_entered.set()
            assert release_holder.wait(timeout=2)

    def contend() -> None:
        contender_started.set()
        with package_asset_lock(second, 2):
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


def test_package_asset_lock_rejects_symlink_and_replaced_paths(
    tmp_path: Path,
) -> None:
    layout = _layout(tmp_path)
    layout.ensure_directories()
    path = layout.pointer_lock(3)
    outside = tmp_path / "outside.lock"
    outside.touch()
    path.symlink_to(outside)

    with pytest.raises(PackageAssetLockError, match="unavailable"):
        with package_asset_lock(layout, 3):
            pass

    path.unlink()
    with package_asset_lock(layout, 3):
        path.unlink()
        path.write_bytes(b"replacement")
        with pytest.raises(PackageAssetLockError, match="path changed"):
            with package_asset_lock(layout, 3):
                pass


def test_release_operations_nest_under_the_package_asset_lock(
    tmp_path: Path,
) -> None:
    layout = _layout(tmp_path)
    repository = PackageRepository(layout)
    repository.ensure()
    releases = PackageReleaseStore(layout, repository)
    tree = PackageTree.from_entries(
        (
            PackageTreeEntry(
                path="router.py",
                data=b"def route(ctx, url): return object()\n",
                mode=REGULAR_FILE_MODE,
            ),
        )
    )
    prepared = repository.prepare_accepted(
        package_id=4,
        job_id="asset-lock",
        candidate=tree,
        expected_digest=tree.digest,
        is_new_package=True,
    )

    with package_asset_lock(layout, 4):
        release = releases.materialize_prepared(prepared)
        repository.advance_accepted(prepared)
        snapshot = releases.activate(release, expected_current=None)
        assert snapshot.commit_oid == prepared.commit_oid
        assert releases.clear_pointer(4, expected_commit=prepared.commit_oid)
        assert release.source.is_dir()
        assert not hasattr(releases, "discard_package")

    assert layout.package_releases(4).is_dir()
    assert release.source.is_dir()
