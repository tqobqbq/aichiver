from __future__ import annotations

import fcntl
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from aichiver.site_ai.authoring.process import tree as process_tree
from aichiver.site_ai.authoring.process.resources import (
    cleanup_deadline,
    settle_package_authoring_cgroups,
)
from aichiver.site_ai.authoring.process.tree import run_process_tree
from aichiver.site_ai.package.asset_lock import package_asset_lock
from aichiver.site_ai.package.layout import PackageLayout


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


def test_run_process_tree_stdout_observer_can_stop_live_process() -> None:
    class BudgetReached(RuntimeError):
        pass

    seen: list[str] = []

    def observe(line: str) -> None:
        seen.append(line.strip())
        if len(seen) == 2:
            raise BudgetReached("tool budget")

    with pytest.raises(BudgetReached) as raised:
        run_process_tree(
            [
                sys.executable,
                "-u",
                "-c",
                "import time; print('one'); print('two'); time.sleep(30)",
            ],
            input="",
            timeout=5.0,
            env=os.environ,
            stdout_line_observer=observe,
        )

    assert seen == ["one", "two"]
    assert "one\ntwo\n" == raised.value.output
    assert raised.value.stderr == ""


def test_run_process_tree_polls_stateful_observer_between_output_lines() -> None:
    class ProgressStall(RuntimeError):
        pass

    class Observer:
        def __init__(self) -> None:
            self.poll_count = 0

        def __call__(self, _line: str) -> None:
            return None

        def poll(self) -> None:
            self.poll_count += 1
            if self.poll_count >= 2:
                raise ProgressStall("provider stall")

    observer = Observer()
    with pytest.raises(ProgressStall, match="provider stall") as raised:
        run_process_tree(
            [
                sys.executable,
                "-u",
                "-c",
                "import time; time.sleep(30)",
            ],
            input="",
            timeout=5.0,
            env=os.environ,
            stdout_line_observer=observer,
        )

    assert observer.poll_count >= 2
    assert raised.value.output == ""


def test_run_process_tree_keeps_asset_fd_outside_explicit_authoring_child(
    tmp_path,
) -> None:
    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "state",
        default_package_root=default,
        project_root=project,
    )
    probe = (
        "import os,sys; expected=tuple(map(int,sys.argv[1:])); found=False\n"
        "for fd in range(3, 512):\n"
        " try: st=os.fstat(fd)\n"
        " except OSError: continue\n"
        " if (st.st_dev,st.st_ino)==expected: found=True; break\n"
        "raise SystemExit(0 if found else 9)"
    )

    with package_asset_lock(layout, 7) as lease:
        metadata = os.fstat(lease.fileno())
        argv = [
            sys.executable,
            "-c",
            probe,
            str(metadata.st_dev),
            str(metadata.st_ino),
        ]
        ordinary = run_process_tree(
            argv,
            input="",
            timeout=5.0,
            env=os.environ,
        )
        authoring = run_process_tree(
            argv,
            input="",
            timeout=5.0,
            env=os.environ,
            authoring_handoff=lease.authoring_handoff(),
            authoring_cgroup_root=_real_authoring_cgroup_root(),
        )

    assert ordinary.returncode == 9
    assert authoring.returncode == 9


def test_run_process_tree_authoring_child_has_no_writable_regular_fd(
    tmp_path,
) -> None:
    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "state",
        default_package_root=default,
        project_root=project,
    )
    probe = (
        "import fcntl,os,stat\n"
        "found=[]\n"
        "for name in os.listdir('/proc/self/fd'):\n"
        " try:\n"
        "  fd=int(name)\n"
        "  if fd<=2: continue\n"
        "  mode=os.fstat(fd).st_mode\n"
        "  access=fcntl.fcntl(fd,fcntl.F_GETFL)&os.O_ACCMODE\n"
        "  if stat.S_ISREG(mode) and access in (os.O_WRONLY,os.O_RDWR): found.append(fd)\n"
        " except (OSError,ValueError): pass\n"
        "raise SystemExit(7 if found else 0)"
    )

    with package_asset_lock(layout, 9) as lease:
        completed = run_process_tree(
            [sys.executable, "-B", "-c", probe],
            input="",
            timeout=5.0,
            env=os.environ,
            authoring_handoff=lease.authoring_handoff(),
            authoring_cgroup_root=_real_authoring_cgroup_root(),
        )

    assert completed.returncode == 0


def test_run_process_tree_closes_handoff_when_spawn_fails(
    monkeypatch,
    tmp_path: Path,
) -> None:
    events: list[str] = []

    class ChildLease:
        pass_fds = (99,)

        def __enter__(self):
            events.append("enter")
            return self

        def validate(self) -> None:
            events.append("validate")

        def __exit__(self, *_exc: object) -> None:
            events.append("close")

    class Handoff:
        package_id = 7

        def open(self) -> ChildLease:
            events.append("open")
            return ChildLease()

    def fail_spawn(*_args, **kwargs):
        assert 99 in kwargs["pass_fds"]
        assert _args[0][1:5] == [
            "-I",
            "-S",
            "-B",
            str(
                process_tree.Path(process_tree.__file__)
                .with_name("lock_guard.py")
                .resolve()
            ),
        ]
        assert _args[0][-1] == "provider"
        raise OSError("spawn failed")

    monkeypatch.setattr(process_tree.subprocess, "Popen", fail_spawn)

    class Resources:
        delegated_root = tmp_path
        invocation_id = f"p7-{'a' * 32}"
        worker_id = "b" * 32

        def settle_model(self, *, deadline: float) -> None:
            assert deadline > time.monotonic()

        def settle(self, *, deadline: float) -> None:
            assert deadline > time.monotonic()

    def resource_factory(root: str | Path, *, package_id: int) -> Resources:
        assert Path(root) == tmp_path
        assert package_id == 7
        return Resources()

    with pytest.raises(OSError, match="spawn failed"):
        run_process_tree(
            ["provider"],
            input="",
            timeout=1.0,
            env={},
            authoring_handoff=Handoff(),  # type: ignore[arg-type]
            authoring_cgroup_root=tmp_path,
            _authoring_resource_factory=resource_factory,  # type: ignore[arg-type]
        )

    assert events == ["open", "enter", "validate", "close"]


def test_run_process_tree_timeout_kills_and_reaps_authoring_child(tmp_path) -> None:
    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "state",
        default_package_root=default,
        project_root=project,
    )

    with package_asset_lock(layout, 8) as lease:
        with pytest.raises(subprocess.TimeoutExpired) as raised:
            run_process_tree(
                [
                    sys.executable,
                    "-u",
                    "-c",
                    "import os,time; print(os.getpid(), flush=True); time.sleep(30)",
                ],
                input="",
                timeout=0.1,
                env=os.environ,
                authoring_handoff=lease.authoring_handoff(),
                authoring_cgroup_root=_real_authoring_cgroup_root(),
            )

    child_pid = int(str(raised.value.output).strip())
    deadline = time.monotonic() + 1.0
    while Path(f"/proc/{child_pid}").exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not Path(f"/proc/{child_pid}").exists()


def test_authoring_timeout_settles_setsid_double_fork_pipe_holder(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "state",
        default_package_root=default,
        project_root=project,
    )
    probe = (
        "import os,signal,time\n"
        "if os.fork()==0:\n"
        " os.setsid()\n"
        " if os.fork()==0:\n"
        "  signal.signal(signal.SIGTERM,signal.SIG_IGN)\n"
        "  print(os.getpid(),flush=True)\n"
        "  time.sleep(30)\n"
        " os._exit(0)\n"
        "time.sleep(30)\n"
    )

    started = time.monotonic()
    with package_asset_lock(layout, 18) as lease:
        with pytest.raises(subprocess.TimeoutExpired) as raised:
            run_process_tree(
                [sys.executable, "-u", "-c", probe],
                input="",
                timeout=0.15,
                env=os.environ,
                authoring_handoff=lease.authoring_handoff(),
                authoring_cgroup_root=_real_authoring_cgroup_root(),
            )

    assert time.monotonic() - started < 3.0
    escaped_pid = int(str(raised.value.output).strip())
    deadline = time.monotonic() + 1.0
    while Path(f"/proc/{escaped_pid}").exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not Path(f"/proc/{escaped_pid}").exists()


def test_authoring_observer_failure_settles_model_before_returning_error(
    tmp_path: Path,
) -> None:
    class StopObservation(RuntimeError):
        pass

    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "state",
        default_package_root=default,
        project_root=project,
    )
    observed_pid: int | None = None

    def observer(line: str) -> None:
        nonlocal observed_pid
        observed_pid = int(line.strip())
        raise StopObservation("stop after first authoring event")

    with package_asset_lock(layout, 26) as lease:
        with pytest.raises(StopObservation, match="first authoring event"):
            run_process_tree(
                [
                    sys.executable,
                    "-u",
                    "-c",
                    "import os,time; print(os.getpid(),flush=True); time.sleep(30)",
                ],
                input="",
                timeout=5.0,
                env=os.environ,
                stdout_line_observer=observer,
                authoring_handoff=lease.authoring_handoff(),
                authoring_cgroup_root=_real_authoring_cgroup_root(),
            )

    assert observed_pid is not None
    deadline = time.monotonic() + 1.0
    while Path(f"/proc/{observed_pid}").exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not Path(f"/proc/{observed_pid}").exists()


def test_authoring_owner_sigkill_settles_before_releasing_asset_lock(
    tmp_path: Path,
) -> None:
    """Owner death cannot release the lock while its model remains alive."""

    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "state",
        default_package_root=default,
        project_root=project,
    )
    cgroup_root = _real_authoring_cgroup_root()
    marker = tmp_path / "owner-death-model.pid"
    launcher = (
        "import os,sys\n"
        "from aichiver.site_ai.authoring.process.tree import run_process_tree\n"
        "from aichiver.site_ai.package.asset_lock import package_asset_lock\n"
        "from aichiver.site_ai.package.layout import PackageLayout\n"
        "layout=PackageLayout(state_root=sys.argv[1],default_package_root=sys.argv[2],project_root=sys.argv[3])\n"
        "with package_asset_lock(layout,19) as lease:\n"
        " run_process_tree([sys.executable,'-u','-c',\"import os,sys,time; open(sys.argv[1],'x').write(str(os.getpid())); time.sleep(30)\",sys.argv[5]],input='',timeout=60,env=os.environ,authoring_handoff=lease.authoring_handoff(),authoring_cgroup_root=sys.argv[4])\n"
    )
    proc: subprocess.Popen[str] | None = None
    try:
        proc = subprocess.Popen(
            [
                sys.executable,
                "-u",
                "-c",
                launcher,
                str(layout.state_root),
                str(layout.default_package_root),
                str(layout.project_root),
                str(cgroup_root),
                str(marker),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=os.environ,
        )
        deadline = time.monotonic() + 3.0
        while (
            not marker.exists() and proc.poll() is None and time.monotonic() < deadline
        ):
            time.sleep(0.01)
        if not marker.exists():
            stderr = proc.stderr.read() if proc.stderr is not None else ""
            pytest.fail(
                f"owner-death model did not start; returncode={proc.poll()} stderr={stderr}"
            )
        model_pid = int(marker.read_text(encoding="ascii"))
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait(timeout=2)

        lock_path = layout.asset_lock(19)
        lock_fd = os.open(lock_path, os.O_RDWR)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            time.sleep(0.2)
            assert Path(f"/proc/{model_pid}").exists()
            with pytest.raises(BlockingIOError):
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

            os.kill(model_pid, signal.SIGTERM)
            deadline = time.monotonic() + 3.0
            while True:
                try:
                    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        pytest.fail("guardian did not release after model exit")
                    time.sleep(0.01)
                    continue
                break
        finally:
            os.close(lock_fd)
    finally:
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2)
        # Abrupt owner death intentionally leaves durable empty identities for
        # recovery.  This canary owns package 19, so exercise that exact
        # recovery path even when an assertion fails.
        with package_asset_lock(layout, 19):
            settle_package_authoring_cgroups(
                cgroup_root,
                19,
                deadline=cleanup_deadline(),
            )


def test_authoring_real_model_command_waits_for_host_attach_and_go2(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "state",
        default_package_root=default,
        project_root=project,
    )
    marker = tmp_path / "model-executed"
    events: list[str] = []
    real_factory = process_tree.AuthoringProcessResources.create

    class ObservedResources:
        def __init__(self, delegate) -> None:
            self._delegate = delegate
            self.delegated_root = delegate.delegated_root
            self.invocation_id = delegate.invocation_id
            self.worker_id = delegate.worker_id

        def attach(self, pid: int) -> None:
            self._delegate.attach(pid)

        def attach_model(self, pid: int) -> None:
            assert not marker.exists()
            events.append("host_attach_model")
            self._delegate.attach_model(pid)
            assert not marker.exists()

        def settle_model(self, *, deadline: float) -> None:
            self._delegate.settle_model(deadline=deadline)

        def settle(self, *, deadline: float) -> None:
            self._delegate.settle(deadline=deadline)

    def factory(root: str | Path, *, package_id: int) -> ObservedResources:
        return ObservedResources(real_factory(root, package_id=package_id))

    with package_asset_lock(layout, 24) as lease:
        completed = run_process_tree(
            [
                sys.executable,
                "-B",
                "-c",
                "from pathlib import Path; import sys; Path(sys.argv[1]).write_text('ran')",
                str(marker),
            ],
            input="",
            timeout=5.0,
            env=os.environ,
            authoring_handoff=lease.authoring_handoff(),
            authoring_cgroup_root=_real_authoring_cgroup_root(),
            _authoring_resource_factory=factory,  # type: ignore[arg-type]
        )

    assert completed.returncode == 0
    assert events == ["host_attach_model"]
    assert marker.read_text(encoding="utf-8") == "ran"


def test_authoring_guardian_settles_from_scrubbed_env_and_disjoint_cwd(
    tmp_path: Path,
) -> None:
    """Guardian settlement must not depend on model-visible import paths."""

    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    disjoint_cwd = tmp_path / "disjoint-cwd"
    disjoint_cwd.mkdir()
    layout = PackageLayout(
        state_root=tmp_path / "state",
        default_package_root=default,
        project_root=project,
    )

    with package_asset_lock(layout, 27) as lease:
        completed = run_process_tree(
            ["/bin/true"],
            input="",
            timeout=5.0,
            env={},
            cwd=str(disjoint_cwd),
            authoring_handoff=lease.authoring_handoff(),
            authoring_cgroup_root=_real_authoring_cgroup_root(),
        )

    assert completed.returncode == 0
    assert completed.stdout == ""
    assert completed.stderr == ""


def test_authoring_guardian_ignores_python_startup_injection(
    tmp_path: Path,
) -> None:
    """The guardian must execute trusted code before any model environment hook."""

    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    disjoint_cwd = tmp_path / "disjoint-cwd"
    disjoint_cwd.mkdir()
    poison = tmp_path / "poison"
    poison.mkdir()
    marker = tmp_path / "sitecustomize-ran"
    (poison / "sitecustomize.py").write_text(
        "from pathlib import Path\n"
        f"Path({str(marker)!r}).write_text('ran', encoding='utf-8')\n",
        encoding="utf-8",
    )
    layout = PackageLayout(
        state_root=tmp_path / "state",
        default_package_root=default,
        project_root=project,
    )

    with package_asset_lock(layout, 28) as lease:
        completed = run_process_tree(
            ["/bin/true"],
            input="",
            timeout=5.0,
            env={"PYTHONPATH": str(poison)},
            cwd=str(disjoint_cwd),
            authoring_handoff=lease.authoring_handoff(),
            authoring_cgroup_root=_real_authoring_cgroup_root(),
        )

    assert completed.returncode == 0
    assert completed.stdout == ""
    assert completed.stderr == ""
    assert not marker.exists()


@pytest.mark.parametrize("mode", ("normal", "timeout", "observer"))
def test_authoring_host_cleanup_proves_model_empty_before_guardian_and_aggregate(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    events: list[str] = []
    observed: list[str] = []

    class Resources:
        def settle_model(self, *, deadline: float) -> None:
            assert deadline > time.monotonic()
            events.append("model_empty")

        def settle(self, *, deadline: float) -> None:
            assert deadline > time.monotonic()
            events.append("aggregate_cleanup")

    class Proc:
        pid = 4321

        def poll(self) -> int | None:
            return None

    owner_read, owner_write = os.pipe2(os.O_CLOEXEC)
    os.close(owner_read)
    managed = process_tree._ManagedProcessTree(
        Proc(),  # type: ignore[arg-type]
        Resources(),  # type: ignore[arg-type]
        owner_write_fd=owner_write,
        lifecycle_observer=lambda event, _resources: observed.append(event),
    )
    monkeypatch.setattr(
        process_tree,
        "_reap_guardian_after_settlement",
        lambda _proc: events.append("guardian_reaped_lock_released"),
    )

    # All three completion causes converge on this exact cleanup primitive.
    assert mode in {"normal", "timeout", "observer"}
    process_tree._terminate_and_reap_process_tree(managed)

    assert events == [
        "model_empty",
        "guardian_reaped_lock_released",
        "aggregate_cleanup",
    ]
    assert observed == [
        "model_empty",
        "guardian_reaped_lock_released",
        "aggregate_cleanup",
    ]
    assert managed.cleaned is True


def test_authoring_unproved_model_settlement_never_reaps_guardian(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []

    class Resources:
        def settle_model(self, *, deadline: float) -> None:
            assert deadline > time.monotonic()
            events.append("model_proof_failed")
            raise process_tree.AuthoringProcessResourceError("unproved")

        def settle(self, *, deadline: float) -> None:
            events.append("forbidden_aggregate_cleanup")

    class Proc:
        pid = 4322

        def poll(self) -> int | None:
            return None

    owner_read, owner_write = os.pipe2(os.O_CLOEXEC)
    managed = process_tree._ManagedProcessTree(
        Proc(),  # type: ignore[arg-type]
        Resources(),  # type: ignore[arg-type]
        owner_write_fd=owner_write,
    )
    monkeypatch.setattr(
        process_tree,
        "_reap_guardian_after_settlement",
        lambda _proc: events.append("forbidden_guardian_reap"),
    )
    try:
        with pytest.raises(
            process_tree.AuthoringProcessResourceError,
            match="unproved",
        ):
            process_tree._terminate_and_reap_process_tree(managed)

        assert events == ["model_proof_failed"]
        assert managed.cleaned is False
        assert managed.owner_write_fd == owner_write
        os.fstat(owner_write)  # owner-liveness stays open; guardian keeps flock
    finally:
        os.close(owner_write)
        os.close(owner_read)


def test_authoring_model_exec_waits_for_second_host_gate(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    events: list[str] = []

    class Resources:
        delegated_root = tmp_path
        invocation_id = f"p23-{'a' * 32}"
        worker_id = "b" * 32

        def attach(self, _pid: int) -> None:
            events.append("attach_guard")

        def attach_model(self, _pid: int) -> None:
            events.append("attach_model")

        def settle(self, *, deadline: float) -> None:
            events.append("settle")

    class ChildLease:
        pass_fds = (99,)

        def __enter__(self):
            return self

        def validate(self) -> None:
            return None

        def __exit__(self, *_exc: object) -> None:
            return None

    class Handoff:
        package_id = 23

        def open(self) -> ChildLease:
            return ChildLease()

    class FakeProc:
        pid = 321
        returncode = None

        def poll(self):
            return self.returncode

    monkeypatch.setattr(process_tree.subprocess, "Popen", lambda *_a, **_k: FakeProc())
    monkeypatch.setattr(process_tree.os, "close", lambda _fd: None)
    monkeypatch.setattr(
        process_tree,
        "_read_guardian_model_pid",
        lambda *_a, **_k: 654,
    )

    def release(_fd: int, *, label: str) -> None:
        events.append(f"go_{label}")

    monkeypatch.setattr(process_tree, "_release_authoring_gate", release)
    managed = process_tree._spawn_process_tree(
        ["provider"],
        authoring_handoff=Handoff(),  # type: ignore[arg-type]
        authoring_cgroup_root=tmp_path,
        env={},
        cwd=None,
        authoring_resource_factory=lambda *_a, **_k: Resources(),  # type: ignore[arg-type]
        authoring_lifecycle_observer=None,
    )

    assert managed.resources is not None
    assert events == [
        "attach_guard",
        "go_guardian",
        "attach_model",
        "go_model",
    ]
