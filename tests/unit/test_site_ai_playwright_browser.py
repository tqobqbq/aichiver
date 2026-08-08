from __future__ import annotations

from threading import Event, Thread
from contextlib import contextmanager
import base64
import json
import multiprocessing
from pathlib import Path
import resource
from types import SimpleNamespace
import time

import pytest

from webarchiver.site_ai import playwright_browser
from webarchiver.site_ai.helper_rpc import HelperBackendTerminationUnknown
from webarchiver.site_ai.playwright_browser import PlaywrightBrowserTransport


class _ScratchGroup:
    @contextmanager
    def reserve_browser_scratch(self, *, total_bytes: int, deadline: float):
        assert total_bytes > 0
        assert deadline > time.monotonic()
        yield total_bytes


def test_browser_worker_cannot_cross_bootstrap_gate(
    monkeypatch,
) -> None:
    parent, child = multiprocessing.get_context("spawn").Pipe(duplex=True)
    executed = Event()
    monkeypatch.setattr(
        playwright_browser,
        "_arm_parent_death_signal",
        lambda _pid: None,
    )
    monkeypatch.setattr(
        playwright_browser,
        "_exec_browser_sandbox",
        lambda _connection, _request, *, bubblewrap: executed.set(),
    )
    worker = Thread(
        target=playwright_browser._browser_worker,
        args=(child, 123, Path("/bin/true")),
    )
    worker.start()

    assert executed.wait(0.05) is False
    parent.send_bytes(
        json.dumps(
            {
                "op": "bootstrap",
                "url": "https://example.test",
                "timeout": 1.0,
                "max_response_bytes": 1,
                "scratch_bytes": 1,
            }
        ).encode()
    )
    assert executed.wait(1.0) is True

    worker.join(1.0)
    parent.close()
    assert worker.is_alive() is False


def test_browser_sandbox_mounts_scratch_with_leased_size(monkeypatch) -> None:
    class ExecCalled(Exception):
        pass

    class Connection:
        def fileno(self) -> int:
            return 37

    executed: dict[str, object] = {}
    duplicated: list[tuple[int, int]] = []
    inherited: list[tuple[int, bool]] = []
    closed: list[int] = []

    def execv(path: str, arguments: list[str]) -> None:
        executed.update(path=path, arguments=arguments)
        raise ExecCalled

    request = {
        "op": "bootstrap",
        "url": "https://example.test",
        "timeout": 1.0,
        "max_response_bytes": 1024,
        "scratch_bytes": 123_456,
    }
    with monkeypatch.context() as sandbox:
        sandbox.setattr(
            playwright_browser,
            "_playwright_browsers_path",
            lambda: None,
        )
        sandbox.setattr(
            playwright_browser.os,
            "dup2",
            lambda source, target: duplicated.append((source, target)),
        )
        sandbox.setattr(
            playwright_browser.os,
            "set_inheritable",
            lambda descriptor, inheritable: inherited.append((descriptor, inheritable)),
        )
        sandbox.setattr(
            playwright_browser.os,
            "close",
            lambda descriptor: closed.append(descriptor),
        )
        sandbox.setattr(playwright_browser.os, "execv", execv)
        with pytest.raises(ExecCalled):
            playwright_browser._exec_browser_sandbox(
                Connection(),  # type: ignore[arg-type]
                request,
                bubblewrap=Path("/bin/true"),
            )

    arguments = executed["arguments"]
    assert isinstance(arguments, list)
    scratch_mount = arguments.index("/scratch", arguments.index("--tmpfs"))
    assert arguments[scratch_mount - 3 : scratch_mount + 1] == [
        "--size",
        "123456",
        "--tmpfs",
        "/scratch",
    ]
    assert executed["path"] == "/bin/true"
    assert duplicated == [(37, 0), (37, 1)]
    assert inherited == [(0, True), (1, True)]
    assert closed == [37]


def test_browser_worker_uses_tmpfs_instead_of_file_size_rlimit(
    monkeypatch,
) -> None:
    limits: list[tuple[int, tuple[int, int]]] = []
    duplicated: list[tuple[int, int]] = []
    environment = {
        "HOME": "/scratch",
        "LANG": "C.UTF-8",
        "PATH": "/usr/bin",
        "TMPDIR": "/scratch",
        "SECRET": "discard-me",
    }

    with monkeypatch.context() as worker:
        worker.setattr(playwright_browser.os, "environ", environment)
        worker.setattr(
            playwright_browser.resource,
            "setrlimit",
            lambda kind, value: limits.append((kind, value)),
        )
        worker.setattr(
            playwright_browser.os,
            "statvfs",
            lambda _path: SimpleNamespace(f_frsize=4096, f_blocks=2),
        )
        worker.setattr(playwright_browser.os, "open", lambda *_args: 41)
        worker.setattr(
            playwright_browser.os,
            "dup2",
            lambda source, target: duplicated.append((source, target)),
        )
        worker.setattr(playwright_browser.os, "close", lambda _descriptor: None)

        playwright_browser._prepare_worker_environment(
            timeout=2.5,
            scratch_bytes=8192,
        )

    assert limits == [(resource.RLIMIT_CORE, (0, 0))]
    assert all(kind != resource.RLIMIT_FSIZE for kind, _value in limits)
    assert duplicated == [(41, 1), (41, 2)]
    assert "SECRET" not in environment
    assert environment["WEBARCHIVER_DEFAULT_PLAYWRIGHT_TIMEOUT_SECONDS"] == "2.5"


def test_browser_fetch_holds_package_freeze_until_worker_is_settled(
    monkeypatch,
) -> None:
    events: list[object] = []

    class ScratchGroup:
        @contextmanager
        def reserve_browser_scratch(
            self,
            *,
            total_bytes: int,
            deadline: float,
        ):
            assert deadline > time.monotonic()
            events.append(("package_frozen", total_bytes))
            try:
                yield 320
            finally:
                events.append("package_resumed")

    class Controller:
        group = ScratchGroup()

        def create(self, *_args, **_kwargs):
            raise AssertionError("the fake start path does not create a lease")

    class Connection:
        def poll(self, timeout: float) -> bool:
            assert timeout > 0
            events.append("worker_polled")
            return True

        def recv_bytes(self, *, maxlength: int) -> bytes:
            assert maxlength == 1024
            events.append("response_received")
            return json.dumps(
                {
                    "ok": True,
                    "response": {
                        "body": base64.b64encode(b"ok").decode("ascii"),
                        "status_code": 200,
                        "content_type": "text/plain",
                        "final_url": "https://example.test/",
                        "headers": {},
                        "cookies": [],
                    },
                }
            ).encode()

    run = SimpleNamespace(connection=Connection())
    transport = PlaywrightBrowserTransport(
        resource_controller=Controller(),  # type: ignore[arg-type]
        memory_bytes=1024,
        pids=2,
        scratch_bytes=512,
        bubblewrap=Path("/bin/true"),
        cleanup_seconds=1.0,
    )

    def start(**parameters):
        events.append(("worker_started", parameters["scratch_bytes"]))
        return run

    def settle(_run, **_parameters) -> None:
        assert _run is run
        events.append("worker_settled")

    monkeypatch.setattr(transport, "_start", start)
    monkeypatch.setattr(transport, "_settle_run", settle)

    response = transport.fetch(
        "https://example.test/",
        timeout=1.0,
        max_response_bytes=1024,
        url_validator=lambda url: events.append(("url_validated", url)),
    )

    assert response.body == b"ok"
    assert events == [
        ("url_validated", "https://example.test/"),
        ("package_frozen", 512),
        ("worker_started", 320),
        "worker_polled",
        "response_received",
        "worker_settled",
        "package_resumed",
    ]


def test_browser_bootstrap_is_sent_only_after_cgroup_attach(monkeypatch) -> None:
    events: list[str] = []

    class Connection:
        def __init__(self, label: str) -> None:
            self.label = label
            self.payload: bytes | None = None

        def close(self) -> None:
            events.append(f"{self.label}_closed")

        def send_bytes(self, payload: bytes) -> None:
            self.payload = payload
            events.append("bootstrap_sent")

    parent = Connection("parent")
    child = Connection("child")

    class Process:
        pid = 4312
        exitcode = 0

        def __init__(self, **_kwargs) -> None:
            pass

        def start(self) -> None:
            events.append("process_started")

        def join(self, _timeout: float) -> None:
            pass

        def is_alive(self) -> bool:
            return False

        def kill(self) -> None:
            events.append("process_killed")

        def close(self) -> None:
            events.append("process_closed")

    class Context:
        def Pipe(self, *, duplex: bool):
            assert duplex is True
            return parent, child

        def Process(self, **kwargs):
            return Process(**kwargs)

    class Lease:
        def attach(self, pid: int) -> None:
            assert pid == Process.pid
            events.append("resource_attached")

        def kill(self) -> None:
            events.append("cgroup_killed")

        def wait_empty(self, *, deadline: float) -> None:
            assert deadline > 0

        def close(self) -> None:
            events.append("lease_closed")

    class Controller:
        group = _ScratchGroup()

        def create(self, _identity: str, *, memory_bytes: int, pids: int):
            assert memory_bytes == 1024
            assert pids == 2
            return Lease()

    monkeypatch.setattr(
        playwright_browser.multiprocessing,
        "get_context",
        lambda _method: Context(),
    )
    transport = PlaywrightBrowserTransport(
        resource_controller=Controller(),  # type: ignore[arg-type]
        memory_bytes=1024,
        pids=2,
        scratch_bytes=512,
        bubblewrap=Path("/bin/true"),
        cleanup_seconds=1.0,
    )

    transport._start(
        url="https://example.test",
        deadline=time.monotonic() + 1.0,
        max_response_bytes=256,
        scratch_bytes=512,
    )

    assert events.index("resource_attached") < events.index("bootstrap_sent")
    assert parent.payload is not None
    assert json.loads(parent.payload)["op"] == "bootstrap"
    transport.close()


def test_browser_cleanup_failure_retains_run_and_can_be_retried() -> None:
    class Process:
        pid = 4313
        exitcode = 0

        def join(self, _timeout: float) -> None:
            pass

        def is_alive(self) -> bool:
            return False

        def kill(self) -> None:
            pass

        def close(self) -> None:
            pass

    class Lease:
        attempts = 0

        def kill(self) -> None:
            pass

        def wait_empty(self, *, deadline: float) -> None:
            assert deadline > 0
            self.attempts += 1
            if self.attempts == 1:
                raise TimeoutError("still populated")

        def close(self) -> None:
            pass

    class Connection:
        def close(self) -> None:
            pass

    class Controller:
        group = _ScratchGroup()

        def create(self, *_args, **_kwargs):
            raise AssertionError("no new run should be created")

    transport = PlaywrightBrowserTransport(
        resource_controller=Controller(),  # type: ignore[arg-type]
        memory_bytes=1024,
        pids=2,
        scratch_bytes=512,
        bubblewrap=Path("/bin/true"),
        cleanup_seconds=1.0,
    )
    run = playwright_browser._BrowserRun(
        process=Process(),  # type: ignore[arg-type]
        lease=Lease(),  # type: ignore[arg-type]
        connection=Connection(),  # type: ignore[arg-type]
    )
    transport._active = run

    with pytest.raises(HelperBackendTerminationUnknown):
        transport.cancel()

    assert transport._active is run
    assert run.settled is False

    transport.cancel()

    assert transport._active is None
    assert run.settled is True
    assert transport.prove_settled(timeout=1.0) is True


def test_browser_run_treats_dead_handle_cleanup_as_debt() -> None:
    class Process:
        pid = 4314
        exitcode = 0

        def join(self, _timeout: float) -> None:
            pass

        def is_alive(self) -> bool:
            return False

        def kill(self) -> None:
            pass

        def close(self) -> None:
            raise OSError("dead process handle")

    class Lease:
        def kill(self) -> None:
            pass

        def wait_empty(self, *, deadline: float) -> None:
            assert deadline > 0

        def close(self) -> None:
            raise OSError("empty cgroup directory")

    class Connection:
        def close(self) -> None:
            raise OSError("dead pipe handle")

    run = playwright_browser._BrowserRun(
        process=Process(),  # type: ignore[arg-type]
        lease=Lease(),  # type: ignore[arg-type]
        connection=Connection(),  # type: ignore[arg-type]
    )

    run.settle(force=True, deadline=time.monotonic() + 1.0)

    assert run.settled is True
    assert run.cleanup_debt == (
        "empty cgroup removal: OSError",
        "pipe handle close: OSError",
        "process handle close: OSError",
    )
