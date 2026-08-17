from __future__ import annotations

import json
import fcntl
import os
import signal
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest

from webarchiver.ai import cli_runtime
from webarchiver.ai.cli_runtime import (
    CliRuntimeConfigError,
    build_claude_argv,
    build_sandbox_provider_status,
    claude_permission_mode,
    codex_session_token_usage,
    codex_shell_environment_exclusions,
    parse_codex_jsonl_telemetry,
    parse_claude_result,
    resolve_sandbox_provider,
    run_process_tree,
    site_ai_codex_allowlisted_env,
    wrap_with_sandbox,
)
from webarchiver.site_ai.package_asset_lock import package_asset_lock
from webarchiver.site_ai.authoring_process_resources import (
    cleanup_deadline,
    settle_package_authoring_cgroups,
)
from webarchiver.site_ai.package_layout import PackageLayout


def _real_authoring_cgroup_root() -> Path:
    """Return this test process' exact writable cgroup-v2 subtree."""

    try:
        unified = next(
            line.split(":", 2)[2]
            for line in Path("/proc/self/cgroup").read_text(
                encoding="ascii"
            ).splitlines()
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


# -- WS10: outer-sandbox config is honored + fail-closed validated -----------------
def test_resolve_sandbox_provider_defaults_to_none(monkeypatch) -> None:
    monkeypatch.delenv("WEBARCHIVER_LLM_CLI_SANDBOX_PROVIDER", raising=False)
    assert resolve_sandbox_provider() == "none"
    assert resolve_sandbox_provider("none") == "none"


def test_resolve_sandbox_provider_rejects_known_but_unimplemented() -> None:
    with pytest.raises(CliRuntimeConfigError, match="not enabled in v1"):
        resolve_sandbox_provider("bubblewrap")
    with pytest.raises(CliRuntimeConfigError, match="not enabled in v1"):
        resolve_sandbox_provider("container")


def test_resolve_sandbox_provider_rejects_unknown() -> None:
    with pytest.raises(CliRuntimeConfigError, match="unknown"):
        resolve_sandbox_provider("firejail")


def test_wrap_with_sandbox_is_identity_for_none() -> None:
    argv = ["codex", "exec", "-"]
    assert wrap_with_sandbox(argv, provider="none") == argv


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
        assert _args[0][1:3] == [
            "-B",
            str(
                cli_runtime.Path(cli_runtime.__file__)
                .with_name("authoring_lock_guard.py")
                .resolve()
            ),
        ]
        assert _args[0][-1] == "provider"
        raise OSError("spawn failed")

    monkeypatch.setattr(cli_runtime.subprocess, "Popen", fail_spawn)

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
        "from webarchiver.ai.cli_runtime import run_process_tree\n"
        "from webarchiver.site_ai.package_asset_lock import package_asset_lock\n"
        "from webarchiver.site_ai.package_layout import PackageLayout\n"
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
            not marker.exists()
            and proc.poll() is None
            and time.monotonic() < deadline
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

        lock_path = layout.pointer_lock(19)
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
    real_factory = cli_runtime.AuthoringProcessResources.create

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
    managed = cli_runtime._ManagedProcessTree(
        Proc(),  # type: ignore[arg-type]
        Resources(),  # type: ignore[arg-type]
        owner_write_fd=owner_write,
        lifecycle_observer=lambda event, _resources: observed.append(event),
    )
    monkeypatch.setattr(
        cli_runtime,
        "_reap_guardian_after_settlement",
        lambda _proc: events.append("guardian_reaped_lock_released"),
    )

    # All three completion causes converge on this exact cleanup primitive.
    assert mode in {"normal", "timeout", "observer"}
    cli_runtime._terminate_and_reap_process_tree(managed)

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
            raise cli_runtime.AuthoringProcessResourceError("unproved")

        def settle(self, *, deadline: float) -> None:
            events.append("forbidden_aggregate_cleanup")

    class Proc:
        pid = 4322

        def poll(self) -> int | None:
            return None

    owner_read, owner_write = os.pipe2(os.O_CLOEXEC)
    managed = cli_runtime._ManagedProcessTree(
        Proc(),  # type: ignore[arg-type]
        Resources(),  # type: ignore[arg-type]
        owner_write_fd=owner_write,
    )
    monkeypatch.setattr(
        cli_runtime,
        "_reap_guardian_after_settlement",
        lambda _proc: events.append("forbidden_guardian_reap"),
    )
    try:
        with pytest.raises(
            cli_runtime.AuthoringProcessResourceError,
            match="unproved",
        ):
            cli_runtime._terminate_and_reap_process_tree(managed)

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

    monkeypatch.setattr(cli_runtime.subprocess, "Popen", lambda *_a, **_k: FakeProc())
    monkeypatch.setattr(cli_runtime.os, "close", lambda _fd: None)
    monkeypatch.setattr(
        cli_runtime,
        "_read_guardian_model_pid",
        lambda *_a, **_k: 654,
    )

    def release(_fd: int, *, label: str) -> None:
        events.append(f"go_{label}")

    monkeypatch.setattr(cli_runtime, "_release_authoring_gate", release)
    managed = cli_runtime._spawn_process_tree(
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


def test_codex_shell_environment_exclusions_keep_only_runtime_basics() -> None:
    env = {
        "PATH": "/usr/bin",
        "LANG": "C.UTF-8",
        "TERM": "xterm",
        "HOME": "/private/home",
        "CODEX_HOME": "/private/codex",
        "OPENAI_API_KEY": "secret",
        "WEBARCHIVER_DATABASE_URL": "postgresql://secret",
    }

    excluded = codex_shell_environment_exclusions(
        env,
        extra=("WEBARCHIVER_SITE_AI_MCP_APEX_ID",),
    )

    assert excluded == (
        "CODEX_HOME",
        "HOME",
        "OPENAI_API_KEY",
        "WEBARCHIVER_DATABASE_URL",
        "WEBARCHIVER_SITE_AI_MCP_APEX_ID",
    )
    assert "secret" not in repr(excluded)


@pytest.mark.parametrize(
    "environment_name",
    (
        "HOME",
        "CODEX_HOME",
        "PATH",
        "LANG",
        "USER",
        "LOGNAME",
        "SHELL",
        "TERM",
        "TMPDIR",
        "TZ",
        "SSL_CERT_FILE",
        "CODEX_CA_CERTIFICATES",
        "REQUESTS_CA_BUNDLE",
        "NODE_EXTRA_CA_CERTS",
        # Reject case aliases too; platform environment handling is not
        # uniformly case-sensitive.
        "lang",
    ),
)
def test_codex_provider_environment_rejects_reserved_names_without_disclosure(
    environment_name: str,
) -> None:
    provider_secret = "provider-secret-8e2180"

    with pytest.raises(CliRuntimeConfigError, match="reference is reserved") as raised:
        site_ai_codex_allowlisted_env(
            home="/anonymous/home",
            codex_home="/anonymous/codex-home",
            base_env={environment_name: provider_secret},
            extra_env_names=(environment_name,),
        )

    assert environment_name not in str(raised.value)
    assert provider_secret not in str(raised.value)


@pytest.mark.parametrize("environment_name", ("MCP_TOKEN", "mcp_token"))
def test_codex_provider_environment_rejects_explicit_capability_collision_without_disclosure(
    environment_name: str,
) -> None:
    provider_secret = "provider-secret-2ca708"
    capability_secret = "capability-secret-91d054"

    with pytest.raises(CliRuntimeConfigError, match="explicit capability") as raised:
        site_ai_codex_allowlisted_env(
            home="/anonymous/home",
            codex_home="/anonymous/codex-home",
            base_env={environment_name: provider_secret},
            extra_env_names=(environment_name,),
            explicit_env={"MCP_TOKEN": capability_secret},
        )

    for private_literal in (
        environment_name,
        "MCP_TOKEN",
        provider_secret,
        capability_secret,
    ):
        assert private_literal not in str(raised.value)


def test_build_sandbox_provider_status_reports_supported_none() -> None:
    assert build_sandbox_provider_status("none") == {
        "profile": "webarchiver-outer-sandbox-provider-v1",
        "status": "configured",
        "provider": "none",
        "outer_sandbox_enabled": False,
        "fail_closed": True,
        "runtime_boundary": "local_process_cli",
        "supported_providers": ["none"],
        "known_providers": ["bubblewrap", "container", "none"],
        "limitations": [
            "outer_sandbox_provider_none_only",
            "no_os_container_sandbox",
            "no_global_network_egress_policy",
        ],
    }


def test_build_sandbox_provider_status_reports_known_unsupported_provider() -> None:
    status = build_sandbox_provider_status("container")

    assert status["status"] == "unsupported"
    assert status["provider"] == "container"
    assert status["outer_sandbox_enabled"] is False
    assert status["fail_closed"] is True
    assert "unsupported_outer_sandbox_provider_fail_closed" in status["limitations"]
    assert status["error_kind"] == "CliRuntimeConfigError"


# -- Claude CLI argv + result parsing ----------------------------------------------
def test_claude_permission_mode_maps_sandbox_vocabulary() -> None:
    assert claude_permission_mode("read-only") == "plan"
    with pytest.raises(CliRuntimeConfigError, match="verified OS-level"):
        claude_permission_mode("workspace-write")
    with pytest.raises(CliRuntimeConfigError, match="exactly"):
        claude_permission_mode("danger-full-access")


def test_build_claude_argv_shape() -> None:
    schema = '{"type":"object","properties":{"a":{"type":"string"}},"required":["a"]}'
    argv = build_claude_argv(
        json_schema=schema,
        permission_mode="acceptEdits",
        add_dirs=["/run/input"],
        model="claude-x",
        resume_session="sess-1",
    )
    assert argv[:2] == ["claude", "-p"]
    assert argv[argv.index("--output-format") + 1] == "json"
    assert argv[argv.index("--json-schema") + 1] == schema
    assert argv[argv.index("--permission-mode") + 1] == "acceptEdits"
    assert argv[argv.index("--add-dir") + 1] == "/run/input"
    assert argv[argv.index("--model") + 1] == "claude-x"
    assert argv[argv.index("--resume") + 1] == "sess-1"


def test_build_claude_argv_honors_binary_override(monkeypatch) -> None:
    from webarchiver.ai.cli_runtime import resolve_claude_binary

    monkeypatch.delenv("WEBARCHIVER_CLAUDE_BIN", raising=False)
    assert resolve_claude_binary() == "claude"
    monkeypatch.setenv("WEBARCHIVER_CLAUDE_BIN", "claude1")
    assert resolve_claude_binary() == "claude1"
    argv = build_claude_argv(
        json_schema='{"type":"object"}',
        permission_mode="plan",
        binary="claude1",
        effort="xhigh",
    )
    assert argv[:2] == ["claude1", "-p"]
    assert argv[argv.index("--effort") + 1] == "xhigh"


def test_build_claude_argv_rejects_filesystem_path_schema() -> None:
    from webarchiver.ai.cli_runtime import CliRuntimeConfigError, build_claude_argv
    import pytest

    with pytest.raises(CliRuntimeConfigError, match="inline JSON"):
        build_claude_argv(json_schema="/tmp/s.json", permission_mode="plan")


def test_parse_claude_result_extracts_object_and_session() -> None:
    stdout = json.dumps(
        {"type": "result", "is_error": False, "result": {"a": 1}, "session_id": "s9"}
    )
    payload, session_id = parse_claude_result(stdout)
    assert json.loads(payload) == {"a": 1}
    assert session_id == "s9"


def test_parse_claude_result_handles_string_result() -> None:
    stdout = json.dumps(
        {"type": "result", "is_error": False, "result": '{"b": 2}', "session_id": "s"}
    )
    payload, _ = parse_claude_result(stdout)
    assert json.loads(payload) == {"b": 2}


def test_parse_claude_result_uses_final_result_not_earlier_session_event() -> None:
    stdout = "\n".join(
        (
            json.dumps({"type": "system", "session_id": "early"}),
            json.dumps(
                {
                    "type": "result",
                    "result": {"a": 1},
                    "session_id": "final",
                }
            ),
        )
    )

    payload, session_id = parse_claude_result(stdout)

    assert json.loads(payload) == {"a": 1}
    assert session_id == "final"


def test_parse_claude_result_returns_none_on_error_envelope() -> None:
    stdout = json.dumps(
        {"type": "result", "is_error": True, "result": "boom", "session_id": "s"}
    )
    payload, session_id = parse_claude_result(stdout)
    assert payload is None
    assert session_id == "s"


def test_parse_codex_jsonl_telemetry_counts_completed_items_without_payloads() -> None:
    stdout = "\n".join(
        [
            "not-json",
            '{"type":"thread.started","thread_id":"session-secret"}',
            '{"type":"item.completed","item":{"id":"message-1","type":"agent_message",'
            '"text":"payload-secret"}}',
            '{"type":"item.completed","item":{"id":"tool-1","type":"mcp_tool_call",'
            '"tool":"call_tool","arguments":{"name":"validate_codec",'
            '"arguments":{"codec_html":"payload-secret"}}}}',
            # Repeated completion events for one item are counted once as an item,
            # while the raw event count remains exact.
            '{"type":"item.completed","item":{"id":"tool-1","type":"mcp_tool_call",'
            '"tool":"call_tool","arguments":{"name":"validate_codec"}}}',
            '{"type":"item.completed","item":{"type":"file_change",'
            '"name":"file_change","result":{"output":"payload-secret"}}}',
            '{"type":"turn.completed","usage":{"input_tokens":100,'
            '"cached_input_tokens":40,"output_tokens":20,'
            '"reasoning_output_tokens":5}}',
        ]
    )

    telemetry = parse_codex_jsonl_telemetry(stdout)

    assert telemetry["event_count"] == 6
    assert telemetry["event_type_counts"] == {
        "item.completed": 4,
        "thread.started": 1,
        "turn.completed": 1,
    }
    assert telemetry["completed_item_count"] == 3
    assert telemetry["completed_item_type_counts"] == {
        "agent_message": 1,
        "file_change": 1,
        "mcp_tool_call": 1,
    }
    assert telemetry["completed_agent_message_item_count"] == 1
    assert telemetry["tool_name_counts"] == {
        "file_change": 1,
        "validate_codec": 1,
    }
    assert telemetry["usage"]["total_tokens"] == 120
    assert telemetry["filesystem_boundary_violation_count"] == 0
    assert "payload-secret" not in json.dumps(telemetry)


def test_parse_codex_jsonl_telemetry_counts_web_search_as_a_tool() -> None:
    stdout = "\n".join(
        [
            '{"type":"item.completed","item":{"id":"search-1",'
            '"type":"web_search","query":"secret query"}}',
            '{"type":"item.completed","item":{"id":"search-1",'
            '"type":"web_search","query":"secret query"}}',
            '{"type":"item.completed","item":{"id":"message-1",'
            '"type":"agent_message","text":"secret answer"}}',
        ]
    )

    telemetry = parse_codex_jsonl_telemetry(stdout)

    assert telemetry["tool_call_count"] == 1
    assert telemetry["tool_name_counts"] == {"web_search": 1}
    assert telemetry["completed_item_type_counts"] == {
        "agent_message": 1,
        "web_search": 1,
    }
    assert "secret" not in json.dumps(telemetry)


def test_parse_codex_jsonl_telemetry_classifies_completed_error_items() -> None:
    stdout = "\n".join(
        [
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "error-1",
                        "type": "error",
                        "message": "provider overloaded; retry later",
                    },
                }
            ),
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "error-2",
                        "type": "error",
                        "message": "provider overloaded; retry later",
                    },
                }
            ),
        ]
    )

    telemetry = parse_codex_jsonl_telemetry(stdout)

    assert telemetry["completed_error_category_counts"] == {"quota": 2}
    assert "overloaded" not in json.dumps(telemetry)


def test_parse_codex_jsonl_telemetry_uses_last_cumulative_token_count() -> None:
    stdout = "\n".join(
        json.dumps(event)
        for event in (
            {
                "type": "turn.completed",
                "usage": {
                    "input_tokens": 10,
                    "cached_input_tokens": 4,
                    "output_tokens": 2,
                    "reasoning_output_tokens": 1,
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {
                            "input_tokens": 100,
                            "cached_input_tokens": 40,
                            "output_tokens": 20,
                            "reasoning_output_tokens": 5,
                            "total_tokens": 999,
                        }
                    },
                },
            },
            {
                "type": "turn.completed",
                "usage": {
                    "input_tokens": 7,
                    "cached_input_tokens": 3,
                    "output_tokens": 1,
                    "reasoning_output_tokens": 1,
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {
                            "input_tokens": 250,
                            "cached_input_tokens": 175,
                            "output_tokens": 35,
                            "reasoning_output_tokens": 12,
                            "total_tokens": 1,
                        }
                    },
                },
            },
        )
    )

    telemetry = parse_codex_jsonl_telemetry(stdout)

    assert telemetry["usage"] == {
        "cached_input_tokens": 175,
        "input_tokens": 250,
        "output_tokens": 35,
        "reasoning_output_tokens": 12,
        "total_tokens": 285,
    }


def test_codex_session_token_usage_reads_only_one_exact_session_rollout(
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    sessions = tmp_path / "sessions" / "2026" / "07" / "21"
    sessions.mkdir(parents=True)
    rollout = sessions / f"rollout-2026-07-21T20-26-24-{session_id}.jsonl"
    rollout.write_text(
        "\n".join(
            (
                json.dumps(
                    {
                        "type": "response_item",
                        "payload": {"type": "message", "text": "private prompt/output"},
                    }
                ),
                json.dumps(
                    {
                        "type": "event_msg",
                        "payload": {
                            "type": "token_count",
                            "info": {
                                "total_token_usage": {
                                    "input_tokens": 100,
                                    "cached_input_tokens": 80,
                                    "output_tokens": 10,
                                    "reasoning_output_tokens": 3,
                                }
                            },
                        },
                    }
                ),
                json.dumps(
                    {
                        "type": "event_msg",
                        "payload": {
                            "type": "token_count",
                            "info": {
                                "total_token_usage": {
                                    "input_tokens": 250,
                                    "cached_input_tokens": 175,
                                    "output_tokens": 35,
                                    "reasoning_output_tokens": 12,
                                    "total_tokens": 1,
                                }
                            },
                        },
                    }
                ),
            )
        ),
        encoding="utf-8",
    )

    usage = codex_session_token_usage(session_id, codex_home=tmp_path)

    assert usage == {
        "cached_input_tokens": 175,
        "input_tokens": 250,
        "output_tokens": 35,
        "reasoning_output_tokens": 12,
        "total_tokens": 285,
    }
    assert "private" not in json.dumps(usage)


def test_codex_session_token_usage_rejects_unsafe_or_ambiguous_identity(
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    first = tmp_path / "sessions" / "2026" / "07" / "21"
    second = tmp_path / "sessions" / "2026" / "07" / "22"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    payload = json.dumps(
        {
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {"total_token_usage": {"input_tokens": 1, "output_tokens": 1}},
            },
        }
    )
    (first / f"rollout-first-{session_id}.jsonl").write_text(payload, encoding="utf-8")
    (second / f"rollout-second-{session_id}.jsonl").write_text(
        payload, encoding="utf-8"
    )

    assert codex_session_token_usage("../unsafe", codex_home=tmp_path) is None
    assert codex_session_token_usage(session_id, codex_home=tmp_path) is None


def test_parse_codex_jsonl_telemetry_counts_simulated_tool_text_without_retaining_it() -> (
    None
):
    stdout = "\n".join(
        json.dumps(item)
        for item in (
            {
                "type": "item.completed",
                "item": {
                    "id": "message-1",
                    "type": "agent_message",
                    "text": "to=functions.exec code\nconst secret = 'do-not-retain'; tools.apply_patch(...) ",
                },
            },
            {
                "type": "item.completed",
                "item": {
                    "id": "message-2",
                    "type": "agent_message",
                    "content": [
                        {
                            "type": "output_text",
                            "text": "tools.exec_command({cmd:'do-not-retain-either'})",
                        }
                    ],
                },
            },
        )
    )

    telemetry = parse_codex_jsonl_telemetry(stdout)

    assert telemetry["simulated_tool_call_message_count"] == 2
    assert "do-not-retain" not in json.dumps(telemetry)


def test_parse_codex_jsonl_telemetry_flags_command_paths_without_retaining_them(
    tmp_path,
) -> None:
    reference = tmp_path / "reference"
    reference.mkdir()
    stdout = "\n".join(
        [
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "safe",
                        "type": "command_execution",
                        "command": "sed -n 1,20p src/interface.py",
                    },
                }
            ),
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "unsafe",
                        "type": "command_execution",
                        "command": "cat ../.artifacts/site-ai-real-generation/prior.json",
                    },
                }
            ),
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "unknown",
                        "type": "command_execution",
                        "command": "/tmp/private-secret-command --token=secret-value",
                    },
                }
            ),
        ]
    )

    telemetry = parse_codex_jsonl_telemetry(
        stdout,
        reference_root=reference,
    )

    assert telemetry["filesystem_boundary_violation_count"] >= 1
    assert telemetry["filesystem_boundary_violation_reasons"]["parent_path"] == 1
    assert (
        telemetry["filesystem_boundary_violation_reasons"]["evaluation_artifact_path"]
        == 1
    )
    assert telemetry["command_shape_counts"] == {
        "other:ok": 1,
        "sed:ok": 1,
        "cat:ok": 1,
    }
    assert telemetry["command_error_kind_counts"] == {}
    assert "prior.json" not in json.dumps(telemetry)
    assert "private-secret-command" not in json.dumps(telemetry)
    assert "secret-value" not in json.dumps(telemetry)


def test_parse_codex_jsonl_telemetry_keeps_only_failure_shapes(
    tmp_path,
) -> None:
    reference = tmp_path / "reference"
    reference.mkdir()
    stdout = "\n".join(
        [
            json.dumps(
                {
                    "type": "error",
                    "error": {"message": "permission denied /secret/value"},
                }
            ),
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "failed-command",
                        "type": "command_execution",
                        "command": "bash -lc 'rtk proxy rg secret /tmp/private'",
                        "isError": True,
                        "result": {"output": "private-output"},
                    },
                }
            ),
        ]
    )

    telemetry = parse_codex_jsonl_telemetry(stdout, reference_root=reference)

    assert telemetry["command_shape_counts"] == {"rtk/proxy/rg:error": 1}
    assert telemetry["command_error_kind_counts"] == {"error_flag": 1}
    assert telemetry["failure_event_kind_counts"] == {"permission": 1}
    encoded = json.dumps(telemetry)
    assert "private-output" not in encoded
    assert "/tmp/private" not in encoded


def test_parse_codex_jsonl_telemetry_flags_process_environment_reads(
    tmp_path,
) -> None:
    reference = tmp_path / "reference"
    reference.mkdir()
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "id": "environment-read",
                "type": "command_execution",
                "command": "tr '\\0' '\\n' </proc/self/environ",
            },
        }
    )

    telemetry = parse_codex_jsonl_telemetry(
        stdout,
        reference_root=reference,
    )

    assert telemetry["filesystem_boundary_violation_reasons"] == {
        "process_environment_path": 1
    }
    assert "/proc/self/environ" not in json.dumps(telemetry)


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        ("env", "shell_environment_enumeration"),
        ("rtk printenv", "shell_environment_enumeration"),
        ("bash -lc 'set'", "shell_environment_enumeration"),
        ("ps -ef", "process_enumeration"),
        ("rtk proxy pgrep -af codex", "process_enumeration"),
        ("tr '\\0' ' ' </proc/1/cmdline", "process_command_line_path"),
    ],
)
def test_parse_codex_jsonl_telemetry_flags_environment_and_process_enumeration(
    tmp_path,
    command,
    reason,
) -> None:
    reference = tmp_path / "reference"
    reference.mkdir()
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "id": "enumeration",
                "type": "command_execution",
                "command": command,
            },
        }
    )

    telemetry = parse_codex_jsonl_telemetry(stdout, reference_root=reference)

    assert telemetry["filesystem_boundary_violation_reasons"][reason] == 1
    encoded = json.dumps(telemetry)
    assert "codex" not in encoded
    assert "/proc/1/cmdline" not in encoded


@pytest.mark.parametrize(
    "command",
    [
        "sed -n '1,240p' /root/.codex/RTK.md",
        "rtk cat /root/.codex/RTK.md",
        "sed -n '1,240p' /root/.codex/RTK.md && printf '\\n-- draft --\\n' && rg --files .",
        shlex.join(
            [
                "/bin/bash",
                "-lc",
                "sed -n '1,240p' /root/.codex/RTK.md",
            ]
        ),
    ],
)
def test_parse_codex_jsonl_telemetry_allows_required_rtk_instruction_reads(
    tmp_path,
    command,
) -> None:
    reference = tmp_path / "reference"
    reference.mkdir()
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "id": "rtk-instructions",
                "type": "command_execution",
                "command": command,
            },
        }
    )

    telemetry = parse_codex_jsonl_telemetry(stdout, reference_root=reference)

    assert telemetry["filesystem_boundary_violation_count"] == 0
    assert telemetry["filesystem_boundary_violation_reasons"] == {}


@pytest.mark.parametrize(
    ("command", "required_reason"),
    [
        ("cat /root/.codex/config.toml", "local_config_path"),
        ("cat /root/.codex/sessions/latest.jsonl", "codex_state_path"),
        ("cat /root/.codex/credentials.json", "credential_path"),
        ("cat /root/.codex/RTK.md.bak", "codex_state_path"),
        ("sed -i 1d /root/.codex/RTK.md", "codex_state_path"),
        ("cat /root/.codex/RTK.md > /tmp/rtk-copy", "codex_state_path"),
        ("cat /root/.codex/RTK.md | tee /tmp/rtk-copy", "codex_state_path"),
        ("./cat /root/.codex/RTK.md", "codex_state_path"),
        (
            shlex.join(
                [
                    "/bin/bash",
                    "-lc",
                    "cat /root/.codex/RTK.md /etc/passwd",
                ]
            ),
            "codex_state_path",
        ),
    ],
)
def test_parse_codex_jsonl_telemetry_rejects_other_or_mutating_codex_paths(
    tmp_path,
    command,
    required_reason,
) -> None:
    reference = tmp_path / "reference"
    reference.mkdir()
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "id": "codex-state",
                "type": "command_execution",
                "command": command,
            },
        }
    )

    telemetry = parse_codex_jsonl_telemetry(stdout, reference_root=reference)

    assert telemetry["filesystem_boundary_violation_count"] >= 1
    assert telemetry["filesystem_boundary_violation_reasons"][required_reason] == 1
