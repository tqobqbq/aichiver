from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from migagent import AgentRequest, default_profile, run_process
from migagent import cgroup as mig_cgroup

from aichiver.authoring import execution
from aichiver.authoring.llm import AdapterContext
from aichiver.infra.process.resources import (
    AuthoringProcessResourceError,
    AuthoringProcessResources,
    cleanup_deadline,
    settle_all_authoring_cgroups,
)
from aichiver.integer_limits import SIGNED_INT32_MIN


def _controls(path: Path) -> None:
    for name, value in {"events": "populated 0\n", "procs": "", "kill": ""}.items():
        (path / f"cgroup.{name}").write_text(value, encoding="ascii")


@pytest.fixture
def cgroup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "delegated"
    root.mkdir()
    _controls(root)
    monkeypatch.setattr(mig_cgroup, "_is_cgroup2_mount_subtree", lambda _path: True)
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


def _real_cgroup_root() -> Path:
    try:
        unified = next(
            line[3:] for line in Path("/proc/self/cgroup").read_text().splitlines()
            if line.startswith("0::")
        )
        root = (Path("/sys/fs/cgroup") / unified.lstrip("/")).resolve(strict=True)
    except (OSError, StopIteration):
        pytest.skip("a delegated cgroup-v2 subtree is unavailable")
    if root == Path("/sys/fs/cgroup") or not os.access(root / "cgroup.kill", os.W_OK) or not os.access(root, os.W_OK):
        pytest.skip("a writable delegated cgroup-v2 subtree is unavailable")
    return root


def _alive(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().split(")", 1)[1].split()[0] != "Z"
    except (FileNotFoundError, ProcessLookupError):
        return False


def _wait_dead(pid: int) -> None:
    deadline = time.monotonic() + 3
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not _alive(pid)


def _run_in_cgroup(argv: list[str], *, cwd: Path, root: Path, package_id: int, timeout: float = 5.0):
    lines: list[str] = []
    stderr: list[str] = []
    profile = default_profile("codex")
    req = AgentRequest(prompt="test", cwd=cwd)
    ctx = {"adapter_context": AdapterContext({}, authoring_cgroup_root=root, package_id=package_id)}
    containment = execution.aichiver_cgroup_containment()
    with containment(argv, dict(os.environ), req, profile, ctx) as (wrapped, env, on_terminate):
        outcome = run_process(
            wrapped,
            cwd=str(cwd),
            stdin="",
            timeout_seconds=timeout,
            cancel_event=Event(),
            environment=env,
            on_line=lambda stream, line: (lines if stream == "stdout" else stderr).append(line),
            replace_env=True,
            on_terminate=on_terminate,
        )
    return outcome, "\n".join(lines), "\n".join(stderr)


def test_command_is_not_executed_if_the_launcher_cannot_join_its_cgroup(tmp_path, monkeypatch):
    marker = tmp_path / "command-started"
    fake = SimpleNamespace(path=tmp_path / "missing-group", kill=Mock(), settle=Mock())
    monkeypatch.setattr(mig_cgroup.CgroupContainment, "create", Mock(return_value=fake))
    outcome, _, _ = _run_in_cgroup(
        [sys.executable, "-c", "import pathlib,sys; pathlib.Path(sys.argv[1]).touch()", str(marker)],
        cwd=tmp_path, root=tmp_path, package_id=1,
    )
    assert outcome.exit_code != 0
    assert not marker.exists()
    fake.settle.assert_called_once()


def test_real_command_enters_one_cgroup_before_exec_and_does_not_inherit_host_fds(tmp_path):
    root = _real_cgroup_root()
    command = (
        "import json,os,pathlib,stat; found=[]\n"
        "for raw in os.listdir('/proc/self/fd'):\n"
        " try:\n"
        "  fd=int(raw)\n"
        "  if fd>2 and stat.S_ISREG(os.fstat(fd).st_mode): found.append(fd)\n"
        " except OSError: pass\n"
        "print(json.dumps({'group':pathlib.Path('/proc/self/cgroup').read_text(),'files':found}))"
    )
    with (tmp_path / "host-only.lock").open("w"):
        outcome, stdout, stderr = _run_in_cgroup([sys.executable, "-c", command], cwd=tmp_path, root=root, package_id=31001)
    assert outcome.exit_code == 0, stderr
    payload = json.loads(stdout)
    assert "/authoring-p31001-" in payload["group"]
    assert payload["files"] == []
    assert not tuple(root.glob("authoring-p31001-*"))


def test_real_cgroup_cleanup_catches_setsid_double_fork_descendants(tmp_path):
    root = _real_cgroup_root()
    marker = tmp_path / "grandchild.pid"
    command = (
        "import os,pathlib,sys,time; marker=pathlib.Path(sys.argv[1])\n"
        "if os.fork():\n"
        " while not marker.exists(): time.sleep(0.01)\n"
        " raise SystemExit(0)\n"
        "os.setsid()\n"
        "if os.fork(): os._exit(0)\n"
        "marker.write_text(str(os.getpid())); time.sleep(30)"
    )
    outcome, _, stderr = _run_in_cgroup(
        [sys.executable, "-u", "-c", command, str(marker)], cwd=tmp_path, root=root, package_id=31002,
    )
    assert outcome.exit_code == 0, stderr
    _wait_dead(int(marker.read_text()))
    assert not tuple(root.glob("authoring-p31002-*"))


def _settle_test_package_groups(root: Path) -> int:
    groups = tuple(root.glob("authoring-p31003-*"))
    for path in groups:
        AuthoringProcessResources(path).settle(deadline=cleanup_deadline())
    return len(groups)


def test_restart_recovery_kills_descendants_left_by_host_sigkill(tmp_path):
    root = _real_cgroup_root()
    marker = tmp_path / "orphan.pid"
    descendant = "import os,pathlib,sys,time; pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(30)"
    command = (
        "import subprocess,sys,time; "
        f"subprocess.Popen([sys.executable,'-c',{descendant!r},sys.argv[1]],start_new_session=True); "
        "time.sleep(30)"
    )
    owner = (
        "import os, sys, threading\n"
        "from pathlib import Path\n"
        "from migagent import AgentRequest, default_profile\n"
        "from migagent.process import run_process\n"
        "from aichiver.authoring import execution\n"
        "from aichiver.authoring.llm import AdapterContext\n"
        "root, marker = Path(sys.argv[1]), sys.argv[2]\n"
        "ctx = {'adapter_context': AdapterContext({}, authoring_cgroup_root=root, package_id=31003)}\n"
        f"argv = [sys.executable, '-u', '-c', {command!r}, marker]\n"
        "with execution.aichiver_cgroup_containment()(argv, dict(os.environ), AgentRequest(prompt='x', cwd=Path('.')), default_profile('codex'), ctx) as (w, e, t):\n"
        "    run_process(w, cwd='.', stdin='', timeout_seconds=30, cancel_event=threading.Event(), environment=e, on_line=lambda *_: None, replace_env=True, on_terminate=t)\n"
    )
    process = subprocess.Popen([sys.executable, "-c", owner, str(root), str(marker)])
    try:
        deadline = time.monotonic() + 5
        while not marker.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert marker.exists()
        process.kill()
        process.wait(timeout=3)
        assert _settle_test_package_groups(root) == 1
        _wait_dead(int(marker.read_text()))
        assert not tuple(root.glob("authoring-p31003-*"))
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=3)
        _settle_test_package_groups(root)
