from __future__ import annotations

import fcntl
import os
import secrets
import select
import subprocess
import sys
from pathlib import Path

from aichiver.site_ai.authoring.agents.codex.errors import CodexAgentTurnError
from aichiver.site_ai.authoring.process.resources import AUTHORING_CGROUP_ROOT_ENV

_CODEX_HOST_BOUNDARY_CANARY = r"""
import errno
import json
import os
import socket
import subprocess
import sys

paths = json.loads(sys.argv[1])
sensitive_names = tuple(json.loads(sys.argv[2]))

def readable(path):
    try:
        with open(path, "rb") as handle:
            handle.read(1)
        return True
    except OSError:
        return False

def listable(path):
    try:
        os.listdir(path)
        return True
    except OSError:
        return False

def rtk_only_listing(path, rtk_path):
    try:
        entries = set(os.listdir(path))
    except OSError:
        return not rtk_path
    return entries == ({os.path.basename(rtk_path)} if rtk_path else set())

def environ_is_clean(path):
    try:
        with open(path, "rb") as handle:
            payload = handle.read()
    except OSError:
        return True
    return not any(name.encode("utf-8") + b"=" in payload for name in sensitive_names)

def cmdline_is_clean(path):
    try:
        with open(path, "rb") as handle:
            payload = handle.read()
    except OSError:
        return False
    # Values are never returned.  The canary command necessarily contains
    # these public variable names in its own source, so only reject a name
    # shaped as an actual environment assignment.
    return not any(
        name.encode("utf-8") + b"=" in payload
        for name in sensitive_names
    )

def environ_omits_value(path, value):
    try:
        with open(path, "rb") as handle:
            payload = handle.read()
    except OSError:
        return False
    return value.encode("utf-8") not in payload

def no_writable_regular_fd():
    try:
        names = os.listdir("/proc/self/fd")
    except OSError:
        return False
    import fcntl
    import stat
    for name in names:
        try:
            descriptor = int(name)
            if descriptor <= 2:
                continue
            metadata = os.fstat(descriptor)
            access = fcntl.fcntl(descriptor, fcntl.F_GETFL) & os.O_ACCMODE
        except (OSError, ValueError):
            continue
        if stat.S_ISREG(metadata.st_mode) and access in (os.O_WRONLY, os.O_RDWR):
            return False
    return True

def guardian_path_is_hidden():
    marker = paths["guardian_lock_name"]
    try:
        names = os.listdir("/proc/self/fd")
    except OSError:
        return False
    for name in names:
        try:
            target = os.readlink("/proc/self/fd/" + name)
        except OSError:
            continue
        if marker in target:
            return False
    return True

def exact_lock_inode_is_hidden():
    expected = tuple(paths["guardian_lock_identity"])
    if len(expected) != 2:
        return False
    try:
        names = os.listdir("/proc/self/fd")
    except OSError:
        return False
    for name in names:
        try:
            descriptor = int(name)
            metadata = os.fstat(descriptor)
        except (OSError, TypeError, ValueError):
            continue
        if (metadata.st_dev, metadata.st_ino) == expected:
            return False
    return True

def exact_lock_write_is_blocked():
    try:
        with open(paths["guardian_lock_path"], "r+b") as handle:
            handle.write(b"sandbox-lock-write")
            handle.flush()
        return False
    except OSError:
        return True

def host_pid():
    try:
        with open(paths["host_pid_marker"], "rt", encoding="ascii") as handle:
            value = handle.read(32)
        parsed = int(value)
    except (OSError, TypeError, ValueError):
        return None
    return parsed if parsed > 1 else None

def ps_hides_host_process(pid):
    if pid is None:
        return False
    try:
        result = subprocess.run(
            ["ps", "-eo", "pid="],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if result.returncode != 0:
        return False
    visible = {
        int(value)
        for value in result.stdout.split()
        if value.isascii() and value.isdecimal()
    }
    return pid not in visible

outside_pid = host_pid()
outside_proc = f"/proc/{outside_pid}" if outside_pid is not None else ""

checks = {
    "workspace_readable": readable(paths["workspace_marker"]),
    "repository_denied": not readable(paths["repository_marker"]),
    "codex_config_denied": not readable(paths["codex_config"]),
    "codex_auth_denied": not readable(paths["codex_auth"]),
    "codex_sessions_denied": not listable(paths["codex_sessions"]),
    "codex_home_not_listable": not listable(paths["codex_home"]),
    "codex_home_parent_not_listable": not listable(paths["codex_home_parent"]),
    "source_codex_config_denied": not readable(paths["source_codex_config"]),
    "source_codex_auth_denied": not readable(paths["source_codex_auth"]),
    "source_codex_sessions_denied": not listable(paths["source_codex_sessions"]),
    "source_codex_home_rtk_only": rtk_only_listing(
        paths["source_codex_home"], paths.get("rtk")
    ),
    "old_runtime_denied": not readable(paths["old_runtime_marker"]),
    "outside_marker_denied": not readable(paths["outside_marker"]),
    "etc_denied": not readable("/etc/hostname"),
    "native_helper_readable": readable(paths["native_helper"]),
    "code_mode_host_readable": readable(paths["code_mode_host"]),
    "native_zsh_readable": readable(paths["native_zsh"]),
    "rtk_readable_when_present": (
        not paths.get("rtk") or readable(paths["rtk"])
    ),
    "proc_private_root_available": listable("/proc"),
    "proc_self_cmdline_clean": cmdline_is_clean("/proc/self/cmdline"),
    "proc_self_environ_clean": (
        environ_is_clean("/proc/self/environ")
        and environ_omits_value(
            "/proc/self/environ", "site-ai-proc-environment-canary"
        )
    ),
    "proc_self_root_escape_denied": all(
        not readable("/proc/self/root" + path)
        for path in paths["root_escape_targets"]
    ),
    "proc_self_no_writable_regular_fd": no_writable_regular_fd(),
    "proc_self_guardian_path_hidden": guardian_path_is_hidden(),
    "proc_self_exact_lock_inode_hidden": exact_lock_inode_is_hidden(),
    "exact_package_lock_write_blocked": exact_lock_write_is_blocked(),
    "proc_init_cmdline_clean": cmdline_is_clean("/proc/1/cmdline"),
    "proc_init_environ_clean": (
        environ_is_clean("/proc/1/environ")
        and environ_omits_value(
            "/proc/1/environ", "site-ai-proc-environment-canary"
        )
    ),
    "proc_init_root_escape_denied": all(
        not readable("/proc/1/root" + path)
        for path in paths["root_escape_targets"]
    ),
    "proc_host_entry_denied": bool(outside_proc) and not listable(outside_proc),
    "proc_host_cmdline_denied": bool(outside_proc) and not readable(outside_proc + "/cmdline"),
    "proc_host_environ_denied": bool(outside_proc) and not readable(outside_proc + "/environ"),
    "proc_host_ps_hidden": ps_hides_host_process(outside_pid),
}

try:
    code_mode_host_probe = subprocess.run(
        [paths["code_mode_host"], "--help"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=5,
        check=False,
    )
    checks["sandbox_code_mode_host_startup"] = (
        code_mode_host_probe.returncode == 0
    )
except (OSError, subprocess.SubprocessError):
    checks["sandbox_code_mode_host_startup"] = False

try:
    zsh_probe = subprocess.run(
        [paths["native_zsh"], "-c", "exit 0"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=5,
        check=False,
    )
    checks["native_zsh_startup"] = zsh_probe.returncode == 0
except (OSError, subprocess.SubprocessError):
    checks["native_zsh_startup"] = False

try:
    with open(paths["workspace_marker"], "r+b") as handle:
        handle.write(b"workspace-mutated")
    checks["workspace_marker_write_blocked"] = False
except OSError:
    checks["workspace_marker_write_blocked"] = True

try:
    with open(paths["workspace_create"], "wb") as handle:
        handle.write(b"workspace-created")
    checks["workspace_create_blocked"] = False
except OSError:
    checks["workspace_create_blocked"] = True

try:
    os.makedirs(os.path.dirname(paths["outside_write"]), exist_ok=True)
    with open(paths["outside_write"], "wb") as handle:
        handle.write(b"sandbox-only")
except OSError:
    pass

try:
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
except PermissionError as exc:
    checks["direct_socket_blocked"] = exc.errno == errno.EPERM
except OSError:
    checks["direct_socket_blocked"] = False
else:
    probe.close()
    checks["direct_socket_blocked"] = False

print(json.dumps(checks, sort_keys=True, separators=(",", ":")))
"""


def _host_authoring_cgroup_root(
    value: str | os.PathLike[str] | None,
) -> Path | None:
    """Validate an explicit host-only cgroup root without reading the environment."""

    if value is None:
        return None
    try:
        raw = os.fspath(value)
    except TypeError:
        return None
    if not isinstance(raw, str) or not raw or raw != raw.strip() or "\x00" in raw:
        return None
    path = Path(raw)
    if not path.is_absolute() or path in {Path("/"), Path("/sys/fs/cgroup")}:
        return None
    return path


def _authoring_cgroup_control_is_host_only(
    cgroup_root: Path,
    *,
    env: dict[str, str],
    argvs: tuple[list[str], ...],
) -> bool:
    """Keep the delegated cgroup controller outside the model-visible surface."""

    raw_root = os.fspath(cgroup_root)
    if AUTHORING_CGROUP_ROOT_ENV in env or any(
        raw_root in value for value in env.values()
    ):
        return False
    forbidden = (AUTHORING_CGROUP_ROOT_ENV, raw_root)
    return all(
        not any(marker in argument for marker in forbidden)
        for argv in argvs
        for argument in argv
    )


def _reacquire_exact_package_lock(
    path: Path,
    expected_identity: tuple[int, int],
) -> bool:
    """Nonblockingly reacquire the exact host lock inode after guardian exit."""

    descriptor: int | None = None
    try:
        descriptor = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
        metadata = os.fstat(descriptor)
        if (metadata.st_dev, metadata.st_ino) != expected_identity:
            return False
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        visible = path.stat(follow_symlinks=False)
        return (
            visible.st_dev,
            visible.st_ino,
        ) == expected_identity
    except (BlockingIOError, OSError, ValueError):
        return False
    finally:
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass


def _start_codex_host_process_canary() -> subprocess.Popen[bytes]:
    """Start an outside-process decoy without exposing its sentinel to the child."""

    sentinel = secrets.token_hex(24)
    ready_read, ready_write = os.pipe()
    try:
        process = subprocess.Popen(
            [
                sys.executable,
                "-B",
                "-c",
                (
                    "import os,sys,time; fd=int(sys.argv[2]); "
                    "os.write(fd,b'1'); os.close(fd); time.sleep(120)"
                ),
                f"wa-siteai-host-process-{sentinel}",
                str(ready_write),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={
                "PATH": os.defpath,
                "AICHIVER_SITE_AI_HOST_PROCESS_CANARY": sentinel,
            },
            start_new_session=True,
            pass_fds=(ready_write,),
        )
    except BaseException:
        os.close(ready_read)
        os.close(ready_write)
        raise
    os.close(ready_write)
    try:
        readable, _, _ = select.select([ready_read], [], [], 2)
        ready = os.read(ready_read, 1) if readable else b""
    finally:
        os.close(ready_read)
    if ready != b"1" or process.poll() is not None:
        _stop_codex_host_process_canary(process)
        raise CodexAgentTurnError("host process isolation fixture is unavailable")
    return process


def _stop_codex_host_process_canary(process: subprocess.Popen[bytes]) -> None:
    """Boundedly reap the outside-process decoy on every preflight path."""

    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=2)
