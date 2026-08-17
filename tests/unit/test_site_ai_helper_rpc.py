from __future__ import annotations

import inspect
import json
from pathlib import Path
import socket
import struct
from threading import Event, Thread
import time

import pytest

from webarchiver.capture_identity import capture_finished_at, capture_id_seed
from webarchiver.site_ai import invocation_child
from webarchiver.site_ai.db_broker import BackendTerminationUnknown
from webarchiver.site_ai.helper_rpc import (
    HelperBackendProof,
    HelperBackendTerminationUnknown,
    HelperCallError,
    InvocationHelperBroker,
    InvocationRpcBudget,
    PlanInvocationBudget,
    _successful_network_result,
)
from webarchiver.site_ai.package_execution import build_production_package_execution
from webarchiver.site_ai.platform_helpers import (
    FetchResult,
    ProductionHelperBackend,
)


class _Fence:
    def __init__(self) -> None:
        self.active = True
        self.assertions = 0
        self.quarantined: list[BaseException | None] = []

    def assert_active(self) -> None:
        self.assertions += 1
        if not self.active:
            raise RuntimeError("execution fence is inactive")

    def quarantine(self, cause: BaseException | None = None) -> None:
        self.active = False
        self.quarantined.append(cause)


class _Backend:
    backend_id = "helper-backend-1"

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object], float, int]] = []
        self.sealed = False
        self.cancelled = False
        self.closed = False

    def invoke(
        self,
        method: str,
        parameters: dict[str, object],
        *,
        timeout: float,
        max_response_bytes: int,
    ) -> object:
        self.calls.append((method, dict(parameters), timeout, max_response_bytes))
        if method in {"http.get", "http.post", "browser.fetch"}:
            return {
                "body": b"response",
                "status_code": 200,
                "content_type": "text/plain",
                "final_url": str(parameters["url"]),
                "headers": {"content-type": "text/plain"},
                "cookies": [{"name": "session", "value": "public"}],
            }
        if method == "submit_url":
            return 101
        if method == "store_artifact":
            return 202
        if method == "archive_capture":
            return {
                "capture_kind": str(parameters["method"]).lower(),
                "capture_id": 303,
                "artifact_id": 202,
                "http_status": 200,
            }
        raise HelperCallError("unknown_method", "unknown helper method")

    def close_ingress(self) -> None:
        self.sealed = True

    def cancel(self) -> None:
        self.cancelled = True

    def prove_settled(self, *, timeout: float) -> HelperBackendProof:
        assert timeout >= 0
        return HelperBackendProof(self.backend_id, True)

    def close(self) -> None:
        self.closed = True


_FRAME_HEADER = struct.Struct("!Q")


def _read_frame(channel: socket.socket) -> object:
    header = invocation_child._recv_exact(channel, _FRAME_HEADER.size)
    (size,) = _FRAME_HEADER.unpack(header)
    return json.loads(invocation_child._recv_exact(channel, size))


def _write_frame(channel: socket.socket, value: object) -> None:
    payload = json.dumps(value, separators=(",", ":")).encode()
    channel.sendall(_FRAME_HEADER.pack(len(payload)) + payload)


def _forged_helper(
    tmp_path: Path,
    response: dict[str, object],
) -> tuple[invocation_child.HelperClient, Thread]:
    path = tmp_path / "forged.sock"
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(path))
    listener.listen(1)

    def serve() -> None:
        try:
            channel, _address = listener.accept()
            with channel:
                assert isinstance(_read_frame(channel), dict)
                _write_frame(channel, {"ok": True, "version": 1})
                assert isinstance(_read_frame(channel), dict)
                _write_frame(channel, response)
        finally:
            listener.close()

    thread = Thread(target=serve)
    thread.start()
    helper = invocation_child.HelperClient(
        str(path),
        "forged-token",
        invocation_child._RpcBudget(10_000),
    )
    return helper, thread


def _connected_helper(
    tmp_path: Path,
    backend: _Backend,
    *,
    rpc_bytes: int = 100_000,
    plan_budget: PlanInvocationBudget | None = None,
    on_plan_budget_exhausted=None,
) -> tuple[InvocationHelperBroker, invocation_child.HelperClient]:
    if plan_budget is not None and on_plan_budget_exhausted is None:
        on_plan_budget_exhausted = lambda: None
    broker = InvocationHelperBroker(
        backend,
        deadline=time.monotonic() + 5.0,
        budget=InvocationRpcBudget(rpc_bytes),
        plan_budget=plan_budget,
        on_plan_budget_exhausted=on_plan_budget_exhausted,
    )
    endpoint = broker.listen(tmp_path / "helper")
    client = invocation_child.HelperClient(
        str(endpoint.socket_path),
        endpoint.token,
        invocation_child._RpcBudget(rpc_bytes),
    )
    return broker, client


@pytest.mark.parametrize(
    ("method", "parameters"),
    (
        ("http.get", {"url": "https://example.test/get"}),
        (
            "http.post",
            {"url": "https://example.test/post", "body": b"request"},
        ),
        ("browser.fetch", {"url": "https://example.test/browser"}),
        (
            "archive_capture",
            {
                "url": "https://example.test/archive",
                "method": "GET",
                "body": None,
                "content_type": None,
                "headers": None,
                "timeout": None,
            },
        ),
    ),
)
def test_plan_budget_allows_nth_network_attempt_and_rejects_n_plus_one(
    tmp_path: Path,
    method: str,
    parameters: dict[str, object],
) -> None:
    backend = _Backend()
    budget = PlanInvocationBudget(max_fetches=1, max_seconds=5.0)
    broker, helper = _connected_helper(tmp_path, backend, plan_budget=budget)

    helper.call(method, parameters)
    with pytest.raises(RuntimeError, match="plan_budget_exhausted"):
        helper.call(method, parameters)

    assert budget.fetches == 1
    assert budget.exhausted_reason == "max_fetches"
    assert [call[0] for call in backend.calls] == [method]
    helper.close()
    proof = broker.prove_settled(timeout=1.0)
    assert proof.committable is False
    assert proof.clean_budget_terminal is True


def test_plan_budget_charges_failed_network_attempt_but_not_nonnetwork_helper(
    tmp_path: Path,
) -> None:
    class FailingBackend(_Backend):
        def invoke(self, method, parameters, *, timeout, max_response_bytes):
            if method == "http.get":
                self.calls.append(
                    (method, dict(parameters), timeout, max_response_bytes)
                )
                raise HelperCallError("http_failed", "HTTP helper failed")
            return super().invoke(
                method,
                parameters,
                timeout=timeout,
                max_response_bytes=max_response_bytes,
            )

    backend = FailingBackend()
    budget = PlanInvocationBudget(max_fetches=1, max_seconds=5.0)
    broker, helper = _connected_helper(tmp_path, backend, plan_budget=budget)

    assert helper.call("submit_url", {"url": "https://example.test/item"}) == 101
    with pytest.raises(RuntimeError, match="http_failed"):
        helper.call("http.get", {"url": "https://example.test/failed"})
    with pytest.raises(RuntimeError, match="plan_budget_exhausted"):
        helper.call("http.get", {"url": "https://example.test/not-started"})

    assert budget.fetches == 1
    assert [call[0] for call in backend.calls] == ["submit_url", "http.get"]
    helper.close()
    assert broker.prove_settled(timeout=1.0).clean_budget_terminal is True


def test_plan_elapsed_budget_rejects_before_backend_side_effect(
    tmp_path: Path,
) -> None:
    now = [10.0]
    budget = PlanInvocationBudget(
        max_fetches=10,
        max_seconds=2.0,
        clock=lambda: now[0],
    )
    backend = _Backend()
    broker, helper = _connected_helper(tmp_path, backend, plan_budget=budget)
    now[0] = 12.0

    with pytest.raises(RuntimeError, match="plan_budget_exhausted"):
        helper.call("submit_url", {"url": "https://example.test/not-started"})

    assert backend.calls == []
    assert budget.exhausted_reason == "max_seconds"
    helper.close()
    assert broker.prove_settled(timeout=1.0).clean_budget_terminal is True


def test_plan_budget_terminal_fences_db_before_candidate_observes_error(
    tmp_path: Path,
) -> None:
    class CandidateDbIngress:
        open = True
        writes: list[str] = []

        def seal(self) -> None:
            self.open = False

        def write(self, value: str) -> None:
            if not self.open:
                raise RuntimeError("ctx.db ingress is sealed")
            self.writes.append(value)

    ingress = CandidateDbIngress()
    backend = _Backend()
    budget = PlanInvocationBudget(max_fetches=1, max_seconds=5.0)
    broker, helper = _connected_helper(
        tmp_path,
        backend,
        plan_budget=budget,
        on_plan_budget_exhausted=ingress.seal,
    )

    helper.call("http.get", {"url": "https://example.test/first"})
    ingress.write("before-terminal")
    with pytest.raises(RuntimeError, match="plan_budget_exhausted"):
        helper.call("http.get", {"url": "https://example.test/rejected"})

    assert ingress.open is False
    with pytest.raises(RuntimeError, match="ingress is sealed"):
        ingress.write("after-terminal")
    assert ingress.writes == ["before-terminal"]
    assert [call[0] for call in backend.calls] == ["http.get"]
    helper.close()
    assert broker.prove_settled(timeout=1.0).clean_budget_terminal is True


def test_plan_budget_terminal_fence_failure_is_not_committable(
    tmp_path: Path,
) -> None:
    def fail_closed() -> None:
        raise RuntimeError("DB ingress seal failed")

    backend = _Backend()
    budget = PlanInvocationBudget(max_fetches=1, max_seconds=5.0)
    broker, helper = _connected_helper(
        tmp_path,
        backend,
        plan_budget=budget,
        on_plan_budget_exhausted=fail_closed,
    )

    helper.call("http.get", {"url": "https://example.test/first"})
    with pytest.raises(RuntimeError, match="platform_helper_failed"):
        helper.call("http.get", {"url": "https://example.test/rejected"})

    helper.close()
    proof = broker.prove_settled(timeout=1.0)
    assert proof.clean_budget_terminal is False
    assert proof.committable is False


def test_child_context_exposes_all_helpers_over_one_strict_rpc_endpoint(
    tmp_path: Path,
) -> None:
    backend = _Backend()
    broker, helper = _connected_helper(tmp_path, backend)
    ctx = invocation_child.InvocationContext(object(), helper)  # type: ignore[arg-type]

    get = ctx.http.get("https://example.test/a", headers={"accept": "text/plain"})
    post = ctx.http.post(
        "https://example.test/b",
        body=b"payload",
        content_type="application/octet-stream",
    )
    browser = ctx.browser.fetch("https://example.test/app")
    submitted = ctx.submit_url("https://example.test/discovered")
    artifact = ctx.store_artifact(b"exact bytes", "application/octet-stream")
    capture = ctx.archive_capture(
        "https://example.test/archive",
        method="GET",
        headers={"Referer": "https://example.test/"},
        timeout=0.75,
    )

    assert get.body == post.body == browser.body == b"response"
    assert get.status_code == 200
    assert get.cookies == ({"name": "session", "value": "public"},)
    assert submitted == 101
    assert artifact == 202
    assert capture == {
        "capture_kind": "get",
        "capture_id": 303,
        "artifact_id": 202,
        "http_status": 200,
    }
    assert broker.network_urls == (
        "https://example.test/a",
        "https://example.test/b",
        "https://example.test/app",
        "https://example.test/archive",
    )
    broker.reset_network_urls()
    assert broker.network_urls == ()
    assert [call[0] for call in backend.calls] == [
        "http.get",
        "http.post",
        "browser.fetch",
        "submit_url",
        "store_artifact",
        "archive_capture",
    ]
    assert backend.calls[1][1]["body"] == b"payload"
    assert backend.calls[4][1]["data"] == b"exact bytes"
    assert backend.calls[5][1]["headers"] == {"Referer": "https://example.test/"}
    assert backend.calls[5][1]["timeout"] == 0.75
    assert all(call[2] > 0 and call[3] > 0 for call in backend.calls)

    helper.close()
    broker.seal()
    proof = broker.prove_settled(timeout=1.0)
    assert proof.settled is True
    assert proof.committable is True
    assert proof.backend_id == backend.backend_id
    broker.close()
    assert backend.closed is True


def test_target_observer_accepts_only_successful_http_statuses() -> None:
    assert _successful_network_result("https://example.test/", {"status_code": 200})
    assert _successful_network_result("https://example.test/", {"http_status": 299})
    assert not _successful_network_result("https://example.test/", {"status_code": 300})
    assert not _successful_network_result("https://example.test/", {"status_code": 404})
    assert _successful_network_result("https://example.test/", {"http_status": 200})


def test_host_command_slice_rejects_second_network_attempt_before_backend(
    tmp_path: Path,
) -> None:
    backend = _Backend()
    broker, helper = _connected_helper(tmp_path, backend)
    phase = "registered_plan_probe_initial_1"
    broker.set_diagnostic_phase(phase)
    broker.begin_host_command_slice(
        phase=phase,
        deadline=time.monotonic() + 1.0,
        max_network_attempts=1,
    )

    helper.call("http.get", {"url": "https://example.test/one"})
    with pytest.raises(RuntimeError, match="command_slice_attempt_limit"):
        helper.call("http.get", {"url": "https://example.test/two"})

    evidence = broker.finish_host_command_slice(phase=phase)
    assert evidence.attempted_network_calls == 2
    assert evidence.successful_network_calls == 1
    assert evidence.network_urls == ("https://example.test/one",)
    assert [call[1]["url"] for call in backend.calls] == ["https://example.test/one"]
    helper.close()
    assert broker.prove_settled(timeout=1.0).committable is True


def test_host_command_slice_bounds_backend_timeout_and_finish_deadline(
    tmp_path: Path,
) -> None:
    backend = _Backend()
    broker, helper = _connected_helper(tmp_path, backend)
    phase = "registered_plan_probe_initial_1"
    broker.set_diagnostic_phase(phase)
    deadline = time.monotonic() + 0.5
    broker.begin_host_command_slice(
        phase=phase,
        deadline=deadline,
        max_network_attempts=1,
    )

    helper.call("http.get", {"url": "https://example.test/one"})

    evidence = broker.finish_host_command_slice(phase=phase)
    assert evidence.attempted_network_calls == 1
    assert 0 < backend.calls[0][2] <= 0.5
    helper.close()
    assert broker.prove_settled(timeout=1.0).committable is True


def test_host_command_slice_rejects_expired_finish(tmp_path: Path) -> None:
    backend = _Backend()
    broker, helper = _connected_helper(tmp_path, backend)
    phase = "registered_plan_probe_initial_1"
    broker.set_diagnostic_phase(phase)
    broker.begin_host_command_slice(
        phase=phase,
        deadline=time.monotonic() + 0.02,
        max_network_attempts=1,
    )
    helper.call("http.get", {"url": "https://example.test/one"})
    time.sleep(0.03)

    with pytest.raises(HelperCallError, match="expired"):
        broker.finish_host_command_slice(phase=phase)

    helper.close()
    assert broker.prove_settled(timeout=1.0).committable is True


def test_helper_diagnostic_trace_is_bounded_hashed_and_host_only(
    tmp_path: Path,
) -> None:
    class TraceBackend(_Backend):
        def diagnostic_route_id(self, method: str) -> str | None:
            return "pool:auto" if method.startswith("http.") else None

        def invoke(self, method, parameters, *, timeout, max_response_bytes):
            if parameters.get("url") == "https://cdn.test/archive.zip":
                raise HelperCallError("timeout", "HTTP helper timed out")
            return super().invoke(
                method,
                parameters,
                timeout=timeout,
                max_response_bytes=max_response_bytes,
            )

    backend = TraceBackend()
    broker = InvocationHelperBroker(
        backend,
        deadline=time.monotonic() + 5.0,
        budget=InvocationRpcBudget(100_000),
        apex_hostname="example.test",
    )
    endpoint = broker.listen(tmp_path / "diagnostic")
    helper = invocation_child.HelperClient(
        str(endpoint.socket_path),
        endpoint.token,
        invocation_child._RpcBudget(100_000),
    )
    broker.set_diagnostic_phase("trial")

    helper.call(
        "http.get",
        {
            "url": "https://example.test/tags/topic",
            "timeout": 0.75,
        },
    )
    with pytest.raises(RuntimeError, match="timeout"):
        helper.call(
            "http.get",
            {
                "url": "https://cdn.test/archive.zip",
                "timeout": 0.5,
            },
        )

    trace = broker.diagnostic_trace
    assert len(trace) == 2
    assert trace[0] == {
        "phase": "trial",
        "call_index": 1,
        "method": "http.get",
        "target_sha256": trace[0]["target_sha256"],
        "target_class": "target_origin:listing",
        "route_id": "pool:auto",
        "requested_timeout_seconds": 0.75,
        "effective_timeout_seconds": 0.75,
        "started_ms": trace[0]["started_ms"],
        "finished_ms": trace[0]["finished_ms"],
        "elapsed_ms": trace[0]["elapsed_ms"],
        "result": "ok",
        "error_kind": None,
        "http_status": 200,
        "content_type": "text/plain",
        "body_bytes": len(b"response"),
    }
    assert len(str(trace[0]["target_sha256"])) == 64
    assert set(str(trace[0]["target_sha256"])) <= set("0123456789abcdef")
    assert trace[1]["target_class"] == "cross_origin:media"
    assert trace[1]["result"] == "timeout"
    assert trace[1]["error_kind"] == "HelperCallError"
    encoded = json.dumps(trace)
    assert "example.test" not in encoded
    assert "cdn.test" not in encoded
    assert "archive.zip" not in encoded

    helper.close()
    assert broker.prove_settled(timeout=1.0).committable is True


def test_helper_diagnostic_trace_normalizes_mime_and_rejects_unknown_route(
    tmp_path: Path,
) -> None:
    class TraceBackend(_Backend):
        route_id = "pool:https://user:secret@example.test:8443"

        def invoke(self, method, parameters, *, timeout, max_response_bytes):
            return {
                "body": b"response",
                "status_code": 200,
                "content_type": "https://user:secret@example.test/path",
                "final_url": str(parameters.get("url")),
            }

    backend = TraceBackend()
    broker, helper = _connected_helper(tmp_path, backend)
    broker.set_diagnostic_phase("trial")
    helper.call(
        "http.get",
        {"url": "https://example.test/a", "timeout": 1.0},
    )

    trace = broker.diagnostic_trace
    assert trace[0]["route_id"] is None
    assert trace[0]["content_type"] is None

    helper.close()
    assert broker.prove_settled(timeout=1.0).committable is True


def test_helper_diagnostic_phase_is_bound_when_call_starts(tmp_path: Path) -> None:
    entered = Event()
    release = Event()

    class BlockingBackend(_Backend):
        def invoke(self, method, parameters, *, timeout, max_response_bytes):
            entered.set()
            assert release.wait(timeout=1.0)
            return super().invoke(
                method,
                parameters,
                timeout=timeout,
                max_response_bytes=max_response_bytes,
            )

    broker, helper = _connected_helper(tmp_path, BlockingBackend())
    broker.set_diagnostic_phase("prepare")
    failures: list[BaseException] = []

    def call() -> None:
        try:
            helper.call(
                "http.get",
                {"url": "https://example.test/a", "timeout": 1.0},
            )
        except BaseException as exc:
            failures.append(exc)

    thread = Thread(target=call)
    thread.start()
    assert entered.wait(timeout=1.0)
    broker.reset_network_urls()
    broker.set_diagnostic_phase("trial")
    release.set()
    thread.join(timeout=1.0)

    assert not thread.is_alive()
    assert failures == []
    assert broker.network_urls == ()
    assert broker.diagnostic_trace[0]["phase"] == "prepare"
    broker.set_diagnostic_phase("prepare")
    assert broker.network_urls == ("https://example.test/a",)

    helper.close()
    assert broker.prove_settled(timeout=1.0).committable is True


def test_helper_phase_evidence_is_exact_and_independent_of_trace_capacity(
    tmp_path: Path,
) -> None:
    backend = _Backend()
    broker, helper = _connected_helper(tmp_path, backend, rpc_bytes=300_000)

    for index in range(70):
        assert (
            helper.call(
                "submit_url",
                {"url": f"https://example.test/fill/{index}"},
            )
            == 101
        )
    broker.set_diagnostic_phase("registered_plan_probe_initial_1")
    helper.call(
        "http.get",
        {"url": "https://example.test/listing", "timeout": 1.0},
    )
    broker.set_diagnostic_phase("registered_plan_probe_recurrence_1")
    helper.call(
        "archive_capture",
        {
            "url": "https://example.test/media",
            "method": "GET",
            "body": None,
            "content_type": None,
            "headers": None,
            "timeout": 1.0,
        },
    )

    assert (
        broker.phase_evidence("registered_plan_probe_initial_1").attempted_network_calls
        == 1
    )
    assert (
        broker.phase_evidence(
            "registered_plan_probe_initial_1"
        ).successful_network_calls
        == 1
    )
    assert (
        broker.phase_evidence(
            "registered_plan_probe_recurrence_1"
        ).attempted_network_calls
        == 1
    )
    assert (
        broker.phase_evidence(
            "registered_plan_probe_recurrence_1"
        ).successful_network_calls
        == 1
    )
    assert len(broker.diagnostic_trace) == 64
    assert broker.diagnostic_trace[-1]["method"] == "trace.overflow"

    helper.close()
    assert broker.prove_settled(timeout=1.0).committable is True


def test_helper_phase_evidence_counts_failed_network_attempt_without_success(
    tmp_path: Path,
) -> None:
    class FailingBackend(_Backend):
        def invoke(self, method, parameters, *, timeout, max_response_bytes):
            if method == "http.get":
                raise HelperCallError("http_failed", "HTTP helper failed")
            return super().invoke(
                method,
                parameters,
                timeout=timeout,
                max_response_bytes=max_response_bytes,
            )

    broker, helper = _connected_helper(tmp_path, FailingBackend())
    broker.set_diagnostic_phase("registered_plan_probe_initial_1")
    with pytest.raises(RuntimeError, match="http_failed"):
        helper.call(
            "http.get",
            {"url": "https://example.test/listing", "timeout": 1.0},
        )

    evidence = broker.phase_evidence("registered_plan_probe_initial_1")
    assert evidence.attempted_network_calls == 1
    assert evidence.successful_network_calls == 0

    helper.close()
    assert broker.prove_settled(timeout=1.0).committable is True


def test_helper_diagnostic_trace_reserves_one_bounded_overflow_row(
    tmp_path: Path,
) -> None:
    backend = _Backend()
    broker, helper = _connected_helper(tmp_path, backend, rpc_bytes=200_000)

    for index in range(70):
        assert (
            helper.call(
                "submit_url",
                {"url": f"https://example.test/{index}"},
            )
            == 101
        )

    trace = broker.diagnostic_trace
    assert len(trace) == 64
    assert trace[-1]["method"] == "trace.overflow"
    assert trace[-1]["result"] == "dropped"
    assert trace[-1]["body_bytes"] == 7

    helper.close()
    assert broker.prove_settled(timeout=1.0).committable is True


def test_helper_typed_mapping_cannot_collide_with_wire_envelope(tmp_path: Path) -> None:
    class EchoBackend(_Backend):
        def invoke(self, method, parameters, *, timeout, max_response_bytes):
            _ = method, timeout, max_response_bytes
            return parameters

    backend = EchoBackend()
    broker, helper = _connected_helper(tmp_path, backend)
    authored = {
        "$wa": ["bytes", "authored-not-base64"],
        "nested": {"$wa": ["uuid", "not-a-uuid"]},
        "payload": b"real bytes",
    }

    assert helper.call("submit_url", authored) == authored

    helper.close()
    assert broker.prove_settled(timeout=1.0).committable is True


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (
            {"ok": True, "id": True, "value": 1},
            "mismatched response",
        ),
        (
            {
                "ok": None,
                "id": 1,
                "error": "forged_error",
                "message": "forged",
            },
            "invalid error response",
        ),
    ],
)
def test_child_rejects_malformed_helper_response_envelopes(
    tmp_path: Path,
    response: dict[str, object],
    message: str,
) -> None:
    helper, server = _forged_helper(tmp_path, response)

    with pytest.raises(RuntimeError, match=message):
        helper.call("submit_url", {"url": "https://example.test"})

    server.join(1.0)
    assert server.is_alive() is False


def test_helper_rpc_budget_is_shared_across_calls_and_fails_before_send(
    tmp_path: Path,
) -> None:
    backend = _Backend()
    broker = InvocationHelperBroker(
        backend,
        deadline=time.monotonic() + 5.0,
        budget=InvocationRpcBudget(100_000),
    )
    endpoint = broker.listen(tmp_path / "budget")
    client_budget = invocation_child._RpcBudget(300)
    helper = invocation_child.HelperClient(
        str(endpoint.socket_path),
        endpoint.token,
        client_budget,
    )

    with pytest.raises(RuntimeError, match="rpc_bytes"):
        helper.call("store_artifact", {"data": b"x" * 400, "content_type": None})
    assert backend.calls == []

    assert helper.call("submit_url", {"url": "https://example.test"}) == 101
    assert [call[0] for call in backend.calls] == ["submit_url"]

    helper.close()
    assert broker.prove_settled(timeout=1.0).committable is True


def test_backend_response_budget_includes_the_success_envelope(tmp_path: Path) -> None:
    class FillingBackend(_Backend):
        response_budget = 0

        def invoke(self, method, parameters, *, timeout, max_response_bytes):
            _ = method, parameters, timeout
            self.response_budget = max_response_bytes
            # JSON string quotes consume the remaining two value bytes.
            return "x" * (max_response_bytes - 2)

    backend = FillingBackend()
    budget = InvocationRpcBudget(1_000)
    broker = InvocationHelperBroker(
        backend,
        deadline=time.monotonic() + 5.0,
        budget=budget,
    )
    endpoint = broker.listen(tmp_path / "exact-response")
    helper = invocation_child.HelperClient(
        str(endpoint.socket_path),
        endpoint.token,
        invocation_child._RpcBudget(10_000),
    )

    value = helper.call("submit_url", {"url": "https://example.test"})

    assert value == "x" * (backend.response_budget - 2)
    assert budget.remaining == 0
    helper.close()
    proof = broker.prove_settled(timeout=1.0)
    assert proof.committable is True


def test_unconnected_helper_listener_is_reliably_sealed(tmp_path: Path) -> None:
    backend = _Backend()
    broker = InvocationHelperBroker(
        backend,
        deadline=time.monotonic() + 5.0,
        budget=InvocationRpcBudget(10_000),
    )
    broker.listen(tmp_path / "unconnected")

    started = time.monotonic()
    broker.seal()
    proof = broker.prove_settled(timeout=1.0)

    assert time.monotonic() - started < 1.0
    assert proof.committable is True


def test_child_reserves_remaining_rpc_budget_before_reading_a_frame() -> None:
    package_side, host_side = socket.socketpair()
    budget = invocation_child._RpcBudget(10)
    budget.consume(9)
    helper = object.__new__(invocation_child.HelperClient)
    helper._HelperClient__budget = budget
    helper._HelperClient__socket = package_side
    host_side.sendall(_FRAME_HEADER.pack(2) + b"{}")

    with pytest.raises(RuntimeError, match="rpc_bytes"):
        helper._recv()

    package_side.settimeout(0.1)
    assert package_side.recv(2) == b"{}"
    package_side.close()
    host_side.close()


def test_unexpected_backend_error_is_redacted_and_settled_for_rollback(
    tmp_path: Path,
    caplog,
) -> None:
    class FailingBackend(_Backend):
        def invoke(self, method, parameters, *, timeout, max_response_bytes):
            _ = method, parameters, timeout, max_response_bytes
            raise OSError("/host/secret/token: credential=private")

    backend = FailingBackend()
    broker, helper = _connected_helper(tmp_path, backend)

    with pytest.raises(RuntimeError) as failure:
        helper.call("submit_url", {"url": "https://example.test"})
    message = str(failure.value)
    assert "platform_helper_failed" in message
    assert "/host/secret" not in message
    assert "credential" not in message
    assert "method=submit_url error_kind=OSError" in caplog.text
    assert "/host/secret" not in caplog.text
    assert "credential=private" not in caplog.text

    helper.close()
    proof = broker.prove_settled(timeout=1.0)
    assert proof.settled is True
    assert proof.committable is False


def test_inflight_helper_at_seal_is_cancelled_and_settled_for_rollback(
    tmp_path: Path,
) -> None:
    entered = Event()
    released = Event()

    class BlockingBackend(_Backend):
        def invoke(self, method, parameters, *, timeout, max_response_bytes):
            _ = method, parameters, timeout, max_response_bytes
            entered.set()
            released.wait(2.0)
            return 1

        def cancel(self) -> None:
            super().cancel()
            released.set()

    backend = BlockingBackend()
    broker, helper = _connected_helper(tmp_path, backend)
    failures: list[BaseException] = []

    def call() -> None:
        try:
            helper.call("submit_url", {"url": "https://example.test"})
        except BaseException as exc:
            failures.append(exc)

    worker = Thread(target=call)
    worker.start()
    assert entered.wait(1.0)
    broker.seal()
    worker.join(1.0)

    assert backend.cancelled is True
    proof = broker.prove_settled(timeout=1.0)
    assert proof.settled is True
    assert proof.committable is False


def test_unprovable_helper_backend_enters_execution_quarantine_error_family(
    tmp_path: Path,
) -> None:
    class UnknownBackend(_Backend):
        def prove_settled(self, *, timeout: float) -> HelperBackendProof:
            _ = timeout
            raise TimeoutError("browser worker identity is unknown")

    backend = UnknownBackend()
    broker, helper = _connected_helper(tmp_path, backend)
    helper.close()

    with pytest.raises(HelperBackendTerminationUnknown) as failure:
        broker.prove_settled(timeout=0.1)
    assert isinstance(failure.value, BackendTerminationUnknown)


def test_production_builder_requires_a_real_helper_factory() -> None:
    parameter = inspect.signature(build_production_package_execution).parameters[
        "helper_factory"
    ]
    assert parameter.default is inspect.Parameter.empty


def test_platform_helper_enforces_one_call_one_effect(monkeypatch) -> None:
    effects: list[tuple[str, object]] = []
    request_timeouts: list[float] = []

    class Store:
        def submit_url(self, url: str) -> int:
            effects.append(("submit_url", url))
            return 11

        def store_artifact(self, data: bytes, content_type: str | None) -> int:
            effects.append(("store_artifact", (data, content_type)))
            return 0

        def archive_capture(self, request, response):
            effects.append(("archive_capture", (request, response)))
            capture_id = capture_id_seed(
                request.finished_at,
                request.elapsed_ns,
            ).capture_id
            return {
                "capture_kind": request.method.lower(),
                "capture_id": capture_id,
                "url_id": 14,
                "artifact_id": 15,
                "http_status": response.status_code,
                "content_type": response.content_type,
                "final_url": response.final_url,
                "finished_at": capture_finished_at(capture_id),
            }

    class Browser:
        backend_id = "browser-1"

        def fetch(self, url, *, timeout, max_response_bytes, url_validator):
            effects.append(("browser", url))
            return FetchResult(b"browser", 200, "text/html", url, {})

        def close_ingress(self):
            pass

        def cancel(self):
            pass

        def prove_settled(self, *, timeout):
            return True

        def close(self):
            pass

    class Http:
        backend_id = "http-1"

        def fetch(self, request, *, timeout, max_response_bytes):
            raise AssertionError("test backend overrides _fetch_http")

        def close_ingress(self):
            pass

        def cancel(self):
            pass

        def prove_settled(self, *, timeout):
            return True

        def close(self):
            pass

    class Throttle:
        def reserve(
            self,
            apex_id,
            *,
            cost,
            execution_scope,
            parent_data_transaction_fence,
            deadline_monotonic,
        ):
            assert isinstance(execution_scope, _Fence)
            assert parent_data_transaction_fence is None
            assert deadline_monotonic > time.monotonic()
            effects.append(("reserve", apex_id))
            return SimpleDecision()

    class SimpleDecision:
        allowed = True
        retry_after_seconds = 0.0

    class Backend(ProductionHelperBackend):
        def _fetch_http(self, request, *, timeout, max_response_bytes):
            request_timeouts.append(timeout)
            effects.append(("http", request.method))
            return FetchResult(
                b"http",
                200,
                "text/plain",
                request.url,
                {},
            )

    monkeypatch.setattr(
        "webarchiver.site_ai.platform_helpers.require_http_url_syntax",
        lambda _url: None,
    )
    backend = Backend(
        store=Store(),
        http=Http(),
        browser=Browser(),
        throttle=Throttle(),
        authorization=_Fence(),
        apex_domain_id=7,
    )
    http = {
        "url": "https://example.test/",
        "method": "GET",
        "body": b"",
        "content_type": None,
        "headers": {},
        "timeout": None,
    }

    assert (
        backend.invoke("http.get", http, timeout=1.0, max_response_bytes=10_000)["body"]
        == b"http"
    )
    assert effects == [("http", "GET")]
    with pytest.raises(RuntimeError, match="effect was not consumed"):
        backend.invoke(
            "browser.fetch",
            {"url": "https://example.test/", "timeout": None},
            timeout=1.0,
            max_response_bytes=10_000,
        )
    http_effect = backend.take_host_effect()
    assert http_effect is not None
    assert http_effect.method == "http.get"
    assert http_effect.response_body == b"http"

    effects.clear()
    backend.invoke(
        "browser.fetch",
        {"url": "https://example.test/", "timeout": None},
        timeout=1.0,
        max_response_bytes=10_000,
    )
    assert effects == [
        ("reserve", "example.test"),
        ("browser", "https://example.test/"),
    ]
    assert backend.take_host_effect().method == "browser.fetch"

    effects.clear()
    assert (
        backend.invoke(
            "submit_url",
            {"url": "https://example.test/discovered"},
            timeout=1.0,
            max_response_bytes=10_000,
        )
        == 11
    )
    assert effects == [("submit_url", "https://example.test/discovered")]
    assert backend.take_host_effect().submitted_url_id == 11

    effects.clear()
    assert (
        backend.invoke(
            "store_artifact",
            {"data": b"exact", "content_type": "text/plain"},
            timeout=1.0,
            max_response_bytes=10_000,
        )
        == 0
    )
    assert effects == [("store_artifact", (b"exact", "text/plain"))]
    artifact_effect = backend.take_host_effect()
    assert artifact_effect.artifact_id == 0
    assert artifact_effect.response_body == b"exact"

    effects.clear()
    archive = backend.invoke(
        "archive_capture",
        {
            "url": "https://example.test/archive",
            "method": "GET",
            "body": b"",
            "content_type": None,
            "headers": {"Referer": "https://example.test/"},
            "timeout": 0.25,
        },
        timeout=1.0,
        max_response_bytes=10_000,
    )
    assert archive["capture_kind"] == "get"
    assert isinstance(archive["capture_id"], int)
    assert archive["artifact_id"] == 15
    assert [effect[0] for effect in effects] == ["http", "archive_capture"]
    request = effects[1][1][0]
    assert request.headers == {"Referer": "https://example.test/"}
    assert request_timeouts[-1] == 0.25
    archive_effect = backend.take_host_effect()
    assert archive_effect.capture_id == archive["capture_id"]
    assert archive_effect.artifact_id == 15
    assert archive_effect.response_body == b"http"
    assert archive_effect.request_headers == (("Referer", "https://example.test/"),)


def test_platform_http_follows_each_hop_with_one_fence_and_rate_limit(
    monkeypatch,
) -> None:
    fence = _Fence()
    requests: list[object] = []
    reservations: list[tuple[str, object]] = []
    worker_cookies = (
        {
            "name": "session",
            "value": "fresh",
            "domain": "example.test",
            "domain_specified": False,
            "domain_initial_dot": False,
            "path": "/",
            "path_specified": True,
            "secure": True,
            "discard": True,
            "http_only": False,
        },
    )

    class Store:
        def submit_url(self, _url):
            return 1

        def store_artifact(self, _data, _content_type):
            return 1

        def archive_capture(self, _request, _response):
            return {"capture_id": 1}

    class Http:
        backend_id = "http-redirects"

        def fetch(self, request, *, timeout, max_response_bytes):
            assert timeout > 0
            assert max_response_bytes == 20_000
            requests.append(request)
            if len(requests) == 1:
                return FetchResult(
                    b"",
                    302,
                    None,
                    request.url,
                    {"Location": "/middle"},
                    worker_cookies,
                )
            if len(requests) == 2:
                assert request.headers["Cookie"] == "session=fresh"
                assert request.headers["Authorization"] == "Bearer authored"
                return FetchResult(
                    b"",
                    307,
                    None,
                    request.url,
                    {"location": "https://other.test/final"},
                    request.cookies,
                )
            assert "Cookie" not in request.headers
            assert "Authorization" not in request.headers
            return FetchResult(
                b"final",
                200,
                "text/plain",
                request.url,
                {},
                request.cookies,
            )

        def close_ingress(self):
            pass

        def cancel(self):
            pass

        def prove_settled(self, *, timeout):
            return True

        def close(self):
            pass

    class Browser(Http):
        backend_id = "unused-browser"

        def fetch(self, *args, **kwargs):
            raise AssertionError("browser must not run")

    class Throttle:
        def reserve(
            self,
            apex_id,
            *,
            cost,
            execution_scope,
            parent_data_transaction_fence,
            deadline_monotonic,
        ):
            assert cost > 0
            assert parent_data_transaction_fence is None
            assert deadline_monotonic > time.monotonic()
            reservations.append((apex_id, execution_scope))
            return type("Decision", (), {"allowed": True})()

    monkeypatch.setattr(
        "webarchiver.site_ai.platform_helpers.require_http_url_syntax",
        lambda _url: None,
    )
    backend = ProductionHelperBackend(
        store=Store(),
        http=Http(),
        browser=Browser(),
        throttle=Throttle(),
        authorization=fence,
    )

    result = backend.invoke(
        "http.get",
        {
            "url": "https://example.test/start",
            "method": "GET",
            "body": b"",
            "content_type": None,
            "headers": {"Authorization": "Bearer authored"},
            "timeout": None,
        },
        timeout=2.0,
        max_response_bytes=20_000,
    )

    assert result["body"] == b"final"
    assert result["cookies"] == [
        {
            "name": "session",
            "value": "fresh",
            "domain": "example.test",
            "path": "/",
            "secure": True,
            "httpOnly": False,
        }
    ]
    assert [request.url for request in requests] == [
        "https://example.test/start",
        "https://example.test/middle",
        "https://other.test/final",
    ]
    assert [item[0] for item in reservations] == [
        "example.test",
        "example.test",
        "other.test",
    ]
    assert all(item[1] is fence for item in reservations)
    assert fence.assertions >= 9


def test_platform_rejects_pure_http_arguments_before_authorization_or_quota(
    monkeypatch,
) -> None:
    fence = _Fence()
    effects: list[str] = []

    class Never:
        backend_id = "never"

        def __getattr__(self, _name):
            return lambda *args, **kwargs: effects.append("effect")

    class Store:
        pass

    class Throttle:
        def reserve(self, *_args, **_kwargs):
            effects.append("reserve")

    monkeypatch.setattr(
        "webarchiver.site_ai.platform_helpers.require_http_url_syntax",
        lambda _url: None,
    )
    backend = ProductionHelperBackend(
        store=Store(),  # type: ignore[arg-type]
        http=Never(),  # type: ignore[arg-type]
        browser=Never(),  # type: ignore[arg-type]
        throttle=Throttle(),  # type: ignore[arg-type]
        authorization=fence,
    )

    with pytest.raises(HelperCallError, match="timeout"):
        backend.invoke(
            "http.get",
            {
                "url": "https://example.test",
                "method": "GET",
                "body": b"",
                "content_type": None,
                "headers": {},
                "timeout": -1,
            },
            timeout=1.0,
            max_response_bytes=1000,
        )

    assert fence.assertions == 0
    assert effects == []
