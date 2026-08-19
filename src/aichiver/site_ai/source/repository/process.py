"""Bounded Git execution primitives used by the repository facade."""

from __future__ import annotations

import os
import selectors
import signal
import subprocess
import time

from aichiver.site_ai.package.tree import PackageTreeLimitExceeded

from .errors import PackageRepositoryError, PackageRepositoryTimeout
from .lock import current_repository_lock

_GIT_READ_CHUNK_BYTES = 64 * 1024
_GIT_STDERR_LIMIT_BYTES = 64 * 1024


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
    ) -> subprocess.CompletedProcess[bytes]:
        return self._run(
            "git",
            f"--git-dir={self.path}",
            *arguments,
            input_bytes=input_bytes,
            check=check,
        )

    def _git_bounded_stdout(
        self,
        *arguments: str,
        max_stdout_bytes: int,
        tree_limit_on_stdout: bool,
    ) -> subprocess.CompletedProcess[bytes]:
        return self._run_bounded_stdout(
            "git",
            f"--git-dir={self.path}",
            *arguments,
            max_stdout_bytes=max_stdout_bytes,
            tree_limit_on_stdout=tree_limit_on_stdout,
        )

    def _run_bounded_stdout(
        self,
        *arguments: str,
        max_stdout_bytes: int,
        tree_limit_on_stdout: bool,
    ) -> subprocess.CompletedProcess[bytes]:
        lock_descriptor = current_repository_lock(self.layout)
        try:
            process = subprocess.Popen(
                list(arguments),
                cwd=self.layout.state_root,
                env=_git_environment(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
                pass_fds=(lock_descriptor,) if lock_descriptor is not None else (),
            )
        except OSError as exc:
            raise PackageRepositoryError(f"could not execute Git: {exc}") from exc

        assert process.stdout is not None
        assert process.stderr is not None
        selector = selectors.DefaultSelector()
        stdout = bytearray()
        stderr = bytearray()
        try:
            selector.register(process.stdout, selectors.EVENT_READ, "stdout")
            selector.register(process.stderr, selectors.EVENT_READ, "stderr")
            deadline = time.monotonic() + self.git_timeout_seconds
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise self._git_timeout(arguments)
                ready = selector.select(remaining)
                if not ready:
                    continue
                for key, _events in ready:
                    if key.data == "stdout":
                        target = stdout
                        limit = max_stdout_bytes
                    else:
                        target = stderr
                        limit = _GIT_STDERR_LIMIT_BYTES
                    room = limit - len(target)
                    try:
                        chunk = os.read(
                            key.fd,
                            min(_GIT_READ_CHUNK_BYTES, room + 1),
                        )
                    except BlockingIOError:
                        continue
                    except OSError as exc:
                        raise PackageRepositoryError(
                            "Git package output could not be read"
                        ) from exc
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    target.extend(chunk)
                    if len(target) <= limit:
                        continue
                    if key.data == "stdout" and tree_limit_on_stdout:
                        raise PackageTreeLimitExceeded()
                    if key.data == "stdout":
                        raise PackageRepositoryError(
                            "Git package blob size is inconsistent"
                        )
                    raise PackageRepositoryError(
                        "Git package diagnostics exceed the read limit"
                    )

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise self._git_timeout(arguments)
            try:
                returncode = process.wait(timeout=remaining)
            except subprocess.TimeoutExpired as exc:
                raise self._git_timeout(arguments) from exc
        except BaseException:
            self._terminate_bounded_git_process(process)
            raise
        finally:
            selector.close()
            process.stdout.close()
            process.stderr.close()

        result = subprocess.CompletedProcess(
            args=list(arguments),
            returncode=returncode,
            stdout=bytes(stdout),
            stderr=bytes(stderr),
        )
        if result.returncode != 0:
            raise PackageRepositoryError(_error_text(result))
        return result

    def _git_timeout(self, arguments: tuple[str, ...]) -> PackageRepositoryTimeout:
        command = arguments[0] if arguments else "Git"
        return PackageRepositoryTimeout(
            f"{command} exceeded the {self.git_timeout_seconds:g}s Git deadline"
        )

    def _terminate_bounded_git_process(
        self,
        process: subprocess.Popen[bytes],
    ) -> None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except OSError as exc:
            raise PackageRepositoryError(
                "bounded Git process could not be terminated"
            ) from exc
        try:
            process.wait(timeout=min(1.0, self.git_timeout_seconds))
        except subprocess.TimeoutExpired as exc:
            raise PackageRepositoryError(
                "bounded Git process could not be reaped"
            ) from exc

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
    ) -> subprocess.CompletedProcess[bytes]:
        lock_descriptor = current_repository_lock(self.layout)
        try:
            result = subprocess.run(
                list(arguments),
                cwd=self.layout.state_root,
                env=_git_environment(),
                input=input_bytes,
                capture_output=True,
                check=False,
                timeout=self.git_timeout_seconds,
                pass_fds=(lock_descriptor,) if lock_descriptor is not None else (),
            )
        except subprocess.TimeoutExpired as exc:
            command = arguments[0] if arguments else "Git"
            raise PackageRepositoryTimeout(
                f"{command} exceeded the {self.git_timeout_seconds:g}s Git deadline"
            ) from exc
        except OSError as exc:
            raise PackageRepositoryError(f"could not execute Git: {exc}") from exc
        if check and result.returncode != 0:
            raise PackageRepositoryError(_error_text(result))
        return result


def _git_environment() -> dict[str, str]:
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
