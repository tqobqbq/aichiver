from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from aichiver.site_ai.authoring.agents.codex import (
    home,
    native_runtime,
    permissions,
    turn,
)

_REAL_RESOLVE_NATIVE_CODEX_HELPER = native_runtime._resolve_native_codex_helper
_REAL_PREPARE_SITE_AI_CODEX_HOME = home.prepare_site_ai_codex_home
_REAL_ASSERT_EFFECTIVE_MCP_SURFACE = permissions._assert_effective_site_ai_mcp_surface
_REAL_AUDIT_CODEX_ROLLOUT = turn.audit_codex_rollout
_TEST_NATIVE_CODEX_HELPER = Path("/opt/aichiver-test/native-codex")
_TEST_PERMISSION_PROFILE = (
    f"{permissions.SITE_AI_CODEX_PERMISSION_PROFILE}_0123456789abcdef0123456789abcdef"
)


def _config_values(argv: list[str]) -> list[str]:
    return [argv[index + 1] for index, item in enumerate(argv[:-1]) if item == "-c"]


def _build_anonymous_native_cleanup_tree(
    monkeypatch,
    tmp_path: Path,
    *,
    session_name: str = "session-" + "c" * 32,
    codex_home_name: str = "codex-home",
    native_session_name: str | None = None,
) -> tuple[Path, Path, tuple[Path, ...]]:
    runtime_root = tmp_path / "codex-agent-runtime"
    native_runtime_root = tmp_path / "codex-agent-native-runtime"
    monkeypatch.setattr(
        native_runtime,
        "site_ai_codex_anonymous_runtime_root",
        lambda: runtime_root,
    )
    monkeypatch.setattr(
        native_runtime,
        "site_ai_codex_anonymous_native_runtime_root",
        lambda: native_runtime_root,
    )
    codex_home = runtime_root / session_name / codex_home_name
    codex_home.mkdir(parents=True)
    native_root = native_runtime_root / (native_session_name or session_name)
    expected_files = (
        native_root / "bin/codex",
        native_root / "bin/codex-code-mode-host",
        native_root / "codex-resources/zsh/bin/zsh",
    )
    for target in expected_files:
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        target.write_bytes(b"\x7fELFcleanup")
        target.chmod(0o755)
    for directory in (
        native_runtime_root,
        native_root,
        native_root / "bin",
        native_root / "codex-resources",
        native_root / "codex-resources/zsh",
        native_root / "codex-resources/zsh/bin",
    ):
        directory.chmod(0o700)
    return codex_home, native_root, expected_files


def _mark_isolated_codex_home_owner_stale(target: Path) -> None:
    marker = target / home.SITE_AI_CODEX_HOME_MARKER
    payload = json.loads(marker.read_text(encoding="utf-8"))
    payload["owner"]["pid"] = 2_000_000_000
    marker.write_text(json.dumps(payload), encoding="utf-8")


def _fake_run_factory(
    captured: dict,
    envelope: dict,
    session_event: str = '{"session_id": "sess-7"}\n',
):
    def fake_run(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
        authoring_handoff=None,
        authoring_cgroup_root=None,
    ):
        captured.setdefault("argvs", []).append(argv)
        captured.setdefault("envs", []).append(env)
        captured.setdefault("cwds", []).append(cwd)
        captured.setdefault("timeouts", []).append(timeout)
        captured.setdefault("authoring_handoffs", []).append(authoring_handoff)
        captured.setdefault("authoring_cgroup_roots", []).append(authoring_cgroup_root)
        schema = Path(argv[argv.index("--output-schema") + 1])
        captured.setdefault("schemas", []).append(
            json.loads(schema.read_text(encoding="utf-8"))
        )
        out = Path(argv[argv.index("--output-last-message") + 1])
        out.write_text(json.dumps(envelope), encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout=session_event, stderr="")

    return fake_run


def _valid_build_finish_envelope(reason: str = "done") -> dict[str, object]:
    return {"action": "finish", "reason": reason, "payload_json": "{}"}


def _streaming_run(
    events: list[dict[str, object]],
    *,
    envelope: dict[str, object] | None = None,
    before_event=None,
):
    def run(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        assert stdout_line_observer is not None
        output = ""
        for index, event in enumerate(events):
            if before_event is not None:
                before_event(index)
            line = json.dumps(event, separators=(",", ":")) + "\n"
            output += line
            try:
                stdout_line_observer(line)
            except BaseException as exc:
                setattr(exc, "output", output)
                setattr(exc, "stderr", "")
                raise
        if envelope is not None:
            out = Path(argv[argv.index("--output-last-message") + 1])
            out.write_text(json.dumps(envelope), encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout=output, stderr="")

    return run


def _write_safe_rollout(codex_home: Path, session_id: str) -> Path:
    rollout_dir = codex_home / "sessions" / "2026" / "07" / "25"
    rollout_dir.mkdir(parents=True)
    rollout = rollout_dir / f"rollout-2026-07-25T12-00-00-{session_id}.jsonl"
    rollout.write_text(
        json.dumps(
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "working"}],
                },
            },
            separators=(",", ":"),
        )
        + "\n",
        encoding="utf-8",
    )
    return rollout


def _append_token_usage_rollout(
    rollout: Path,
    *,
    input_tokens: int,
    cached_input_tokens: int,
    output_tokens: int,
) -> None:
    record = {
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {
                "total_token_usage": {
                    "input_tokens": input_tokens,
                    "cached_input_tokens": cached_input_tokens,
                    "output_tokens": output_tokens,
                    "reasoning_output_tokens": 0,
                    "total_tokens": input_tokens + output_tokens,
                }
            },
        },
    }
    with rollout.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, separators=(",", ":")) + "\n")


def _append_unified_exec_rollout(
    rollout: Path,
    call_id: str,
    *,
    failed: bool = True,
) -> None:
    records = [
        {
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call",
                "name": "exec",
                "id": f"ctc-{call_id}",
                "call_id": call_id,
                "input": "host-visible code must never enter usage state",
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call_output",
                "call_id": call_id,
                "output": "Script failed" if failed else "Script completed",
            },
        },
    ]
    with rollout.open("a", encoding="utf-8") as stream:
        for record in records:
            stream.write(json.dumps(record, separators=(",", ":")) + "\n")
