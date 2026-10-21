from __future__ import annotations

import io
import json
from types import SimpleNamespace

import pytest

from aichiver.authoring.adapters import codex_fork


@pytest.mark.parametrize("failed", [False, True])
def test_bridge_preserves_fork_settings_native_usage_and_structured_output(tmp_path, monkeypatch, capsys, failed):
    schema = tmp_path / "schema.json"
    schema.write_text('{"type":"object"}')
    final = tmp_path / "final.json"
    usage = {"method": "thread/tokenUsage/updated", "params": {
        "threadId": "child", "turnId": "turn", "tokenUsage": {"last": {"inputTokens": 12}},
    }}
    # A fast response can deliver the completed turn before turn/start's reply.
    incoming = [
        {"id": 1, "result": {}}, {"id": 2, "result": {"thread": {"id": "child"}}},
        {"method": "turn/started", "params": {"threadId": "child", "turn": {"id": "turn"}}},
        {"method": "item/completed", "params": {"threadId": "child", "item": {
            "type": "agentMessage", "id": "message", "text": '{"label":"strong"}',
        }}},
        usage,
        {"method": "turn/completed", "params": {"threadId": "child", "turn": {
            "id": "turn", "status": "failed" if failed else "completed",
            "error": {"message": "rate limit"} if failed else None,
        }}},
        {"id": 3, "result": {"turn": {"id": "turn"}}},
    ]
    actions, calls = [], []
    proc = SimpleNamespace(
        stdin=io.StringIO(), stdout=io.StringIO("".join(json.dumps(e) + "\n" for e in incoming)),
        kill=lambda: actions.append("kill"), wait=lambda: actions.append("wait"),
    )
    def spawn(argv, **kwargs):
        calls.append(argv)
        return proc
    monkeypatch.setattr(codex_fork.subprocess, "Popen", spawn)
    monkeypatch.setattr(codex_fork.sys, "stdin", io.StringIO("page evidence"))
    monkeypatch.setattr(codex_fork.sys, "argv", [
        "bridge", "--command", "custom-codex", "--model", "configured-model", "--effort", "max",
        "--fork-from", "parent", "--output-schema", str(schema), "--output-last-message", str(final),
        "--server-args", '["--disable","some_feature"]',
    ])

    assert codex_fork.main() == int(failed)
    sent = [json.loads(line) for line in proc.stdin.getvalue().splitlines()]
    fork = next(e["params"] for e in sent if e["method"] == "thread/fork")
    turn = next(e["params"] for e in sent if e["method"] == "turn/start")
    assert fork["threadId"] == "parent" and fork["ephemeral"] and fork["excludeTurns"]
    assert fork["model"] == turn["model"] == "configured-model"
    assert fork["config"]["model_reasoning_effort"] == turn["effort"] == "max"
    assert turn["outputSchema"] == {"type": "object"}
    assert turn["input"] == [{"type": "text", "text": "page evidence"}]
    assert final.read_text() == '{"label":"strong"}'
    observed = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert observed[0] == {"type": "thread.started", "thread_id": "child"}
    assert usage in observed
    assert observed[-1]["type"] == ("turn.failed" if failed else "turn.completed")
    assert calls[0][:4] == ["custom-codex", "app-server", "--disable", "some_feature"]
    assert actions == ["kill", "wait"]


def test_rpc_error_and_unexpected_eof_fail_instead_of_waiting_forever(tmp_path):
    for data, expected in [
        ('{"id":1,"error":{"message":"unsupported fork"}}\n', "unsupported fork"),
        ("", "closed before completing"),
    ]:
        proc = SimpleNamespace(stdin=io.StringIO(), stdout=io.StringIO(data))
        with pytest.raises(RuntimeError, match=expected):
            codex_fork.ForkClient(proc, tmp_path / "final").request("thread/fork", {})


def test_background_fork_never_automatically_approves_interactive_requests(tmp_path):
    proc = SimpleNamespace(stdin=io.StringIO(), stdout=io.StringIO(
        '{"id":99,"method":"item/commandExecution/requestApproval","params":{}}\n',
    ))
    with pytest.raises(RuntimeError, match="requires interactive input"):
        codex_fork.ForkClient(proc, tmp_path / "final").receive()
    assert json.loads(proc.stdin.getvalue())["error"]["code"] == -32601


def test_fork_extra_arguments_are_preserved_or_explicitly_rejected():
    assert codex_fork.server_args(("--ephemeral", "--enable", "feature", "--disable=another", "--strict-config")) == [
        "--enable", "feature", "--disable=another", "--strict-config",
    ]
    assert 'sandbox_mode="danger-full-access"' in codex_fork.server_args(("--dangerously-bypass-approvals-and-sandbox",))
    with pytest.raises(ValueError, match="do not support"):
        codex_fork.server_args(("--ignore-user-config",))
    with pytest.raises(ValueError, match="requires a feature"):
        codex_fork.server_args(("--enable",))
