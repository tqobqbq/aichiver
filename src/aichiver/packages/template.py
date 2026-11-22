"""A warm, single-threaded template process that forks package Cells.

The template starts as a fresh interpreter, imports the runtime and SDK once and
freezes those objects out of garbage collection, so every forked Cell shares the
same pages. It never runs package code: each request forks one Cell and returns
that process's pidfd to the host.
"""

from __future__ import annotations

import gc
import importlib
import json
import os
import pickle
import select
import socket
import subprocess
import sys
import threading

# Imported once in the template; Cells share these pages copy-on-write.
PRELOAD = (
    "aichiver.packages.cell",
    "site_package_sdk.site",
    "site_package_sdk.pipelines.process_url",
    "site_package_sdk.template_tree",
)
_REAP_SECONDS = 0.05
_MAX_REQUEST_BYTES = 1 << 20


class TemplateProcess:
    """Host handle that forks Cells from one lazily started template."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._process: subprocess.Popen | None = None
        self._control: socket.socket | None = None

    def fork(self, payload: object, connection: int) -> tuple[int, int, int]:
        """Return pid, pidfd and a pipe carrying the parent's waitpid result."""
        request = pickle.dumps(payload, protocol=pickle.HIGHEST_PROTOCOL)
        with self._lock:
            control = self._ensure()
            try:
                socket.send_fds(control, [request], [connection])
                reply, fds, _flags, _address = socket.recv_fds(control, 64, 2)
                if not fds:
                    raise EOFError("the template process exited before forking")
            except (OSError, EOFError):
                # The next fork starts a new template; running Cells are
                # independent processes and keep their own pidfds.
                self._stop()
                raise
            return int(reply), fds[0], fds[1]

    def close(self) -> None:
        with self._lock:
            self._stop()

    def _ensure(self) -> socket.socket:
        if self._control is None:
            host, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            try:
                self._process = subprocess.Popen(
                    [sys.executable, "-c",
                     f"from aichiver.packages.template import serve; serve({child.fileno()})"],
                    pass_fds=[child.fileno()],
                    stdin=subprocess.DEVNULL,
                    cwd="/",
                    env={**os.environ, "PYTHONPATH": os.pathsep.join(
                        os.path.abspath(path) for path in sys.path if path
                    )},
                )
            except BaseException:
                host.close()
                raise
            finally:
                child.close()
            self._control = host
        return self._control

    def _stop(self) -> None:
        control, process = self._control, self._process
        self._control = self._process = None
        if control is not None:
            control.close()
        if process is not None:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def serve(control_fd: int) -> None:
    """Template main: preload, freeze, then fork one Cell per request."""

    for name in PRELOAD:
        importlib.import_module(name)
    from aichiver.packages.cell import cell_main

    gc.collect()
    gc.freeze()
    control = socket.socket(fileno=control_fd)
    exits: dict[int, int] = {}
    while True:
        ready, _, _ = select.select([control], [], [], _REAP_SECONDS)
        _reap(exits)
        if not ready:
            continue
        try:
            request, fds, _flags, _address = socket.recv_fds(control, _MAX_REQUEST_BYTES, 1)
        except OSError:
            return
        if not request:
            return
        exit_read, exit_write = os.pipe2(os.O_CLOEXEC)
        pid = os.fork()
        if pid == 0:
            control.close()
            os.close(exit_read)
            os.close(exit_write)
            for descriptor in exits.values():
                os.close(descriptor)
            try:
                cell_main(fds[0], *pickle.loads(request))
            finally:
                os._exit(0)
        os.close(fds[0])
        exits[pid] = exit_write
        # Opened before any reaping, so the pidfd always names this child.
        pidfd = os.pidfd_open(pid)
        try:
            socket.send_fds(control, [str(pid).encode("ascii")], [pidfd, exit_read])
        finally:
            os.close(pidfd)
            os.close(exit_read)


def _reap(exits: dict[int, int]) -> None:
    while True:
        try:
            pid, status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid == 0:
            return
        descriptor = exits.pop(pid, None)
        if descriptor is not None:
            try:
                os.write(descriptor, json.dumps({
                    "exit_code": os.WEXITSTATUS(status) if os.WIFEXITED(status) else None,
                    "signal": os.WTERMSIG(status) if os.WIFSIGNALED(status) else None,
                    "core_dumped": os.WCOREDUMP(status),
                }).encode())
            except BrokenPipeError:
                pass
            finally:
                os.close(descriptor)


__all__ = ["PRELOAD", "TemplateProcess", "serve"]
