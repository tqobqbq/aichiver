"""Bounded Git execution primitives used by the repository facade."""

from __future__ import annotations

import os
import signal
import subprocess
import time

from .errors import PackageRepositoryError, PackageRepositoryTimeout
from .lock import current_repository_lock


class _RepositoryProcessMixin:
    """Git command execution with bounded output and process cleanup."""

    def _require_repository(self) -> None:
        if not self.path.is_dir() or self.path.is_symlink():
            raise PackageRepositoryError("package repository is not initialized")

    def _git(
        self,
        *arguments: str,
        input_bytes: bytes | None = None,
        check: bool = True,
        cwd: str | os.PathLike[str] | None = None,
        environment: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        return self._run(
            "git",
            f"--git-dir={self.path}",
            *arguments,
            input_bytes=input_bytes,
            check=check,
            cwd=cwd,
            environment=environment,
        )

    def _run_maintenance_process(
        self,
        arguments: tuple[str, ...],
        *,
        lock_descriptor: int,
    ) -> subprocess.CompletedProcess[bytes]:
        try:
            process = subprocess.Popen(
                list(arguments),
                cwd=self.layout.state_root,
                env=_git_environment(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
                pass_fds=(lock_descriptor,),
            )
        except OSError as exc:
            raise PackageRepositoryError(
                f"could not execute Git maintenance: {exc}"
            ) from exc
        try:
            stdout, stderr = process.communicate(timeout=self.git_timeout_seconds)
        except subprocess.TimeoutExpired as exc:
            self._terminate_process_group(process)
            raise PackageRepositoryTimeout(
                f"Git maintenance exceeded the {self.git_timeout_seconds:g}s deadline"
            ) from exc
        self._require_process_group_gone(process.pid)
        return subprocess.CompletedProcess(
            args=list(arguments),
            returncode=process.returncode,
            stdout=stdout,
            stderr=stderr,
        )

    def _terminate_process_group(self, process: subprocess.Popen[bytes]) -> None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        deadline = time.monotonic() + min(1.0, self.git_timeout_seconds)
        while process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            process.communicate(timeout=min(1.0, self.git_timeout_seconds))
        except subprocess.TimeoutExpired as exc:
            raise PackageRepositoryError(
                "Git maintenance process group could not be reaped"
            ) from exc
        self._require_process_group_gone(process.pid)

    def _require_process_group_gone(self, process_group: int) -> None:
        deadline = time.monotonic() + min(1.0, self.git_timeout_seconds)
        while True:
            try:
                os.killpg(process_group, 0)
            except ProcessLookupError:
                return
            except PermissionError as exc:
                raise PackageRepositoryError(
                    "Git maintenance process group cannot be verified"
                ) from exc
            if time.monotonic() >= deadline:
                raise PackageRepositoryError(
                    "Git maintenance process group is still alive"
                )
            time.sleep(0.01)

    def _run(
        self,
        *arguments: str,
        input_bytes: bytes | None = None,
        check: bool = True,
        cwd: str | os.PathLike[str] | None = None,
        environment: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        lock_descriptor = current_repository_lock(self.layout)
        try:
            process = subprocess.Popen(
                list(arguments),
                cwd=self.layout.state_root if cwd is None else cwd,
                env=_git_environment(environment),
                stdin=subprocess.PIPE if input_bytes is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
                pass_fds=(lock_descriptor,) if lock_descriptor is not None else (),
            )
        except OSError as exc:
            raise PackageRepositoryError(f"could not execute Git: {exc}") from exc
        try:
            stdout, stderr = process.communicate(
                input=input_bytes,
                timeout=self.git_timeout_seconds,
            )
        except subprocess.TimeoutExpired as exc:
            self._terminate_process_group(process)
            command = arguments[0] if arguments else "Git"
            raise PackageRepositoryTimeout(
                f"{command} exceeded the {self.git_timeout_seconds:g}s Git deadline"
            ) from exc
        self._require_process_group_gone(process.pid)
        result = subprocess.CompletedProcess(
            args=list(arguments),
            returncode=process.returncode,
            stdout=stdout,
            stderr=stderr,
        )
        if check and result.returncode != 0:
            raise PackageRepositoryError(_error_text(result))
        return result


def _git_environment(overrides: dict[str, str] | None = None) -> dict[str, str]:
    environment = os.environ.copy()
    for name in tuple(environment):
        # The repository is a local durability boundary, not a caller Git workspace.
        if name.startswith("GIT_"):
            environment.pop(name, None)
    environment.update(
        {
            "GIT_AUTHOR_NAME": "Aichiver Site-AI",
            "GIT_AUTHOR_EMAIL": "site-ai@aichiver.invalid",
            "GIT_COMMITTER_NAME": "Aichiver Site-AI",
            "GIT_COMMITTER_EMAIL": "site-ai@aichiver.invalid",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_COUNT": "0",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "LC_ALL": "C",
            "TZ": "UTC",
        }
    )
    if overrides:
        environment.update(overrides)
    return environment


def _single_line(payload: bytes, *, label: str) -> str:
    try:
        lines = payload.decode("ascii").strip().splitlines()
    except UnicodeDecodeError as exc:
        raise PackageRepositoryError(f"{label} output is not ASCII") from exc
    if len(lines) != 1 or not lines[0]:
        raise PackageRepositoryError(f"{label} output is invalid")
    return lines[0]


def _error_text(result: subprocess.CompletedProcess[bytes]) -> str:
    payload = result.stderr or result.stdout or b"unknown Git failure"
    return payload.decode("utf-8", errors="replace").strip()[:1000]
