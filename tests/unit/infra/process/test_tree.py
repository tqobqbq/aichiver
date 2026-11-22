from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Event
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from aichiver.infra.process import tree as process_tree
from aichiver.infra.process.resources import AuthoringProcessResources, cleanup_deadline
from aichiver.infra.process.tree import AuthoringProcessCancelled, run_process_tree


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


@pytest.mark.parametrize("error", [FileNotFoundError, ProcessLookupError])
def test_alive_handles_process_disappearing_during_stat_read(monkeypatch, error):
    monkeypatch.setattr(Path, "read_text", Mock(side_effect=error))
    assert not _alive(123)


def test_streaming_drains_large_stdin_stdout_and_stderr_without_deadlock():
    payload = "中文🙂" * 40000
    result = run_process_tree(
        [sys.executable, "-u", "-c", "import sys; sys.stderr.write('e'*200000); print(sys.stdin.read(), end='')"],
        input=payload, timeout=5, env=os.environ,
    )
    assert result.returncode == 0
    assert result.stdout == payload
    assert result.stderr == "e" * 200000


def test_stdout_observer_can_stop_and_reap_a_live_process():
    observed = []

    def observe(line):
        observed.append(line)
        if line == "two\n":
            raise ValueError("observer failed")

    with pytest.raises(ValueError, match="observer failed") as raised:
        run_process_tree(
            [sys.executable, "-u", "-c", "import sys,time; sys.stdout.write('one\\ntwo\\nthree\\n'); time.sleep(30)"],
            input="", timeout=5, env=os.environ, stdout_line_observer=observe,
        )
    assert observed == ["one\n", "two\n", "three\n"]
    assert raised.value.output == ""
    assert raised.value.stderr == ""


def test_observer_owns_stdout_including_the_final_unterminated_line():
    observed = []
    payload = "x" * 65536
    result = run_process_tree(
        [sys.executable, "-c", "import sys; print(sys.stdin.read(), end='')"],
        input=payload, timeout=5, env=os.environ, stdout_line_observer=observed.append,
    )
    assert result.returncode == 0
    assert result.stdout == ""
    assert observed == [payload]


def test_timeout_kills_process_group_and_reaps_the_direct_child():
    pids = []
    with pytest.raises(subprocess.TimeoutExpired):
        run_process_tree(
            [sys.executable, "-u", "-c", "import os,subprocess,sys,time; child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)']); print(os.getpid(),child.pid); time.sleep(30)"],
            input="", timeout=0.4, env=os.environ,
            stdout_line_observer=lambda line: pids.extend(map(int, line.split())),
        )
    assert len(pids) == 2
    for pid in pids:
        _wait_dead(pid)


def test_cancel_interrupts_a_child_even_when_it_never_reads_large_stdin():
    cancellation, started = Event(), Event()
    pids = []

    def observe(line):
        pids.append(int(line))
        started.set()

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            run_process_tree,
            [sys.executable, "-u", "-c", "import os,time; print(os.getpid()); time.sleep(30)"],
            input="x" * 2000000, timeout=20, env=os.environ,
            stdout_line_observer=observe, cancel_event=cancellation,
        )
        try:
            assert started.wait(timeout=3)
            cancellation.set()
            with pytest.raises(AuthoringProcessCancelled):
                future.result(timeout=3)
        finally:
            cancellation.set()
    assert not Path(f"/proc/{pids[0]}").exists()


def test_precancelled_command_allocates_no_process_or_cgroup(monkeypatch):
    cancellation = Event()
    cancellation.set()
    spawn = Mock()
    monkeypatch.setattr(process_tree.subprocess, "Popen", spawn)
    with pytest.raises(AuthoringProcessCancelled):
        run_process_tree(["provider"], input="", timeout=1, env={}, cancel_event=cancellation)
    spawn.assert_not_called()


def test_spawn_failure_cleans_the_created_cgroup(tmp_path, monkeypatch):
    resources = SimpleNamespace(path=tmp_path, settle=Mock())
    monkeypatch.setattr(process_tree.AuthoringProcessResources, "create", Mock(return_value=resources))
    monkeypatch.setattr(process_tree.subprocess, "Popen", Mock(side_effect=OSError("cannot spawn")))
    with pytest.raises(OSError, match="cannot spawn"):
        run_process_tree(["provider"], input="", timeout=1, env={}, package_id=1, authoring_cgroup_root=tmp_path)
    resources.settle.assert_called_once()


def test_command_is_not_executed_if_the_launcher_cannot_join_its_cgroup(tmp_path, monkeypatch):
    marker = tmp_path / "command-started"
    resources = SimpleNamespace(path=tmp_path / "missing-group", settle=Mock())
    monkeypatch.setattr(process_tree.AuthoringProcessResources, "create", Mock(return_value=resources))
    result = run_process_tree(
        [sys.executable, "-c", "import pathlib,sys; pathlib.Path(sys.argv[1]).touch()", str(marker)],
        input="", timeout=5, env=os.environ, package_id=1, authoring_cgroup_root=tmp_path,
    )
    assert result.returncode != 0
    assert not marker.exists()
    resources.settle.assert_called_once()


def test_repeated_commands_do_not_leak_host_pipe_descriptors():
    before = len(tuple(Path("/proc/self/fd").iterdir()))
    for _ in range(8):
        result = run_process_tree([sys.executable, "-c", "print('ok')"], input="", timeout=5, env=os.environ)
        assert result.stdout == "ok\n"
    assert len(tuple(Path("/proc/self/fd").iterdir())) == before


def test_real_command_enters_one_cgroup_before_exec_and_does_not_inherit_host_fds(tmp_path):
    root = _real_cgroup_root()
    command = (
        "import fcntl,json,os,pathlib,stat; found=[]\n"
        "for raw in os.listdir('/proc/self/fd'):\n"
        " try:\n"
        "  fd=int(raw)\n"
        "  if fd>2 and stat.S_ISREG(os.fstat(fd).st_mode): found.append(fd)\n"
        " except OSError: pass\n"
        "print(json.dumps({'group':pathlib.Path('/proc/self/cgroup').read_text(),'files':found}))"
    )
    with (tmp_path / "host-only.lock").open("w"):
        result = run_process_tree(
            [sys.executable, "-c", command], input="", timeout=5, env=os.environ,
            package_id=31001, authoring_cgroup_root=root,
        )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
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
    result = run_process_tree(
        [sys.executable, "-u", "-c", command, str(marker)], input="", timeout=5, env=os.environ,
        package_id=31002, authoring_cgroup_root=root,
    )
    assert result.returncode == 0, result.stderr
    _wait_dead(int(marker.read_text()))
    assert not tuple(root.glob("authoring-p31002-*"))


def _settle_test_package_groups(root: Path) -> int:
    # The real delegated root may hold other sessions' authoring groups.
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
        "import os,sys; from aichiver.infra.process.tree import run_process_tree; "
        f"run_process_tree([sys.executable,'-u','-c',{command!r},sys.argv[2]],"
        "input='',timeout=30,env=os.environ,package_id=31003,authoring_cgroup_root=sys.argv[1])"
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
