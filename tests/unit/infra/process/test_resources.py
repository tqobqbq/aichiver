from __future__ import annotations

from pathlib import Path
import time

import pytest

from aichiver.integer_limits import SIGNED_INT32_MIN
from aichiver.infra.process import resources
from aichiver.infra.process.resources import (
    AuthoringProcessResourceError,
    AuthoringProcessResources,
    cleanup_deadline,
    settle_all_authoring_cgroups,
)


def _controls(path: Path) -> None:
    for name, value in {"events": "populated 0\n", "procs": "", "kill": ""}.items():
        (path / f"cgroup.{name}").write_text(value, encoding="ascii")


@pytest.fixture
def cgroup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "delegated"
    root.mkdir()
    _controls(root)
    monkeypatch.setattr(resources, "_is_cgroup2_mount_subtree", lambda _path: True)
    mkdir, rmdir, write_text = Path.mkdir, Path.rmdir, Path.write_text

    def make(path, *args, **kwargs):
        mkdir(path, *args, **kwargs)
        if path.is_relative_to(root):
            _controls(path)

    def remove(path):
        if path.is_relative_to(root):
            for entry in path.glob("cgroup.*"):
                entry.unlink()
        rmdir(path)

    def write(path, value, *args, **kwargs):
        result = write_text(path, value, *args, **kwargs)
        if path.name == "cgroup.kill" and value == "1":
            for events in path.parent.rglob("cgroup.events"):
                write_text(events, "populated 0\n", encoding="ascii")
        return result

    monkeypatch.setattr(Path, "mkdir", make)
    monkeypatch.setattr(Path, "rmdir", remove)
    monkeypatch.setattr(Path, "write_text", write)
    return root


def test_ordinary_directory_cannot_forge_a_cgroup_controller(tmp_path: Path):
    _controls(tmp_path)
    with pytest.raises(AuthoringProcessResourceError, match="cgroup-v2 mount"):
        AuthoringProcessResources.create(tmp_path, package_id=1)


def test_each_command_gets_one_leaf_with_its_package_or_discovery_identity(cgroup):
    package = AuthoringProcessResources.create(cgroup, package_id=SIGNED_INT32_MIN)
    discovery = AuthoringProcessResources.create(cgroup, package_id=None)
    assert package.path.name.startswith(f"authoring-p{SIGNED_INT32_MIN}-")
    assert package.path.parent == discovery.path.parent == cgroup
    assert discovery.path.name.startswith("authoring-discovery-")
    assert not any(path.is_dir() for path in package.path.iterdir())


def test_recovery_settles_every_authoring_group_including_zero_but_leaves_runtime_groups(cgroup):
    first = AuthoringProcessResources.create(cgroup, package_id=4)
    second = AuthoringProcessResources.create(cgroup, package_id=0)
    assert second.path.name.startswith("authoring-p0-")
    (second.path / "cgroup.events").write_text("populated 1\n", encoding="ascii")
    discovery = AuthoringProcessResources.create(cgroup, package_id=None)
    cell = cgroup / "aichiver-cell-999"
    cell.mkdir()
    assert settle_all_authoring_cgroups(cgroup, deadline=cleanup_deadline()) == 3
    assert not any(path.exists() for path in (first.path, second.path, discovery.path))
    assert cell.exists()


def test_kill_covers_nested_descendants_before_removing_the_tree(cgroup):
    command = AuthoringProcessResources.create(cgroup, package_id=9)
    child = command.path / "nested"
    child.mkdir()
    for path in (command.path, child):
        (path / "cgroup.events").write_text("populated 1\n", encoding="ascii")
    command.settle(deadline=cleanup_deadline())
    assert not command.path.exists()
    command.settle(deadline=cleanup_deadline())


def test_cleanup_failure_is_bounded_and_retains_the_group_for_recovery(cgroup, monkeypatch):
    command = AuthoringProcessResources.create(cgroup, package_id=11)
    (command.path / "cgroup.events").write_text("populated 1\n", encoding="ascii")
    original = Path.write_text

    def write(path, value, *args, **kwargs):
        if path.name == "cgroup.kill":
            return path.write_bytes(value.encode("ascii"))
        return original(path, value, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", write)
    with pytest.raises(AuthoringProcessResourceError, match="remained populated"):
        command.settle(deadline=time.monotonic() + 0.02)
    assert command.path.exists()
    assert (command.path / "cgroup.kill").read_text() == "1"


@pytest.mark.parametrize("entry", ["symlink", "unknown_name", "missing_control"])
def test_recovery_rejects_invalid_authoring_entries(cgroup, tmp_path, entry):
    command = AuthoringProcessResources.create(cgroup, package_id=15)
    if entry == "symlink":
        outside = tmp_path / "outside"
        command.path.rename(outside)
        command.path.symlink_to(outside, target_is_directory=True)
    elif entry == "unknown_name":
        command.path.rename(cgroup / "authoring-bad-name")
    else:
        (command.path / "cgroup.events").unlink()
    with pytest.raises((AuthoringProcessResourceError, OSError)):
        settle_all_authoring_cgroups(cgroup, deadline=cleanup_deadline())


def test_cgroup_root_rejects_symlink_alias(cgroup, tmp_path):
    alias = tmp_path / "alias"
    alias.symlink_to(cgroup, target_is_directory=True)
    with pytest.raises(AuthoringProcessResourceError, match="anchored"):
        AuthoringProcessResources.create(alias, package_id=17)
