from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from webarchiver.site_ai import db_broker_resources
from webarchiver.site_ai.db_broker_resources import (
    BrokerResourceError,
    CgroupInvocationResourceRoot,
)


def _write_controls(path: Path, values: dict[str, str]) -> None:
    for name, value in values.items():
        (path / name).write_text(value, encoding="ascii")


def _fake_cgroup_mkdir(monkeypatch: pytest.MonkeyPatch, delegated: Path) -> None:
    real_mkdir = Path.mkdir

    def mkdir(
        path: Path,
        mode: int = 0o777,
        parents: bool = False,
        exist_ok: bool = False,
    ) -> None:
        real_mkdir(path, mode=mode, parents=parents, exist_ok=exist_ok)
        if path.parent == delegated and path.name.startswith("invocation-"):
            _write_controls(
                path,
                {
                    "cgroup.controllers": "memory pids\n",
                    "cgroup.subtree_control": "",
                    "cgroup.kill": "",
                    "cgroup.events": "populated 0\n",
                    "memory.max": "max\n",
                    "memory.swap.max": "max\n",
                    "memory.oom.group": "0\n",
                    "pids.max": "max\n",
                },
            )
        elif path.parent.parent == delegated and path.parent.name.startswith(
            "invocation-"
        ):
            _write_controls(
                path,
                {
                    "cgroup.kill": "",
                    "cgroup.events": "populated 0\nfrozen 0\n",
                    "cgroup.procs": "",
                    "cgroup.freeze": "0\n",
                    "memory.max": "max\n",
                    "pids.max": "max\n",
                },
            )

    monkeypatch.setattr(Path, "mkdir", mkdir)


def _delegated_root(tmp_path: Path) -> Path:
    delegated = tmp_path / "delegated"
    delegated.mkdir()
    _write_controls(
        delegated,
        {
            "cgroup.controllers": "memory pids\n",
            "cgroup.subtree_control": "memory pids\n",
            "memory.max": "max\n",
            "pids.max": "max\n",
        },
    )
    return delegated


def test_invocation_parent_aggregates_all_worker_cgroups(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    delegated = _delegated_root(tmp_path)
    _fake_cgroup_mkdir(monkeypatch, delegated)
    memory_bytes = 64 * 1024 * 1024
    pids = 31

    group = CgroupInvocationResourceRoot(delegated).create(
        "a" * 32,
        memory_bytes=memory_bytes,
        pids=pids,
    )
    controllers = {
        prefix: group.controller(prefix)
        for prefix in ("package-", "db-", "http-", "browser-")
    }
    leases = {
        prefix: controller.create(
            f"{index:032x}",
            memory_bytes=memory_bytes,
            pids=pids,
        )
        for index, (prefix, controller) in enumerate(controllers.items(), start=1)
    }

    assert group.path == delegated / f"invocation-{'a' * 32}"
    assert group.memory_bytes == memory_bytes
    assert group.pids == pids
    with pytest.raises(AttributeError):
        group.memory_bytes = memory_bytes * 2  # type: ignore[misc]
    with pytest.raises(AttributeError):
        group.pids = pids * 2  # type: ignore[misc]
    assert (group.path / "memory.max").read_text().strip() == str(memory_bytes)
    assert (group.path / "memory.swap.max").read_text().strip() == "0"
    assert (group.path / "memory.oom.group").read_text().strip() == "1"
    assert (group.path / "pids.max").read_text().strip() == str(pids)
    assert set((group.path / "cgroup.subtree_control").read_text().split()) == {
        "+memory",
        "+pids",
    }
    assert (delegated / "memory.max").read_text().strip() == "max"
    assert (delegated / "pids.max").read_text().strip() == "max"

    assert {lease.path.parent for lease in leases.values()} == {group.path}
    assert {lease.path.name for lease in leases.values()} == {
        f"{prefix}{index:032x}" for index, prefix in enumerate(controllers, start=1)
    }
    assert all(controller.group is group for controller in controllers.values())
    for lease in leases.values():
        assert (lease.path / "memory.max").read_text().strip() == "max"
        assert (lease.path / "pids.max").read_text().strip() == "max"


def test_worker_leaf_rejects_limits_outside_its_invocation_parent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    delegated = _delegated_root(tmp_path)
    _fake_cgroup_mkdir(monkeypatch, delegated)
    group = CgroupInvocationResourceRoot(delegated).create(
        "b" * 32,
        memory_bytes=4096,
        pids=4,
    )

    with pytest.raises(
        BrokerResourceError,
        match="must match the invocation aggregate",
    ):
        group.controller("db-").create(
            "1" * 32,
            memory_bytes=2048,
            pids=4,
        )

    assert not (group.path / f"db-{'1' * 32}").exists()


def test_scratch_accounting_uses_sandbox_process_not_outer_bwrap_pid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mountinfo = {
        "/proc/101/mountinfo": "1 0 8:1 / / rw - ext4 /dev/root rw\n",
        "/proc/202/mountinfo": (
            "2 1 0:42 / /scratch rw,nosuid,nodev - tmpfs tmpfs rw\n"
        ),
    }
    real_read_text = Path.read_text

    def read_text(path: Path, *args: object, **kwargs: object) -> str:
        value = mountinfo.get(str(path))
        if value is not None:
            return value
        return real_read_text(path, *args, **kwargs)

    inspected: list[Path] = []

    def statvfs(path: Path) -> SimpleNamespace:
        inspected.append(path)
        return SimpleNamespace(
            f_frsize=4096,
            f_blocks=16,
            f_bavail=13,
        )

    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(db_broker_resources.os, "statvfs", statvfs)

    assert (
        db_broker_resources._package_scratch_usage(
            (101, 202),
            total_bytes=64 * 1024,
        )
        == 3 * 4096
    )
    assert inspected == [Path("/proc/202/root/scratch")]
