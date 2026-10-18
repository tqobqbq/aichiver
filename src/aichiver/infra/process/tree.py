"""Bounded subprocess trees with streamed output and cooperative cancellation."""

from __future__ import annotations

import math
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from pathlib import Path

from aichiver.infra.process.resources import (
    AuthoringProcessResourceError,
    AuthoringProcessResources,
    cleanup_deadline,
)


class CliRuntimeConfigError(ValueError):
    """An authoring command cannot run under the configured host policy."""


class AuthoringProcessCancelled(RuntimeError):
    """The caller cancelled a command and its process tree has been reaped."""


def run_process_tree(
    argv: list[str],
    *,
    input: str,
    timeout: float | None,
    env: Mapping[str, str],
    cwd: str | None = None,
    stdout_line_observer: Callable[[str], None] | None = None,
    package_id: int | None = None,
    authoring_cgroup_root: str | Path | None = None,
    cancel_event: threading.Event | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run and reap a command; an observer owns stdout instead of retaining it.

    Every line is delivered, including the final unterminated line and lines
    drained after an observer error. The first error stops the process tree and
    is raised only after its pipes have been drained.
    """
    if package_id is not None and authoring_cgroup_root is None:
        raise CliRuntimeConfigError("package authoring requires cgroup containment")
    if timeout is not None and (isinstance(timeout, bool) or not math.isfinite(timeout) or timeout < 0):
        raise ValueError("authoring timeout must be finite and nonnegative")
    if cancel_event is not None and cancel_event.is_set():
        raise AuthoringProcessCancelled("authoring command was cancelled")
    resources = (
        AuthoringProcessResources.create(authoring_cgroup_root, package_id=package_id)
        if authoring_cgroup_root is not None else None
    )
    launch = argv
    if resources is not None:
        launch = [
            sys.executable, "-I", "-S", "-B",
            str(Path(__file__).with_name("exec_in_cgroup.py")),
            str(resources.path), str(os.getpid()), *argv,
        ]
    proc: subprocess.Popen[str] | None = None
    try:
        proc = subprocess.Popen(
            launch, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", env=dict(env), cwd=cwd,
            start_new_session=True, close_fds=True,
        )
        return _communicate(
            proc, resources=resources, argv=argv, input=input, timeout=timeout,
            observer=stdout_line_observer, cancel_event=cancel_event,
        )
    finally:
        if proc is None and resources is not None:
            resources.settle(deadline=cleanup_deadline())


def _communicate(
    proc: subprocess.Popen[str],
    *,
    resources: AuthoringProcessResources | None,
    argv: list[str],
    input: str,
    timeout: float | None,
    observer: Callable[[str], None] | None,
    cancel_event: threading.Event | None,
) -> subprocess.CompletedProcess[str]:
    stdout: list[str] | None = [] if observer is None else None
    stderr: list[str] = []
    failures: list[BaseException] = []

    def drain(stream, chunks: list[str] | None, callback=None) -> None:
        try:
            with stream:
                for line in stream:
                    if chunks is not None:
                        chunks.append(line)
                    if callback is not None:
                        try:
                            callback(line)
                        except BaseException as exc:
                            if not failures:
                                failures.append(exc)
        except BaseException as exc:
            failures.append(exc)

    def feed() -> None:
        try:
            with proc.stdin:
                proc.stdin.write(input)
        except BrokenPipeError:
            pass
        except BaseException as exc:
            failures.append(exc)

    threads = [
        threading.Thread(target=drain, args=(proc.stdout, stdout, observer), daemon=True),
        threading.Thread(target=drain, args=(proc.stderr, stderr), daemon=True),
        threading.Thread(target=feed, daemon=True),
    ]
    deadline = time.monotonic() + timeout if timeout is not None else None
    timed_out = False
    cancelled = False
    try:
        for thread in threads:
            thread.start()
        while proc.poll() is None and not failures:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break
            if deadline is not None and time.monotonic() >= deadline:
                timed_out = True
                break
            try:
                proc.wait(timeout=0.05)
            except subprocess.TimeoutExpired:
                pass
    except BaseException as exc:
        failures.append(exc)
    finally:
        # A detached descendant may keep a pipe open after the direct child
        # exits. Kill the cgroup before waiting for the reader threads.
        try:
            _terminate_and_reap(proc, resources)
        finally:
            for thread in threads:
                if thread.ident is not None:
                    thread.join(timeout=2)
    if any(thread.is_alive() for thread in threads):
        raise AuthoringProcessResourceError("authoring output pipes remained open after cleanup")
    output, errors = "".join(stdout or ()), "".join(stderr)
    if cancelled or cancel_event is not None and cancel_event.is_set():
        error = AuthoringProcessCancelled("authoring command was cancelled")
        error.output = output
        error.stderr = errors
        raise error
    if timed_out:
        raise subprocess.TimeoutExpired(argv, timeout, output=output, stderr=errors)
    if failures:
        error = failures[0]
        setattr(error, "output", output)
        setattr(error, "stderr", errors)
        raise error
    return subprocess.CompletedProcess(argv, proc.returncode, output, errors)


def _terminate_and_reap(
    proc: subprocess.Popen[str], resources: AuthoringProcessResources | None
) -> None:
    # Also kill the process group in case cancellation arrived before the
    # small launcher joined its cgroup.
    with suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGKILL)
    try:
        if resources is not None:
            resources.settle(deadline=cleanup_deadline())
    finally:
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired as exc:
            raise AuthoringProcessResourceError("authoring command could not be reaped") from exc
