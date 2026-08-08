from __future__ import annotations

import json
import os
import time
from urllib.request import Request as UrlRequest

import httpx
import pytest

from webarchiver.site_ai import http_worker
from webarchiver.site_ai.http_worker import CgroupHttpTransport
from webarchiver.site_ai.http_cookies import decode_cookie_jar, encode_cookie_jar
from webarchiver.site_ai.platform_helpers import FetchRequest


def test_http_worker_bootstrap_is_sent_only_after_cgroup_attach(monkeypatch) -> None:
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
        pid = 4313
        exitcode = 0

        def __init__(self, *, args, **_kwargs) -> None:
            assert args[1] == os.getpid()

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
        def create(self, _identity: str, *, memory_bytes: int, pids: int):
            assert memory_bytes == 1024
            assert pids == 2
            return Lease()

    monkeypatch.setattr(
        http_worker.multiprocessing,
        "get_context",
        lambda _method: Context(),
    )
    transport = CgroupHttpTransport(
        resource_controller=Controller(),  # type: ignore[arg-type]
        memory_bytes=1024,
        pids=2,
        rpc_bytes=4096,
        cleanup_seconds=1.0,
    )
    payload = http_worker._json_bytes(
        http_worker._request_wire(
            FetchRequest("https://example.test", "GET", b"", None, {}),
            timeout=1.0,
        )
    )

    transport._start(
        payload,
        deadline=time.monotonic() + 1.0,
        response_limit=2048,
    )

    assert events.index("resource_attached") < events.index("bootstrap_sent")
    assert parent.payload == payload
    assert json.loads(payload)["op"] == "fetch"
    transport.close()


def test_http_worker_request_uses_already_normalized_content_type() -> None:
    wire = http_worker._request_wire(
        FetchRequest(
            "https://example.test",
            "POST",
            b"payload",
            "application/octet-stream",
            {"Content-Type": "application/octet-stream"},
        ),
        timeout=1.0,
    )

    assert wire["headers"] == {"Content-Type": "application/octet-stream"}
    assert http_worker._decode_worker_request(
        http_worker._json_bytes(wire)
    )["body"] == b"payload"


def test_http_worker_proxy_stays_in_the_internal_request_envelope() -> None:
    proxy_url = "http://proxy-user:proxy-secret@proxy.invalid:8080"
    wire = http_worker._request_wire(
        FetchRequest("https://example.test", "GET", b"", None, {}),
        timeout=1.0,
        proxy_url=proxy_url,
    )

    decoded = http_worker._decode_worker_request(http_worker._json_bytes(wire))

    assert decoded["proxy_url"] == proxy_url
    assert "proxy-secret" not in repr(
        pytest.raises(
            ValueError,
            http_worker._request_wire,
            FetchRequest("https://example.test", "GET", b"", None, {}),
            timeout=1.0,
            proxy_url="not-a-proxy",
        ).value
    )


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_http_worker_protocol_rejects_non_finite_json(constant: str) -> None:
    with pytest.raises(http_worker.HttpWorkerProtocolError):
        http_worker._strict_json(constant.encode())


def _cookie(*, domain_specified: bool = False) -> dict[str, object]:
    return {
        "name": "session",
        "value": "token",
        "domain": ".example.test" if domain_specified else "example.test",
        "domain_specified": domain_specified,
        "domain_initial_dot": domain_specified,
        "path": "/",
        "path_specified": True,
        "secure": True,
        "discard": True,
        "http_only": True,
    }


def test_cookie_wire_preserves_host_only_scope() -> None:
    host_only = decode_cookie_jar([_cookie()])
    same_host = UrlRequest("https://example.test/path")
    subdomain = UrlRequest("https://sub.example.test/path")
    host_only.add_cookie_header(same_host)
    host_only.add_cookie_header(subdomain)

    assert same_host.get_header("Cookie") == "session=token"
    assert subdomain.get_header("Cookie") is None
    assert encode_cookie_jar(host_only)[0]["domain_specified"] is False


def test_worker_cookie_jar_applies_server_deletion() -> None:
    jar = decode_cookie_jar([_cookie()])

    def delete_cookie(request: httpx.Request) -> httpx.Response:
        assert request.headers["cookie"] == "session=token"
        return httpx.Response(
            200,
            headers={"set-cookie": "session=; Max-Age=0; Path=/; Secure"},
        )

    with httpx.Client(
        cookies=jar,
        transport=httpx.MockTransport(delete_cookie),
        trust_env=False,
    ) as client:
        client.get("https://example.test/path")
        assert encode_cookie_jar(client.cookies.jar) == ()


def test_http_run_retries_cleanup_after_an_unproved_attempt() -> None:
    class Process:
        pid = 4314
        exitcode = 0

        def is_alive(self):
            return False

        def join(self, _timeout):
            pass

        def kill(self):
            pass

        def close(self):
            pass

    class Lease:
        attempts = 0

        def kill(self):
            pass

        def wait_empty(self, *, deadline):
            assert deadline > 0
            self.attempts += 1
            if self.attempts == 1:
                raise TimeoutError("not empty yet")

        def close(self):
            pass

    class Connection:
        def close(self):
            pass

    run = http_worker._HttpRun(
        process=Process(),  # type: ignore[arg-type]
        lease=Lease(),  # type: ignore[arg-type]
        connection=Connection(),  # type: ignore[arg-type]
    )

    with pytest.raises(Exception, match="cleanup could not be proved"):
        run.settle(force=True, deadline=time.monotonic() + 1.0)
    assert run.settled is False

    run.settle(force=True, deadline=time.monotonic() + 1.0)
    assert run.settled is True


def test_http_run_treats_dead_handle_cleanup_as_debt() -> None:
    class Process:
        pid = 4315
        exitcode = 0

        def is_alive(self):
            return False

        def join(self, _timeout):
            pass

        def kill(self):
            pass

        def close(self):
            raise OSError("dead process handle")

    class Lease:
        def kill(self):
            pass

        def wait_empty(self, *, deadline):
            assert deadline > 0

        def close(self):
            raise OSError("empty cgroup directory")

    class Connection:
        def close(self):
            raise OSError("dead pipe handle")

    run = http_worker._HttpRun(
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
