from __future__ import annotations

import json
from pathlib import Path
import socket
import struct
from threading import Lock
from types import SimpleNamespace

import pytest

from webarchiver.site_ai import invocation_child
from webarchiver.site_ai.invocation_supervisor import InvocationFailed, LinuxInvocation
from webarchiver.site_ai.package_tree import PackageTree, PackageTreeEntry

_HEADER = struct.Struct("!Q")
_HELPER_TERMINAL = {
    "ok": False,
    "id": 1,
    "error": "plan_budget_exhausted",
    "message": "plan invocation budget is exhausted",
}
_CONTROL_TERMINAL = {
    "ok": False,
    "error": "PlanBudgetExhausted",
    "message": "plan invocation budget is exhausted",
}


def _wire_bytes(value: object) -> bytes:
    payload = json.dumps(value, separators=(",", ":")).encode("utf-8")
    return _HEADER.pack(len(payload)) + payload


def _helper_client(channel: socket.socket) -> invocation_child.HelperClient:
    helper = object.__new__(invocation_child.HelperClient)
    helper._HelperClient__budget = invocation_child._RpcBudget(10_000)
    helper._HelperClient__call_id = 0
    helper._HelperClient__lock = Lock()
    helper._HelperClient__socket = channel
    helper._HelperClient__usable = True
    return helper


def test_helper_budget_wire_becomes_private_child_terminal() -> None:
    package_side, host_side = socket.socketpair()
    helper = _helper_client(package_side)
    host_side.sendall(_wire_bytes(_HELPER_TERMINAL))

    try:
        with pytest.raises(invocation_child._PlanBudgetExhausted) as caught:
            helper.call("http.get", {"url": "https://example.test/"})

        assert type(caught.value) is invocation_child._PlanBudgetExhausted
        assert str(caught.value) == (
            "plan_budget_exhausted: plan invocation budget is exhausted"
        )
        header = invocation_child._recv_exact(host_side, _HEADER.size)
        (size,) = _HEADER.unpack(header)
        request = json.loads(invocation_child._recv_exact(host_side, size))
        assert request["id"] == 1
        assert request["method"] == "http.get"
    finally:
        helper.close()
        host_side.close()


def test_helper_budget_wire_requires_the_fixed_message() -> None:
    package_side, host_side = socket.socketpair()
    helper = _helper_client(package_side)
    host_side.sendall(
        _wire_bytes({**_HELPER_TERMINAL, "message": "candidate-controlled"})
    )

    try:
        with pytest.raises(
            RuntimeError,
            match="invalid plan budget response",
        ) as caught:
            helper.call("http.get", {"url": "https://example.test/"})
        assert type(caught.value) is RuntimeError
    finally:
        helper.close()
        host_side.close()


def test_private_budget_terminal_projects_fixed_control_wire_without_frames(
    tmp_path: Path,
) -> None:
    package = tmp_path / "package"
    package.mkdir()
    source = package / "router.py"
    source.write_text("trigger()\n", encoding="utf-8")

    def trigger() -> None:
        raise invocation_child._PlanBudgetExhausted()

    try:
        exec(
            compile(source.read_text(encoding="utf-8"), str(source), "exec"),
            {"trigger": trigger},
        )
    except BaseException as failure:
        response = invocation_child._failure_response(
            failure,
            package_root=package,
        )
    else:
        raise AssertionError("private budget terminal did not propagate")

    assert response == _CONTROL_TERMINAL
    assert "frames" not in response


def test_candidate_named_budget_exception_cannot_forge_control_terminal() -> None:
    candidate_type = type("PlanBudgetExhausted", (RuntimeError,), {})
    response = invocation_child._failure_response(
        candidate_type("plan invocation budget is exhausted")
    )

    # The generic exception chain crosses for repair feedback, but the child
    # still classifies the terminal as an ordinary PackageError: a candidate
    # cannot forge the host-owned budget control terminal by naming its class.
    assert response == {
        "ok": False,
        "error": "PackageError",
        "message": "candidate execution failed",
        "exception_chain": [
            {
                "type": "PlanBudgetExhausted",
                "message": "plan invocation budget is exhausted",
            }
        ],
    }
    context = invocation_child.InvocationContext(object(), object())
    for value in (context, context.http, context.browser):
        assert not hasattr(value, "PlanBudgetExhausted")
        assert not hasattr(value, "_PlanBudgetExhausted")


def test_host_does_not_trust_unlatched_child_budget_control_wire(
    tmp_path: Path,
) -> None:
    tree = PackageTree.from_entries(
        (PackageTreeEntry("router.py", 0o100644, b"def run(ctx, request): pass\n"),)
    )
    package = tmp_path / "package"
    package.mkdir()
    (package / "router.py").write_bytes(tree.entries[0].data)
    invocation = object.__new__(LinuxInvocation)
    invocation._authorization = SimpleNamespace(assert_active=lambda: None)
    invocation._control = SimpleNamespace(settimeout=lambda _timeout: None)
    invocation._sealed = False
    invocation._plan_budget = None
    invocation._output = None
    invocation._remaining = lambda: 1.0
    invocation._send = lambda *_args: None
    invocation._receive_result = lambda _control: dict(_CONTROL_TERMINAL)
    invocation._package = package
    invocation._contract = SimpleNamespace(tree=tree)

    with pytest.raises(InvocationFailed) as caught:
        invocation._command({"op": "invoke"}, stage="run")

    assert type(caught.value) is InvocationFailed
    assert str(caught.value) == "PackageError: candidate execution failed"
