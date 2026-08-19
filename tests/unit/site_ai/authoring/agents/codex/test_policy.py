from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from aichiver.site_ai.authoring.agents.codex import turn
from aichiver.site_ai.authoring.agents.codex.errors import CodexAgentTurnError
from aichiver.site_ai.authoring.agents.codex.policy import (
    SITE_AI_CODEX_ALLOWED_MODELS,
    SITE_AI_CODEX_ALLOWED_REASONING_EFFORTS,
    SITE_AI_CODEX_DEFAULT_MODEL,
    SITE_AI_CODEX_INCOMPLETE_RESUME_LIMIT,
    SITE_AI_CODEX_INCOMPLETE_RESUME_LIMIT_ENV,
    SITE_AI_CODEX_MODEL_ENV,
    SITE_AI_CODEX_REASONING_EFFORT_ENV,
    SITE_AI_CODEX_REASONING_EFFORTS_BY_MODEL,
    site_ai_codex_model_policy,
)
from aichiver.site_ai.authoring.agents.codex.turn import codex_agent_turn
from aichiver.site_ai.authoring.agents.lease import control_envelope_schema
from tests.unit.site_ai.authoring.agents.codex.support import (
    _fake_run_factory,
    _valid_build_finish_envelope,
)


def test_codex_agent_turn_uses_explicit_environment_timeout(
    monkeypatch,
    tmp_path,
) -> None:
    captured: dict = {}
    monkeypatch.setenv("AICHIVER_LLM_CLI_TIMEOUT_SECONDS", "12.5")
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        _fake_run_factory(
            captured,
            _valid_build_finish_envelope("done"),
        ),
    )

    result = codex_agent_turn(
        phase="build",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=control_envelope_schema(),
    )

    assert captured["timeouts"] == [12.5]
    assert result.metrics["timeout_seconds"] == 12.5


def test_codex_agent_turn_argument_timeout_overrides_environment(
    monkeypatch,
    tmp_path,
) -> None:
    captured: dict = {}
    monkeypatch.setenv("AICHIVER_LLM_CLI_TIMEOUT_SECONDS", "12.5")
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        _fake_run_factory(
            captured,
            _valid_build_finish_envelope("done"),
        ),
    )

    result = codex_agent_turn(
        phase="build",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=control_envelope_schema(),
        timeout=3.0,
    )

    assert captured["timeouts"] == [3.0]
    assert result.metrics["timeout_seconds"] == 3.0


@pytest.mark.parametrize("raw_timeout", ["0", "-1", "nan", "inf", "invalid"])
def test_codex_agent_turn_rejects_invalid_environment_timeout(
    monkeypatch,
    tmp_path,
    raw_timeout,
) -> None:
    monkeypatch.setenv("AICHIVER_LLM_CLI_TIMEOUT_SECONDS", raw_timeout)

    with pytest.raises(CodexAgentTurnError, match="finite number greater than zero"):
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt="explore",
            output_schema=control_envelope_schema(),
        )


def test_codex_agent_turn_honors_the_bounded_continuation_limit_from_env(
    monkeypatch,
    tmp_path,
) -> None:
    captured: list[dict[str, object]] = []
    monkeypatch.setenv(SITE_AI_CODEX_INCOMPLETE_RESUME_LIMIT_ENV, "2")

    def fake_run(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        captured.append({"argv": argv, "env": env})
        return SimpleNamespace(
            returncode=0,
            stdout=(
                '{"type":"thread.started","thread_id":"sess-9"}\n'
                f'{{"type":"item.completed","item":{{"id":"tool-{len(captured)}","type":"mcp_tool_call","name":"inspect_apex_evidence"}}}}\n'
            ),
            stderr="",
        )

    monkeypatch.setattr(turn, "run_process_tree", fake_run)

    with pytest.raises(CodexAgentTurnError, match="produced no envelope") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session=None,
            prompt="build autonomously",
            output_schema=control_envelope_schema(),
            allow_incomplete_resume=True,
        )

    assert len(captured) == 3
    assert all(item["argv"][-3:] == ["resume", "sess-9", "-"] for item in captured[1:])
    assert all(
        item["argv"][item["argv"].index("-m") + 1] == SITE_AI_CODEX_DEFAULT_MODEL
        for item in captured
    )
    assert all(
        SITE_AI_CODEX_INCOMPLETE_RESUME_LIMIT_ENV not in item["env"]
        for item in captured
    )
    assert raised.value.metrics["same_session_continuation_count"] == 2
    assert raised.value.metrics["same_session_continuation_limit"] == 2
    assert raised.value.metrics["same_session_continuation_limit_reached"] is True
    assert (
        raised.value.metrics["same_session_continuation_stop_reason"] == "limit_reached"
    )


def test_codex_agent_turn_defaults_to_unbounded_progress_continuation(
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.delenv(SITE_AI_CODEX_INCOMPLETE_RESUME_LIMIT_ENV, raising=False)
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
        out = Path(argv[argv.index("--output-last-message") + 1])
        if len(captured) >= 6:
            out.write_text(
                json.dumps(
                    {
                        "action": "finish",
                        "reason": "completed after extended continuation",
                        "payload_json": "{}",
                    }
                ),
                encoding="utf-8",
            )
        return SimpleNamespace(
            returncode=0,
            stdout=(
                '{"type":"thread.started","thread_id":"sess-9"}\n'
                f'{{"type":"item.completed","item":{{"id":"tool-{len(captured)}","type":"mcp_tool_call","name":"inspect_apex_evidence"}}}}\n'
                if len(captured) < 6
                else ""
            ),
            stderr="",
        )

    monkeypatch.setattr(turn, "run_process_tree", fake_run)

    result = codex_agent_turn(
        phase="build",
        sandbox="workspace-write",
        cwd=tmp_path,
        resume_session=None,
        prompt="build autonomously",
        output_schema=control_envelope_schema(),
        allow_incomplete_resume=True,
    )

    assert len(captured) == 6
    assert result.metrics["same_session_continuation_count"] == 5
    assert result.metrics["same_session_continuation_limit"] is None
    assert result.metrics["same_session_continuation_stop_reason"] == "envelope_emitted"
    assert SITE_AI_CODEX_INCOMPLETE_RESUME_LIMIT is None


@pytest.mark.parametrize(
    ("model", "allowed_fallbacks"),
    [
        ("gpt-5.6-luna", ["gpt-5.6-terra", "gpt-5.6-sol"]),
        ("gpt-5.6-terra", ["gpt-5.6-sol"]),
        ("gpt-5.6-sol", []),
    ],
)
def test_site_ai_codex_model_policy_reports_only_ordered_fresh_run_successors(
    model: str,
    allowed_fallbacks: list[str],
) -> None:
    assert site_ai_codex_model_policy(model)["fallback_policy"] == {
        "mode": "explicit_new_run_only",
        "automatic_retry": False,
        "allowed_alternatives": allowed_fallbacks,
    }


@pytest.mark.parametrize(
    ("model", "reasoning_effort", "allowed_alternatives"),
    [
        (
            model,
            effort,
            list(efforts[index + 1 :]),
        )
        for model, efforts in SITE_AI_CODEX_REASONING_EFFORTS_BY_MODEL.items()
        for index, effort in enumerate(efforts)
    ],
)
def test_site_ai_codex_model_policy_accepts_every_supported_matrix_pair(
    model: str,
    reasoning_effort: str,
    allowed_alternatives: list[str],
) -> None:
    policy = site_ai_codex_model_policy(
        model,
        reasoning_effort,
    )

    assert policy["reasoning_effort"] == reasoning_effort
    assert policy["reasoning_effort_selection_source"] == "argument"
    assert policy["reasoning_effort_selection_valid"] is True
    assert policy["allowed_reasoning_efforts"] == list(
        SITE_AI_CODEX_REASONING_EFFORTS_BY_MODEL[model]
    )
    assert policy["reasoning_effort_policy"] == {
        "mode": "explicit_new_run_only",
        "fixed_for_run": True,
        "automatic_retry": False,
        "allowed_alternatives": allowed_alternatives,
    }


def test_site_ai_codex_model_policy_rejects_luna_ultra() -> None:
    policy = site_ai_codex_model_policy("gpt-5.6-luna", "ultra")

    assert policy["reasoning_effort_selection_valid"] is False
    assert policy["allowed_reasoning_efforts"] == [
        "low",
        "medium",
        "high",
        "xhigh",
        "max",
    ]
    assert policy["reasoning_effort_policy"]["allowed_alternatives"] == []


@pytest.mark.parametrize("model", ["gpt-5.6-terra", "gpt-5.6-sol"])
def test_codex_agent_turn_accepts_explicit_allowlisted_models(
    monkeypatch, tmp_path, model
) -> None:
    captured: dict = {}
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        _fake_run_factory(captured, _valid_build_finish_envelope("x")),
    )

    result = codex_agent_turn(
        phase="build",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=control_envelope_schema(),
        model=model,
    )

    assert captured["argvs"][0][captured["argvs"][0].index("-m") + 1] == model
    assert result.metrics["model"] == model
    assert result.metrics["model_selection_source"] == "argument"
    assert result.metrics["model_policy"]["allowed_models"] == list(
        SITE_AI_CODEX_ALLOWED_MODELS
    )


def test_codex_agent_turn_uses_only_the_dedicated_model_environment(
    monkeypatch, tmp_path
) -> None:
    captured: dict = {}
    monkeypatch.setenv("AICHIVER_CODEX_MODEL", "untrusted-legacy-model")
    monkeypatch.setenv(SITE_AI_CODEX_MODEL_ENV, "gpt-5.6-terra")
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        _fake_run_factory(captured, _valid_build_finish_envelope("x")),
    )

    result = codex_agent_turn(
        phase="build",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=control_envelope_schema(),
    )

    argv = captured["argvs"][0]
    assert argv[argv.index("-m") + 1] == "gpt-5.6-terra"
    assert result.metrics["model_selection_source"] == "environment"


@pytest.mark.parametrize("reasoning_effort", SITE_AI_CODEX_ALLOWED_REASONING_EFFORTS)
def test_codex_agent_turn_uses_explicit_reasoning_effort(
    monkeypatch,
    tmp_path,
    reasoning_effort,
) -> None:
    captured: dict = {}
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        _fake_run_factory(
            captured,
            _valid_build_finish_envelope("x"),
        ),
    )

    result = codex_agent_turn(
        phase="build",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=control_envelope_schema(),
        model="gpt-5.6-terra",
        reasoning_effort=reasoning_effort,
    )

    argv = captured["argvs"][0]
    assert f'model_reasoning_effort="{reasoning_effort}"' in argv
    assert result.metrics["model"] == "gpt-5.6-terra"
    assert result.metrics["reasoning_effort"] == reasoning_effort
    assert result.metrics["reasoning_effort_selection_source"] == "argument"


def test_codex_agent_turn_uses_only_dedicated_reasoning_effort_environment(
    monkeypatch,
    tmp_path,
) -> None:
    captured: dict = {}
    monkeypatch.setenv("AICHIVER_CODEX_REASONING_EFFORT", "low")
    monkeypatch.setenv(SITE_AI_CODEX_REASONING_EFFORT_ENV, "high")
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        _fake_run_factory(
            captured,
            _valid_build_finish_envelope("x"),
        ),
    )

    result = codex_agent_turn(
        phase="build",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=control_envelope_schema(),
    )

    assert 'model_reasoning_effort="high"' in captured["argvs"][0]
    assert result.metrics["reasoning_effort"] == "high"
    assert result.metrics["reasoning_effort_selection_source"] == "environment"


def test_codex_agent_turn_rejects_arbitrary_model_and_reasoning_overrides(
    monkeypatch, tmp_path
) -> None:
    with pytest.raises(CodexAgentTurnError, match="unsupported site-ai Codex model"):
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt="explore",
            output_schema=control_envelope_schema(),
            model="gpt-5.6-unknown",
        )
    for override in (
        'approval_policy="on-request"',
        'default_permissions="danger"',
        "features.unified_exec=false",
        'model="gpt-5.6-terra"',
        "model_reasoning_effort=low",
        "permissions.site_ai={network={enabled=true}}",
        'sandbox_mode="danger-full-access"',
        "sandbox_workspace_write.network_access=true",
        "features.shell_snapshot=true",
        "features.use_legacy_landlock=true",
        "use_legacy_landlock=true",
        'mcp_servers.untrusted.command="/bin/true"',
        'developer_instructions="unsafe"',
        "hooks={}",
        'model_provider="unsafe"',
        'model_providers.unsafe={base_url="https://unsafe.invalid"}',
        "features.browser_use=true",
        "features.plugins=true",
        'service_tier="fast"',
        'web_search="live"',
        "unknown_setting=true",
        "shell_environment_policy.exclude=[]",
    ):
        with pytest.raises(CodexAgentTurnError, match="protected settings are fixed"):
            codex_agent_turn(
                phase="build",
                sandbox="read-only",
                cwd=tmp_path,
                resume_session=None,
                prompt="explore",
                output_schema=control_envelope_schema(),
                config_overrides=[override],
            )

    monkeypatch.setenv(SITE_AI_CODEX_MODEL_ENV, "gpt-5.6-unknown")
    with pytest.raises(CodexAgentTurnError, match="unsupported site-ai Codex model"):
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt="explore",
            output_schema=control_envelope_schema(),
        )

    monkeypatch.setenv(SITE_AI_CODEX_MODEL_ENV, "gpt-5.6-luna")
    monkeypatch.setenv(SITE_AI_CODEX_REASONING_EFFORT_ENV, "extreme")
    with pytest.raises(
        CodexAgentTurnError,
        match="unsupported site-ai Codex reasoning effort",
    ):
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt="explore",
            output_schema=control_envelope_schema(),
        )

    monkeypatch.setenv(SITE_AI_CODEX_REASONING_EFFORT_ENV, "ultra")
    with pytest.raises(
        CodexAgentTurnError,
        match=r"'ultra' for model 'gpt-5\.6-luna'",
    ):
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt="explore",
            output_schema=control_envelope_schema(),
        )


def test_codex_agent_turn_never_retries_with_another_model(
    monkeypatch, tmp_path
) -> None:
    captured: list[list[str]] = []

    def unavailable(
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
            stderr=(
                "selected model unavailable through "
                "http://private-user:private-pass@172.27.176.1:10808"
            ),
        )

    monkeypatch.setattr(turn, "run_process_tree", unavailable)

    with pytest.raises(CodexAgentTurnError) as raised:
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt="explore",
            output_schema=control_envelope_schema(),
            model="gpt-5.6-terra",
            reasoning_effort="max",
        )

    assert len(captured) == 1
    assert [argv[argv.index("-m") + 1] for argv in captured] == ["gpt-5.6-terra"]
    assert [
        next(item for item in argv if item.startswith("model_reasoning_effort="))
        for argv in captured
    ] == ['model_reasoning_effort="max"']
    assert raised.value.metrics["model"] == "gpt-5.6-terra"
    assert raised.value.metrics["reasoning_effort"] == "max"
    assert raised.value.metrics["model_invoked"] is False
    assert raised.value.metrics["unified_exec_enabled"] is True
    assert raised.value.metrics["mcp_tool_transport"] == "unified_exec"
    assert "172.27.176.1" not in str(raised.value)
    assert "10808" not in str(raised.value)
    assert "private-pass" not in str(raised.value)
    assert "prompt_sha256" not in raised.value.metrics
    assert raised.value.metrics["model_policy"]["fallback_policy"] == {
        "mode": "explicit_new_run_only",
        "automatic_retry": False,
        "allowed_alternatives": ["gpt-5.6-sol"],
    }
