from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from aichiver.runtime_safety import SQLALCHEMY_CEXT_RUNTIME_ENV
from aichiver.site_ai.authoring.agents.codex import (
    native_runtime,
    telemetry,
    turn,
)
from aichiver.site_ai.authoring.agents.codex.errors import CodexAgentTurnError
from aichiver.site_ai.authoring.agents.codex.home import SITE_AI_CODEX_HOME_ENV
from aichiver.site_ai.authoring.agents.codex.permissions import SITE_AI_CODEX_MCP_SERVER
from aichiver.site_ai.authoring.agents.codex.turn import codex_agent_turn
from aichiver.site_ai.authoring.agents.lease import control_envelope_schema
from aichiver.site_ai.authoring.generation.reference import build_agent_reference_tree
from aichiver.site_ai.authoring.tools.broker import AuthoringToolBroker
from aichiver.site_ai.authoring.mcp.runtime import BROKER_SOCKET_ENV, BROKER_TOKEN_ENV
from aichiver.site_ai.authoring.mcp import probe as mcp_stdio_probe
from aichiver.site_ai.authoring.mcp import protocol as mcp_protocol
from aichiver.site_ai.authoring.review.snapshots import ApprovedKnowledgeSnapshot
from aichiver.site_ai.authoring.visibility.scan import (
    audit_model_visible_value,
)
from tests.unit.site_ai.authoring.agents.codex.support import (
    _TEST_NATIVE_CODEX_HELPER,
    _valid_build_finish_envelope,
)


def test_codex_agent_turn_fails_closed_on_unknown_local_config(
    monkeypatch,
    tmp_path,
) -> None:
    captured: dict[str, list[list[str]]] = {"argvs": []}

    def fake_run(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        captured["argvs"].append(argv)
        return SimpleNamespace(
            returncode=1,
            stdout="",
            stderr="Error loading config.toml: unknown configuration field `old_option`",
        )

    monkeypatch.setattr(turn, "run_process_tree", fake_run)

    with pytest.raises(CodexAgentTurnError, match="failed") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt="explore",
            output_schema=control_envelope_schema(),
        )

    assert len(captured["argvs"]) == 1
    assert "--strict-config" in captured["argvs"][0]
    assert raised.value.metrics["strict_config_enabled"] is True
    assert raised.value.metrics["attempts"][0]["event_count"] == 0


def test_codex_agent_turn_retries_one_value_free_required_mcp_startup(
    monkeypatch,
    tmp_path,
) -> None:
    captured: list[list[str]] = []
    codex_home = Path(os.environ[SITE_AI_CODEX_HOME_ENV])
    codex_home.mkdir(mode=0o700)
    (codex_home / "sessions").mkdir(mode=0o700)

    def fake_run(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        captured.append(argv)
        if len(captured) == 1:
            codex_home = Path(env["CODEX_HOME"])
            codex_home.mkdir(parents=True, exist_ok=True)
            (codex_home / "non-session-state.json").write_text(
                "{}\n",
                encoding="utf-8",
            )
            return SimpleNamespace(
                returncode=1,
                stdout="",
                stderr="required MCP server aichiver failed",
            )
        out = Path(argv[argv.index("--output-last-message") + 1])
        out.write_text(
            json.dumps(_valid_build_finish_envelope("startup recovered")),
            encoding="utf-8",
        )
        return SimpleNamespace(
            returncode=0,
            stdout=(
                '{"type":"thread.started","thread_id":"sess-mcp-retry"}\n'
                '{"type":"turn.started"}\n'
                '{"type":"turn.completed"}\n'
            ),
            stderr="",
        )

    monkeypatch.setattr(turn, "run_process_tree", fake_run)

    result = codex_agent_turn(
        phase="build",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=control_envelope_schema(),
    )

    assert len(captured) == 2
    assert captured[0] == captured[1]
    assert [item["kind"] for item in result.metrics["attempts"]] == [
        "fresh",
        "mcp_startup_retry",
    ]
    assert result.metrics["mcp_startup_retry_limit"] == 1
    assert result.metrics["mcp_startup_retry_count"] == 1
    assert result.metrics["mcp_startup_retry_recovered"] is True
    assert result.metrics["stderr_diagnostic_code_counts"] == {
        "required_mcp_unavailable": 1,
    }
    assert result.metrics["model_invoked"] is True


def test_codex_agent_turn_bounds_persistent_required_mcp_startup_failure(
    monkeypatch,
    tmp_path,
) -> None:
    captured: list[list[str]] = []
    codex_home = Path(os.environ[SITE_AI_CODEX_HOME_ENV])
    codex_home.mkdir(mode=0o700)
    (codex_home / "sessions").mkdir(mode=0o700)

    def fake_run(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        captured.append(argv)
        return SimpleNamespace(
            returncode=1,
            stdout="",
            stderr="required MCP server aichiver failed",
        )

    monkeypatch.setattr(turn, "run_process_tree", fake_run)

    with pytest.raises(CodexAgentTurnError, match="failed") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt="explore",
            output_schema=control_envelope_schema(),
        )

    assert len(captured) == 2
    assert raised.value.metrics["attempt_count"] == 2
    assert raised.value.metrics["mcp_startup_retry_count"] == 1
    assert raised.value.metrics["mcp_startup_retry_recovered"] is False
    assert raised.value.metrics["model_invoked"] is False


def test_required_mcp_failure_with_missing_sessions_root_is_not_retried(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    captured: list[list[str]] = []

    def fake_run(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        captured.append(argv)
        return SimpleNamespace(
            returncode=1,
            stdout="",
            stderr="required MCP server aichiver failed",
        )

    monkeypatch.setattr(turn, "run_process_tree", fake_run)

    with pytest.raises(CodexAgentTurnError, match="failed") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt="explore",
            output_schema=control_envelope_schema(),
        )

    assert len(captured) == 1
    assert raised.value.metrics["mcp_startup_retry_count"] == 0
    attempt = raised.value.metrics["attempts"][0]
    assert attempt["codex_session_store_scan_complete"] is False
    assert attempt["codex_session_store_changed"] is False
    assert raised.value.metrics["model_invoked"] is False


def test_required_mcp_failure_with_silent_session_evidence_is_not_retried(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    captured: list[list[str]] = []

    def fake_run(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        captured.append(argv)
        rollout = (
            Path(env["CODEX_HOME"]) / "sessions" / "synthetic" / "rollout-silent.jsonl"
        )
        rollout.parent.mkdir(parents=True, exist_ok=True)
        rollout.write_text("{}\n", encoding="utf-8")
        return SimpleNamespace(
            returncode=1,
            stdout="",
            stderr="required MCP server aichiver failed",
        )

    monkeypatch.setattr(turn, "run_process_tree", fake_run)

    with pytest.raises(CodexAgentTurnError, match="failed") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt="explore",
            output_schema=control_envelope_schema(),
        )

    assert len(captured) == 1
    assert raised.value.metrics["mcp_startup_retry_count"] == 0
    assert raised.value.metrics["codex_session_store_change_count"] == 1
    assert raised.value.metrics["model_invoked"] is True


def test_runtime_snapshot_mutation_is_detected_after_timeout(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    runtime_root = tmp_path / "runtime-reference"
    workspace.mkdir()
    (runtime_root / "src" / "aichiver").mkdir(parents=True)
    runtime_sha256 = "a" * 64
    state = {"valid": True, "calls": []}

    def validate_runtime(root, *, runtime_source_sha256):
        state["calls"].append(runtime_source_sha256)
        if state["valid"] is not True:
            raise ValueError("changed")
        return Path(root).resolve(strict=True)

    def timeout_runner(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        state["valid"] = False
        raise subprocess.TimeoutExpired(
            argv,
            timeout,
            output="",
            stderr="",
        )

    monkeypatch.setattr(
        turn,
        "validated_site_ai_mcp_runtime_root",
        validate_runtime,
    )
    monkeypatch.setattr(turn, "run_process_tree", timeout_runner)

    with pytest.raises(
        CodexAgentTurnError,
        match="runtime source snapshot changed",
    ) as raised:
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=workspace,
            resume_session=None,
            prompt="explore",
            output_schema=control_envelope_schema(),
            mcp_runtime_root=runtime_root,
            mcp_runtime_sha256=runtime_sha256,
        )

    assert state["calls"] == [runtime_sha256, runtime_sha256, runtime_sha256]
    assert raised.value.metrics["mcp_runtime_integrity_failure"] is True
    assert raised.value.metrics["mcp_runtime_integrity_failure_stage"] == "after_spawn"
    assert raised.value.metrics["model_invoked"] is False


def test_two_fresh_required_mcp_startups_survive_first_broker_cleanup(
    monkeypatch,
    tmp_path,
) -> None:
    retired: list[Path] = []
    observations: list[dict[str, object]] = []
    ledgers: list[dict[str, object]] = []

    monkeypatch.setattr(
        turn,
        "audit_codex_rollout",
        lambda *_args, **_kwargs: audit_model_visible_value(""),
    )
    anonymous_root = tmp_path / "anonymous-runtime"
    anonymous_root.mkdir(mode=0o700)
    monkeypatch.setattr(
        native_runtime,
        "site_ai_codex_anonymous_runtime_root",
        lambda: anonymous_root,
    )
    monkeypatch.setattr(
        native_runtime,
        "_prepare_anonymous_codex_native_runtime",
        lambda home, *_args: (
            _TEST_NATIVE_CODEX_HELPER,
            Path(home).parent / "native-runtime",
        ),
    )

    def config_value(argv: list[str], field: str) -> str:
        prefix = f"mcp_servers.{SITE_AI_CODEX_MCP_SERVER}.{field}="
        values = [item[len(prefix) :] for item in argv if item.startswith(prefix)]
        assert len(values) == 1
        return values[0]

    def config_json(argv: list[str], field: str) -> object:
        return json.loads(config_value(argv, field))

    def synthetic_runner(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        assert argv[-1] == "-"
        assert not (len(argv) >= 3 and argv[-3] == "resume")
        for old_socket in retired:
            assert not old_socket.exists()
            assert not old_socket.parent.exists()

        reset = argv.index("mcp_servers={}")
        required = argv.index(f"mcp_servers.{SITE_AI_CODEX_MCP_SERVER}.required=true")
        enabled = argv.index(f"mcp_servers.{SITE_AI_CODEX_MCP_SERVER}.enabled=true")
        assert reset < required
        assert reset < enabled

        command = config_value(argv, "command")
        args = config_json(argv, "args")
        env_names = config_json(argv, "env_vars")
        assert command == sys.executable
        assert args == ["-B", "-m", "aichiver.site_ai.authoring.mcp.server"]
        assert set(env_names) == {
            BROKER_SOCKET_ENV,
            BROKER_TOKEN_ENV,
            SQLALCHEMY_CEXT_RUNTIME_ENV,
            "PYTHONPATH",
        }

        socket_path = Path(env[BROKER_SOCKET_ENV])
        assert socket_path.is_socket()
        child_env = {name: env[name] for name in env_names}
        child = subprocess.run(
            [command, *args],
            input=mcp_stdio_probe._requests(),
            text=True,
            capture_output=True,
            timeout=10,
            cwd=cwd,
            env=child_env,
            check=False,
        )
        assert child.returncode == 0, telemetry._stderr_telemetry(child.stderr)

        responses: dict[int, dict[str, object]] = {}
        for line in child.stdout.splitlines():
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict) and payload.get("id") in {1, 2}:
                responses[int(payload["id"])] = payload
        assert set(responses) == {1, 2}
        initialize = responses[1]["result"]
        assert initialize["protocolVersion"] == mcp_protocol.PROTOCOL_VERSION
        assert initialize["serverInfo"] == mcp_protocol.SERVER_INFO
        tools = tuple(sorted(item["name"] for item in responses[2]["result"]["tools"]))
        assert tools == mcp_stdio_probe._expected_tool_names()

        observations.append(
            {
                "socket": socket_path,
                "home": Path(env["CODEX_HOME"]),
                "token_digest": hashlib.sha256(
                    env[BROKER_TOKEN_ENV].encode()
                ).hexdigest(),
            }
        )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(turn, "run_process_tree", synthetic_runner)

    candidate = tmp_path / "candidate"
    reference = tmp_path / "reference"
    candidate.mkdir()
    reference.mkdir()

    @contextmanager
    def no_database():
        raise AssertionError("handshake must not open a DB scope")
        yield

    failures: list[CodexAgentTurnError] = []
    runtime_root = tmp_path / "runtime-reference"
    runtime_manifest = build_agent_reference_tree(
        Path(__file__).resolve().parents[6],
        runtime_root,
    )
    runtime_sha256 = str(runtime_manifest["sha256"])
    for round_number in (1, 2):
        session_root = anonymous_root / (
            native_runtime.SITE_AI_CODEX_ANONYMOUS_SESSION_PREFIX
            + f"{round_number:032x}"
        )
        workspace = session_root / "workspace"
        codex_home = session_root / "codex-home"
        workspace.mkdir(mode=0o700, parents=True)
        codex_home.mkdir(mode=0o700)
        broker = AuthoringToolBroker(
            session_scope=no_database,
            apex_domain_id=7,
            apex_hostname="synthetic.invalid",
            candidate_knowledge_scope_id="job-test",
            package_path=candidate,
            reference_root=reference,
            approved_knowledge_snapshot=ApprovedKnowledgeSnapshot.empty(),
            usage_binding=f"synthetic-round-{round_number}",
        )

        socket_path: Path | None = None
        with pytest.raises(
            CodexAgentTurnError,
            match="produced no envelope",
        ) as raised:
            with broker.serve() as capability:
                socket_path = capability.socket_path
                codex_agent_turn(
                    phase="build",
                    sandbox="read-only",
                    cwd=workspace,
                    codex_home=codex_home,
                    anonymous_cli_runtime=True,
                    resume_session=None,
                    prompt="synthetic MCP startup only",
                    output_schema=control_envelope_schema(),
                    mcp_env=capability.environment(),
                    mcp_runtime_root=runtime_root,
                    mcp_runtime_sha256=runtime_sha256,
                )

        failures.append(raised.value)
        usage = broker.usage_snapshot()
        ledgers.append(usage)
        assert socket_path is not None
        assert not socket_path.exists()
        assert not socket_path.parent.exists()
        assert usage["state"] == "sealed"
        assert usage["in_flight_tool_calls"] == 0
        assert usage["attempted_tool_calls"] == 0
        retired.append(socket_path)

    assert len(observations) == 2
    assert observations[0]["socket"] != observations[1]["socket"]
    assert observations[0]["home"] != observations[1]["home"]
    assert observations[0]["token_digest"] != observations[1]["token_digest"]
    assert ledgers[0]["ledger_id"] != ledgers[1]["ledger_id"]
    for failure in failures:
        assert failure.metrics["model_invoked"] is False
        assert failure.metrics["anonymous_cli_runtime"] is True
        assert failure.metrics["mcp_runtime_source_pinned"] is True
        assert failure.metrics["mcp_runtime_source_sha256"] == runtime_sha256
        assert "required_mcp_unavailable" not in (
            failure.metrics.get("stderr_diagnostic_code_counts") or {}
        )
