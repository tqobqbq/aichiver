"""One ephemeral App Server fork, run inside the CLI process containment.

The exec JSON stream omits per-response usage. This small stdio client keeps
the same ephemeral fork/cache identity and forwards native usage notifications.
Only the outer process runner owns deadlines, cancellation and process cleanup.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys


def server_args(extra_args: tuple[str, ...]) -> list[str]:
    """Translate supported exec flags without silently dropping user settings."""
    result: list[str] = []
    arguments = iter(extra_args)
    for arg in arguments:
        if arg == "--ephemeral":
            continue  # The fork request always sets this explicitly.
        if arg == "--dangerously-bypass-approvals-and-sandbox":
            result += ["-c", 'approval_policy="never"', "-c", 'sandbox_mode="danger-full-access"']
        elif arg in {"--enable", "--disable"}:
            value = next(arguments, None)
            if value is None:
                raise ValueError(f"{arg} requires a feature name")
            result += [arg, value]
        elif arg == "--strict-config" or arg.startswith(("--enable=", "--disable=")):
            result.append(arg)
        else:
            raise ValueError(f"Codex shared-prefix forks do not support the exec argument {arg!r}")
    return result


def emit(event: dict) -> None:
    print(json.dumps(event, ensure_ascii=False), flush=True)


class ForkClient:
    def __init__(self, proc, final: Path):
        self.proc = proc
        self.final = final
        self.sequence = 0
        self.thread_id: str | None = None
        self.completed = False
        self.failed = False

    def send(self, message: dict) -> None:
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()

    def receive(self) -> dict:
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError("Codex App Server closed before completing the fork")
        message = json.loads(line)
        if "method" in message:
            if "id" in message:
                # No interactive approval/input channel exists in a background
                # label job. Never grant a capability the parent did not allow.
                self.send({"id": message["id"], "error": {
                    "code": -32601, "message": "Interactive requests are unavailable in background forks",
                }})
                raise RuntimeError(f"Codex fork requires interactive input: {message['method']}")
            self.observe(message)
        return message

    def request(self, method: str, params: dict) -> dict:
        self.sequence += 1
        identity = self.sequence
        self.send({"id": identity, "method": method, "params": params})
        while True:
            message = self.receive()
            if message.get("id") == identity:
                if "error" in message:
                    raise RuntimeError(message["error"].get("message", "Codex request failed"))
                return message["result"]

    def observe(self, message: dict) -> None:
        method, params = message["method"], message.get("params", {})
        if params.get("threadId") != self.thread_id or self.thread_id is None:
            return
        if method == "thread/tokenUsage/updated":
            emit(message)
        elif method == "turn/started":
            emit({"type": "turn.started", "turn_id": params["turn"]["id"]})
        elif method == "item/completed":
            item = dict(params["item"])
            item["type"] = {
                "agentMessage": "agent_message", "commandExecution": "command_execution",
                "fileChange": "file_change", "webSearch": "web_search",
                "mcpToolCall": "mcp_tool_call", "dynamicToolCall": "dynamic_tool_call",
            }.get(item["type"], item["type"])
            if item["type"] == "agent_message":
                self.final.write_text(item["text"], encoding="utf-8")
            emit({"type": "item.completed", "item": item})
        elif method == "error":
            emit({"type": "error", **params})
        elif method == "turn/completed":
            turn = params["turn"]
            self.completed = True
            self.failed = turn["status"] != "completed"
            emit({"type": "turn.failed" if self.failed else "turn.completed",
                  "turn_id": turn["id"], "error": turn.get("error")})


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--command", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--effort", required=True)
    parser.add_argument("--fork-from", required=True)
    parser.add_argument("--output-schema", type=Path, required=True)
    parser.add_argument("--output-last-message", type=Path, required=True)
    parser.add_argument("--server-args", required=True)
    args = parser.parse_args()
    prompt = sys.stdin.read()
    argv = [args.command, "app-server", *json.loads(args.server_args),
            "-c", 'approval_policy="never"',
            "-c", 'shell_environment_policy.exclude=["*_PROXY"]']
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            text=True, encoding="utf-8")
    try:
        client = ForkClient(proc, args.output_last_message)
        client.request("initialize", {
            "clientInfo": {"name": "aichiver", "version": "0.1"},
            "capabilities": {"experimentalApi": True},
        })
        client.send({"method": "initialized"})
        fork = client.request("thread/fork", {
            "threadId": args.fork_from, "ephemeral": True, "excludeTurns": True,
            "model": args.model, "cwd": str(Path.cwd()), "approvalPolicy": "never",
            "config": {"model_reasoning_effort": args.effort},
        })
        client.thread_id = fork["thread"]["id"]
        emit({"type": "thread.started", "thread_id": client.thread_id})
        client.request("turn/start", {
            "threadId": client.thread_id,
            "input": [{"type": "text", "text": prompt}],
            "model": args.model, "effort": args.effort,
            "outputSchema": json.loads(args.output_schema.read_text(encoding="utf-8")),
        })
        while not client.completed:
            client.receive()
        return int(client.failed)
    except (OSError, ValueError, RuntimeError) as error:
        emit({"type": "turn.failed", "error": {"message": str(error)}})
        return 1
    finally:
        # The enclosing cgroup also owns any server/tool descendants.
        proc.kill()
        proc.wait()


if __name__ == "__main__":
    sys.exit(main())
