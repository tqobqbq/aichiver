from __future__ import annotations

import os
from pathlib import Path
import re
import time

import pytest

from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN
from aichiver.site_ai.authoring.process import resources
from aichiver.site_ai.authoring.process.resources import (
    AuthoringProcessResourceError,
    AuthoringProcessResources,
    authoring_cgroup_package_id,
    settle_all_authoring_cgroups,
    settle_package_authoring_cgroups,
)


def _controls(path: Path, *, aggregate: bool, populated: str = "0") -> None:
    values = {
        "cgroup.events": f"populated {populated}\n",
        "cgroup.procs": "",
        "cgroup.kill": "",
    }
    if aggregate:
        values["cgroup.controllers"] = "memory pids\n"
    for name, value in values.items():
        (path / name).write_text(value, encoding="ascii")


@pytest.fixture
def fake_cgroup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "delegated"
    root.mkdir()
    _controls(root, aggregate=True)
    # Production proves the filesystem through /proc/self/mountinfo.  Fake
    # controller semantics are isolated behind this explicit test seam.
    monkeypatch.setattr(resources, "_is_cgroup2_mount_subtree", lambda _path: True)
    real_mkdir = Path.mkdir

    def mkdir(
        path: Path,
        mode: int = 0o777,
        parents: bool = False,
        exist_ok: bool = False,
    ) -> None:
        real_mkdir(path, mode=mode, parents=parents, exist_ok=exist_ok)
        if path.parent == root and path.name.startswith("authoring-"):
            _controls(path, aggregate=True)
        elif path.parent.parent == root and re.fullmatch(
            r"(?:guard|model)-[0-9a-f]{32}", path.name
        ):
            _controls(path, aggregate=False)

    monkeypatch.setattr(Path, "mkdir", mkdir)

    real_rmdir = Path.rmdir

    def rmdir(path: Path) -> None:
        if path == root or not path.is_relative_to(root):
            real_rmdir(path)
            return
        # Kernel cgroup pseudo-files are not directory entries for rmdir(2).
        for entry in tuple(path.iterdir()):
            if entry.is_file() and entry.name.startswith("cgroup."):
                entry.unlink()
        real_rmdir(path)

    monkeypatch.setattr(Path, "rmdir", rmdir)
    return root


def test_ordinary_directory_cannot_forge_a_cgroup_controller(tmp_path: Path) -> None:
    root = tmp_path / "forged-controller"
    root.mkdir()
    _controls(root, aggregate=True)

    with pytest.raises(AuthoringProcessResourceError, match="cgroup-v2 mount"):
        AuthoringProcessResources.create(root, package_id=1)


def test_create_binds_canonical_package_to_two_sibling_leaves(
    fake_cgroup: Path,
) -> None:
    managed = AuthoringProcessResources.create(fake_cgroup, package_id=17)

    assert re.fullmatch(r"p17-[0-9a-f]{32}", managed.invocation_id)
    assert managed.package_id == 17
    assert managed.parent_path.name == f"authoring-{managed.invocation_id}"
    assert managed.guard_path.name == f"guard-{managed.worker_id}"
    assert managed.model_path.name == f"model-{managed.worker_id}"
    assert managed.guard_path.is_dir()
    assert managed.model_path.is_dir()
    assert (
        AuthoringProcessResources.open(
            fake_cgroup,
            invocation_id=managed.invocation_id,
            worker_id=managed.worker_id,
        ).package_id
        == 17
    )

    with pytest.raises(ValueError, match="nonzero integer"):
        AuthoringProcessResources.create(fake_cgroup, package_id=0)
    with pytest.raises(ValueError, match="invocation identity"):
        AuthoringProcessResources.open(
            fake_cgroup,
            invocation_id=f"p017-{managed.invocation_id.rsplit('-', 1)[1]}",
            worker_id=managed.worker_id,
        )

    negative = AuthoringProcessResources.create(
        fake_cgroup,
        package_id=SIGNED_INT32_MIN,
    )
    assert negative.invocation_id.startswith(f"p{SIGNED_INT32_MIN}-")
    assert (
        AuthoringProcessResources.open(
            fake_cgroup,
            invocation_id=negative.invocation_id,
            worker_id=negative.worker_id,
        ).package_id
        == SIGNED_INT32_MIN
    )


def test_attach_dispatches_guardian_and_model_to_distinct_sibling_leaves(
    fake_cgroup: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    managed = AuthoringProcessResources.create(fake_cgroup, package_id=18)
    attached: list[tuple[Path, int]] = []
    monkeypatch.setattr(
        resources,
        "_attach_process",
        lambda path, pid: attached.append((path, pid)),
    )

    managed.attach(101)
    managed.attach_model(202)

    assert attached == [
        (managed.guard_path, 101),
        (managed.model_path, 202),
    ]


def test_package_settlement_never_touches_other_package_or_runtime_group(
    fake_cgroup: Path,
) -> None:
    first = AuthoringProcessResources.create(fake_cgroup, package_id=4)
    second = AuthoringProcessResources.create(fake_cgroup, package_id=5)
    runtime = fake_cgroup / f"invocation-{'a' * 32}"
    runtime.mkdir()

    assert (
        settle_package_authoring_cgroups(
            fake_cgroup,
            4,
            deadline=time.monotonic() + 1,
        )
        == 1
    )
    assert not first.parent_path.exists()
    assert second.parent_path.is_dir()
    assert runtime.is_dir()

    assert (
        settle_all_authoring_cgroups(
            fake_cgroup,
            deadline=time.monotonic() + 1,
        )
        == 1
    )
    assert not second.parent_path.exists()
    assert runtime.is_dir()


def test_scanner_fails_closed_for_unknown_and_dangling_entries(
    fake_cgroup: Path,
) -> None:
    managed = AuthoringProcessResources.create(fake_cgroup, package_id=8)
    unknown = fake_cgroup / "unknown-managed-looking"
    unknown.mkdir()
    with pytest.raises(AuthoringProcessResourceError, match="unknown identity"):
        settle_package_authoring_cgroups(
            fake_cgroup,
            8,
            deadline=time.monotonic() + 1,
        )
    assert managed.parent_path.is_dir()

    unknown.rmdir()
    dangling = fake_cgroup / "dangling"
    dangling.symlink_to(fake_cgroup / "absent", target_is_directory=True)
    with pytest.raises(AuthoringProcessResourceError, match="symlink"):
        settle_all_authoring_cgroups(
            fake_cgroup,
            deadline=time.monotonic() + 1,
        )


@pytest.mark.parametrize("entry_kind", ("regular", "symlink", "dangling"))
def test_scanner_fails_closed_for_unknown_nondirectory_entries(
    fake_cgroup: Path,
    entry_kind: str,
) -> None:
    managed = AuthoringProcessResources.create(fake_cgroup, package_id=81)
    unknown = fake_cgroup / f"unknown-{entry_kind}"
    if entry_kind == "regular":
        unknown.write_text("not a cgroup control", encoding="ascii")
    elif entry_kind == "symlink":
        unknown.symlink_to(fake_cgroup / "cgroup.events")
    else:
        unknown.symlink_to(fake_cgroup / "absent")

    expected = "symlink" if entry_kind != "regular" else "unknown non-directory"
    with pytest.raises(AuthoringProcessResourceError, match=expected):
        settle_package_authoring_cgroups(
            fake_cgroup,
            81,
            deadline=time.monotonic() + 1,
        )
    assert managed.parent_path.is_dir()


def test_settlement_rejects_unknown_leaf_and_nonfinite_deadline(
    fake_cgroup: Path,
) -> None:
    managed = AuthoringProcessResources.create(fake_cgroup, package_id=9)
    foreign = managed.parent_path / f"db-{'b' * 32}"
    foreign.mkdir()
    _controls(foreign, aggregate=False)

    with pytest.raises(AuthoringProcessResourceError, match="proved empty") as raised:
        managed.settle(deadline=time.monotonic() + 1)
    assert isinstance(raised.value.__cause__, AuthoringProcessResourceError)
    assert "unknown worker leaf" in str(raised.value.__cause__)
    with pytest.raises(ValueError, match="finite"):
        settle_package_authoring_cgroups(fake_cgroup, 9, deadline=float("inf"))


def test_model_settlement_kills_only_model_leaf_before_host_settlement(
    fake_cgroup: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    managed = AuthoringProcessResources.create(fake_cgroup, package_id=10)
    (managed.model_path / "cgroup.events").write_text("populated 1\n", encoding="ascii")
    writes: list[tuple[Path, str]] = []
    real_write = Path.write_text

    def write_text(path: Path, value: str, *args: object, **kwargs: object) -> int:
        writes.append((path, value))
        result = real_write(path, value, *args, **kwargs)
        if path == managed.model_path / "cgroup.kill":
            real_write(
                managed.model_path / "cgroup.events",
                "populated 0\n",
                encoding="ascii",
            )
        return result

    monkeypatch.setattr(Path, "write_text", write_text)
    managed.settle_model(deadline=time.monotonic() + 1)

    assert (managed.model_path / "cgroup.kill", "1") in writes
    # The leaf is a rendezvous boundary shared with the guardian.  Preserve it
    # after the empty proof; aggregate cleanup removes it only after guardian
    # exit/package-lock release.
    assert managed.model_path.is_dir()
    assert managed.guard_path.is_dir()
    assert managed.parent_path.is_dir()

    managed.settle(deadline=time.monotonic() + 1)
    assert not managed.parent_path.exists()


def test_package_scan_tolerates_exact_target_disappearing_concurrently(
    fake_cgroup: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    managed = AuthoringProcessResources.create(fake_cgroup, package_id=13)
    scans = 0

    def scan(_root: Path) -> tuple[Path, ...]:
        nonlocal scans
        scans += 1
        if scans == 1:
            target = managed.parent_path
            managed.settle(deadline=time.monotonic() + 1)
            return (target,)
        return ()

    monkeypatch.setattr(resources, "_managed_root_directories", scan)

    assert (
        settle_package_authoring_cgroups(
            fake_cgroup,
            13,
            deadline=time.monotonic() + 1,
        )
        == 0
    )
    assert scans == 2
    assert not managed.parent_path.exists()


def test_attach_rejects_pid_reuse_between_write_and_readback(
    fake_cgroup: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    managed = AuthoringProcessResources.create(fake_cgroup, package_id=11)
    identities = iter((("S", 100), ("S", 101)))
    monkeypatch.setattr(resources, "_process_identity", lambda _pid: next(identities))
    monkeypatch.setattr(resources, "_process_unified_cgroup", lambda _pid: "/fake")
    real_write = Path.write_text

    def write_text(path: Path, value: str, *args: object, **kwargs: object) -> int:
        result = real_write(path, value, *args, **kwargs)
        if path == managed.guard_path / "cgroup.procs":
            return result
        return result

    monkeypatch.setattr(Path, "write_text", write_text)

    with pytest.raises(AuthoringProcessResourceError, match="attachment failed"):
        managed.attach(os.getpid())


def test_parent_kill_is_issued_before_empty_wait(
    fake_cgroup: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    managed = AuthoringProcessResources.create(fake_cgroup, package_id=12)
    (managed.parent_path / "cgroup.events").write_text(
        "populated 1\n", encoding="ascii"
    )
    writes: list[tuple[Path, str]] = []
    real_write = Path.write_text

    def write_text(path: Path, value: str, *args: object, **kwargs: object) -> int:
        writes.append((path, value))
        result = real_write(path, value, *args, **kwargs)
        if path == managed.parent_path / "cgroup.kill":
            real_write(
                managed.parent_path / "cgroup.events",
                "populated 0\n",
                encoding="ascii",
            )
        return result

    monkeypatch.setattr(Path, "write_text", write_text)
    managed.settle(deadline=time.monotonic() + 1)

    assert (managed.parent_path / "cgroup.kill", "1") in writes
    assert not managed.parent_path.exists()


def test_name_parser_rejects_aliases_and_out_of_range_values() -> None:
    assert authoring_cgroup_package_id(f"authoring-p1-{'a' * 32}") == 1
    assert (
        authoring_cgroup_package_id(f"authoring-p{SIGNED_INT32_MIN}-{'a' * 32}")
        == SIGNED_INT32_MIN
    )
    assert authoring_cgroup_package_id(f"authoring-p01-{'a' * 32}") is None
    assert authoring_cgroup_package_id(f"authoring-p-01-{'a' * 32}") is None
    assert authoring_cgroup_package_id("../authoring-p1-" + "a" * 32) is None
    assert (
        authoring_cgroup_package_id(f"authoring-p{SIGNED_INT32_MAX + 1}-{'a' * 32}")
        is None
    )
    assert (
        authoring_cgroup_package_id(f"authoring-p{SIGNED_INT32_MIN - 1}-{'a' * 32}")
        is None
    )
