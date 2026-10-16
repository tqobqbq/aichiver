from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import contextvars
from multiprocessing import Pipe
from pathlib import Path
from threading import Thread
from types import MappingProxyType

import pytest

from site_package_sdk import current, expose, http, learning
from site_package_sdk.learning import LearningLineageSnapshot
from site_package_sdk.rpc import (
    Call, RpcClient, bind_call, bind_client, decode, encode, error_message,
    raise_remote, receive, send,
)

from tests.helpers.sdk_host import sdk_call


@pytest.fixture(autouse=True)
def clear_client():
    bind_client(None)
    yield
    bind_client(None)


def _call(token: int = 7, **overrides) -> Call:
    fields = {"token": token, "package_id": 2, "scratch": Path("/tmp/run"),
              "resources": Path("/tmp/resources"), "deadline": None}
    return Call(**{**fields, **overrides})


def test_declaration_needs_no_client_but_call_does():
    fetch = expose("http.get")
    assert fetch.name == "http.get"
    with pytest.raises(RuntimeError, match="active package call"):
        fetch("https://example.com")


def test_one_message_round_trip_preserves_read_only_sdk_maps():
    value = ("ok", {"headers": MappingProxyType({"Content-Type": "text/html"})})
    result = decode(encode(value))
    assert result == value
    with pytest.raises(TypeError):
        result[1]["headers"]["changed"] = "no"


def test_module_functions_act_on_the_current_call_and_name_its_token():
    host, child = Pipe()
    client = RpcClient(child)
    bind_client(client)
    client.active = 7
    try:
        with bind_call(_call(deadline=12.0)):
            send(host, ("ok", "result"))
            assert http.get("https://example.com", timeout_seconds=3) == "result"
            assert receive(host) == (
                "service", "http.get", ("https://example.com",), {"timeout_seconds": 3}, 7,
            )
            assert current.package_id() == 2
            assert current.scratch() == Path("/tmp/run")
            assert current.resources() == Path("/tmp/resources")
            assert current.deadline() == 12.0
    finally:
        host.close()
        child.close()
    with pytest.raises(RuntimeError, match="active package call"):
        current.scratch()


def test_learning_lineage_is_read_once_per_call():
    lineage = LearningLineageSnapshot()
    with sdk_call({"learning.status_lineage": lambda: lineage}) as fake:
        assert learning.status_lineage() is lineage
        assert learning.status_lineage() is lineage
    assert fake.names() == ["learning.status_lineage"]
    with sdk_call({"learning.status_lineage": LearningLineageSnapshot}) as fake:
        assert learning.status_lineage() is not lineage
    assert fake.names() == ["learning.status_lineage"]


def test_admission_callback_can_make_nested_rpc_without_deadlock():
    host, child = Pipe()
    callback_batches = []
    failures = []

    def host_run():
        try:
            assert receive(host) == ("service", "packages.can_admit_url", ("https://example.com",), {}, 7)
            send(host, ("callback", ["https://example.com", "https://example.com/blocked"]))
            assert receive(host)[:2] == ("service", "url_blacklist.matches")
            send(host, ("ok", False))
            assert receive(host)[:2] == ("service", "url_blacklist.matches")
            send(host, ("ok", True))
            assert receive(host) == ("ok", [True, False])
            send(host, ("ok", "admitted"))
        except BaseException as failure:
            failures.append(failure)
        finally:
            host.close()

    matches = expose("url_blacklist.matches")

    def callback(urls):
        callback_batches.append(urls)
        return [not matches(url) for url in urls]

    thread = Thread(target=host_run, daemon=True)
    thread.start()
    client = RpcClient(child, callback=callback)
    client.active = 7
    bind_client(client)
    try:
        with bind_call(_call()):
            assert expose("packages.can_admit_url")("https://example.com") == "admitted"
    finally:
        child.close()
        thread.join(timeout=5)
    assert not thread.is_alive()
    assert not failures
    assert callback_batches == [["https://example.com", "https://example.com/blocked"]]


def test_threads_of_one_call_cannot_mix_requests_and_replies():
    host, child = Pipe()
    client = RpcClient(child)
    client.active = 7
    bind_client(client)

    def host_run():
        try:
            for _ in range(30):
                request = receive(host)
                send(host, ("ok", request[2][0] * 2))
        finally:
            host.close()

    thread = Thread(target=host_run, daemon=True)
    thread.start()
    double = expose("double")
    try:
        with bind_call(_call()):
            context = contextvars.copy_context()
            with ThreadPoolExecutor(max_workers=6) as executor:
                results = list(executor.map(
                    lambda value: context.copy().run(double, value), range(30),
                ))
        assert results == [value * 2 for value in range(30)]
    finally:
        child.close()
        thread.join(timeout=5)
    assert not thread.is_alive()


def test_requests_left_over_from_a_finished_call_fail_locally():
    host, child = Pipe()
    client = RpcClient(child)
    bind_client(client)
    try:
        with bind_call(_call(token=3)):
            client.active = 4
            with pytest.raises(RuntimeError, match="finished package call"):
                http.get("https://example.com")
            client.active = None
            with pytest.raises(RuntimeError, match="finished package call"):
                http.get("https://example.com")
        assert not host.poll(0)
    finally:
        host.close()
        child.close()


def test_remote_error_keeps_exception_type_and_traceback():
    try:
        raise LookupError("missing capture")
    except LookupError as failure:
        message = decode(encode(error_message(failure)))
    with pytest.raises(LookupError, match="missing capture") as raised:
        raise_remote(message)
    assert any("test_remote_error" in note for note in raised.value.__notes__)


def test_unserializable_exception_still_replies_with_diagnostic():
    class LocalError(Exception):
        pass

    host, child = Pipe()
    try:
        send(host, error_message(LocalError("failed")))
        with pytest.raises(RuntimeError, match="LocalError: failed"):
            raise_remote(receive(child))
    finally:
        host.close()
        child.close()


def test_package_exception_uses_an_importable_diagnostic():
    class PackageError(Exception):
        pass

    PackageError.__module__ = "_aichiver_package.router"
    message = decode(encode(error_message(PackageError("router failed"))))
    with pytest.raises(RuntimeError, match="PackageError: router failed") as raised:
        raise_remote(message)
    assert "_aichiver_package.router." in raised.value.__notes__[0]
    assert "PackageError: router failed" in raised.value.__notes__[0]
