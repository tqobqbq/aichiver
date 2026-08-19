from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from aichiver.site_ai.authoring.agents.codex import (
    native_runtime,
    permissions,
    turn,
)
from aichiver.site_ai.authoring.agents.codex.errors import CodexAgentTurnError
from aichiver.site_ai.authoring.agents.codex.policy import (
    SITE_AI_CODEX_DEFAULT_MODEL,
    SITE_AI_CODEX_DEFAULT_REASONING_EFFORT,
    SITE_AI_CODEX_MODEL,
    SITE_AI_CODEX_SHELL_SNAPSHOT,
    SITE_AI_CODEX_UNIFIED_EXEC,
)
from aichiver.site_ai.authoring.agents.codex.permissions import (
    SITE_AI_CODEX_MCP_SERVER,
    SITE_AI_CODEX_PERMISSION_PROFILE,
    SITE_AI_CODEX_PERMISSION_RUNTIME,
)
from aichiver.site_ai.authoring.agents.codex.turn import codex_agent_turn
from aichiver.site_ai.authoring.agents.lease import control_envelope_schema
from aichiver.site_ai.authoring.tools.catalog import BUILD_DIRECT_TOOL_NAMES
from aichiver.site_ai.authoring.visibility.scan import (
    audit_model_visible_value,
)
from tests.unit.site_ai.authoring.agents.codex.support import (
    _TEST_NATIVE_CODEX_HELPER,
    _TEST_PERMISSION_PROFILE,
    _config_values,
    _fake_run_factory,
    _valid_build_finish_envelope,
)


def test_codex_turn_blocks_host_only_forbidden_value_before_model_launch(
    monkeypatch,
    tmp_path,
) -> None:
    codex_home = tmp_path.parent / f".{tmp_path.name}-host-only-home"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text("", encoding="utf-8")
    proxy_url = "http://audit_user:never-expose@proxy.invalid:8080"
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        lambda *_args, **_kwargs: pytest.fail("provider must not start"),
    )

    with pytest.raises(
        CodexAgentTurnError, match="model-visible leakage gate"
    ) as raised:
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt=proxy_url,
            output_schema=control_envelope_schema(),
            codex_home=codex_home,
            host_only_forbidden_values={
                "AICHIVER_PROXY_URL_0": proxy_url,
            },
        )

    assert raised.value.metrics["model_invoked"] is False
    audit = raised.value.metrics["model_visible_leakage_audit"]
    assert audit["passed"] is False
    assert audit["detector_counts"]["exact_forbidden_literal"] >= 1
    serialized = json.dumps(raised.value.metrics, ensure_ascii=False)
    assert proxy_url not in str(raised.value)
    assert proxy_url not in serialized
    assert "never-expose" not in serialized


def test_codex_agent_turn_requires_rollout_only_for_an_accepted_terminal(
    monkeypatch,
    tmp_path,
) -> None:
    audit_modes: list[bool] = []

    def passing_audit(_codex_home, _session_id, **kwargs):
        audit_modes.append(bool(kwargs.get("required")))
        return audit_model_visible_value("")

    monkeypatch.setattr(turn, "audit_codex_rollout", passing_audit)
    captured: dict = {}
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        _fake_run_factory(captured, _valid_build_finish_envelope()),
    )

    result = codex_agent_turn(
        phase="build",
        sandbox="workspace-write",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=control_envelope_schema(),
    )

    assert result.envelope.action == "finish"
    assert audit_modes == [False, True]

    audit_modes.clear()

    def no_envelope(
        _argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        return SimpleNamespace(returncode=0, stdout="", stderr="provider ended")

    monkeypatch.setattr(turn, "run_process_tree", no_envelope)
    with pytest.raises(CodexAgentTurnError, match="produced no envelope"):
        codex_agent_turn(
            phase="build",
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session=None,
            prompt="explore",
            output_schema=control_envelope_schema(),
        )

    assert audit_modes == [False]


def test_codex_agent_turn_rejects_a_terminal_without_a_canonical_rollout(
    monkeypatch,
    tmp_path,
) -> None:
    captured: dict = {}
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        _fake_run_factory(
            captured,
            _valid_build_finish_envelope(),
            session_event="",
        ),
    )

    with pytest.raises(
        CodexAgentTurnError,
        match=r"model-visible leakage gate failed: .*categories=scan_unavailable",
    ) as raised:
        codex_agent_turn(
            phase="build",
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session=None,
            prompt="explore",
            output_schema=control_envelope_schema(),
        )

    assert raised.value.metrics["model_invoked"] is True
    assert raised.value.metrics["model_visible_rollout_audit"]["category_counts"] == {
        "scan_unavailable": 1
    }


def test_codex_agent_turn_starts_a_fresh_build(monkeypatch, tmp_path) -> None:
    captured: dict = {}
    monkeypatch.delenv("AICHIVER_LLM_CLI_TIMEOUT_SECONDS", raising=False)
    output_schema = control_envelope_schema()
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        _fake_run_factory(captured, _valid_build_finish_envelope()),
    )

    result = codex_agent_turn(
        phase="build",
        sandbox="workspace-write",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=output_schema,
    )

    assert result.envelope.action == "finish"
    assert result.envelope.payload_json == "{}"
    assert result.session_id == "sess-7"
    argv = captured["argvs"][0]
    assert argv[:2] == ["codex", "exec"]
    assert "--strict-config" in argv
    assert "--skip-git-repo-check" in argv
    assert "resume" not in argv
    assert "--sandbox" not in argv
    assert "--add-dir" not in argv
    assert 'approval_policy="never"' in argv
    assert argv[argv.index("--cd") + 1] == str(tmp_path)
    assert captured["cwds"] == [str(tmp_path)]
    assert captured["timeouts"] == [None]
    assert "PWD" not in captured["envs"][0]
    assert "OLDPWD" not in captured["envs"][0]
    assert argv[argv.index("-m") + 1] == SITE_AI_CODEX_MODEL
    assert f'model_reasoning_effort="{SITE_AI_CODEX_DEFAULT_REASONING_EFFORT}"' in argv
    assert argv[argv.index("--enable") + 1] == "unified_exec"
    assert any(
        argv[index : index + 2] == ["--enable", "hooks"]
        for index in range(len(argv) - 1)
    )
    assert not any(
        argv[index : index + 2] == ["--enable", "apps"]
        for index in range(len(argv) - 1)
    )
    assert any(
        argv[index : index + 2] == ["--disable", "apps"]
        for index in range(len(argv) - 1)
    )
    assert "--dangerously-bypass-hook-trust" in argv
    assert argv[argv.index("--disable") + 1] == "shell_snapshot"
    for feature in permissions.SITE_AI_CODEX_DISABLED_FEATURES:
        assert any(
            argv[index : index + 2] == ["--disable", feature]
            for index in range(len(argv) - 1)
        )
    assert argv[-1] == "-"
    config_values = _config_values(argv)
    assert f'default_permissions="{_TEST_PERMISSION_PROFILE}"' in config_values
    permission_config = next(
        value
        for value in config_values
        if value.startswith(f"permissions.{_TEST_PERMISSION_PROFILE}=")
    )
    assert '":minimal"="read"' in permission_config
    assert '":workspace_roots"="write"' in permission_config
    assert '"/etc"="deny"' in permission_config
    assert '"/proc"="deny"' in permission_config
    assert f'"{_TEST_NATIVE_CODEX_HELPER}"="read"' in permission_config
    assert (
        f'"{_TEST_NATIVE_CODEX_HELPER.with_name(native_runtime.SITE_AI_CODEX_CODE_MODE_HOST)}"="read"'
        in permission_config
    )
    assert "network={enabled=false}" in permission_config
    assert 'web_search="live"' in config_values
    assert "apps._default.enabled=false" in config_values
    assert 'apps._default.default_tools_approval_mode="writes"' in config_values
    assert "apps._default.destructive_enabled=false" in config_values
    assert "apps._default.open_world_enabled=false" in config_values
    assert "skills.bundled.enabled=false" in config_values
    assert "skills.include_instructions=false" in config_values
    assert "orchestrator.skills.enabled=false" in config_values
    assert "memories.use_memories=false" in config_values
    assert "memories.generate_memories=false" in config_values
    hook_config = next(
        value for value in config_values if value.startswith("hooks.PreToolUse=")
    )
    assert 'matcher="*"' in hook_config
    assert "-B -m aichiver.site_ai.authoring.agents.codex.permissions" in hook_config
    mcp_reset_index = argv.index("mcp_servers={}")
    mcp_configs = [value for value in config_values if value.startswith("mcp_servers")]
    assert mcp_configs[0] == "mcp_servers={}"
    assert all(
        value == "mcp_servers={}"
        or value.startswith(f"mcp_servers.{SITE_AI_CODEX_MCP_SERVER}.")
        for value in mcp_configs
    )
    assert all(argv.index(value) > mcp_reset_index for value in mcp_configs[1:])
    assert result.metrics["model"] == SITE_AI_CODEX_DEFAULT_MODEL
    assert result.metrics["anonymous_cli_runtime"] is False
    assert result.metrics["model_selection_source"] == "default"
    assert result.metrics["reasoning_effort"] == SITE_AI_CODEX_DEFAULT_REASONING_EFFORT
    assert result.metrics["reasoning_effort_selection_source"] == "default"
    assert result.metrics["model_policy"]["fallback_policy"]["automatic_retry"] is False
    assert result.metrics["unified_exec_enabled"] is SITE_AI_CODEX_UNIFIED_EXEC is True
    assert (
        result.metrics["shell_snapshot_enabled"]
        is SITE_AI_CODEX_SHELL_SNAPSHOT
        is False
    )
    assert result.metrics["mcp_tool_transport"] == "unified_exec"
    assert result.metrics["native_tool_guard_enabled"] is True
    assert result.metrics["native_tool_guard_profile"] == (
        permissions.SITE_AI_CODEX_TOOL_GUARD_PROFILE
    )
    assert result.metrics["native_tool_guard_mode"] == "fresh"
    assert result.metrics["native_tool_guard_allowed_local_tools"] == [
        "exec",
        "web_search",
    ]
    assert result.metrics["native_tool_guard_mcp_tools"] == [
        f"mcp__aichiver__{name}" for name in BUILD_DIRECT_TOOL_NAMES
    ]
    assert result.metrics["native_tool_guard_allowed_prefixes"] == ["mcp__aichiver__"]
    assert result.metrics["permission_profile"] == SITE_AI_CODEX_PERMISSION_PROFILE
    assert result.metrics["permission_profile_instance_randomized"] is True
    assert result.metrics["permission_runtime"] == SITE_AI_CODEX_PERMISSION_RUNTIME
    assert result.metrics["workspace_access"] == "write"
    assert result.metrics["direct_network_enabled"] is False
    assert result.metrics["rtk_guide_readable"] is False
    assert result.metrics["registered_mcp_servers"] == [SITE_AI_CODEX_MCP_SERVER]
    assert result.metrics["isolated_codex_home"] is True
    assert result.metrics["web_search_enabled"] is True
    assert result.metrics["web_search_mode"] == "live"
    assert result.metrics["apps_enabled"] is False
    assert result.metrics["apps_default_tools_approval_mode"] == "writes"
    assert result.metrics["apps_destructive_enabled"] is False
    assert result.metrics["apps_open_world_enabled"] is False
    assert result.metrics["apps_annotated_write_actions_require_approval"] is False
    assert result.metrics["apps_noninteractive_annotated_write_fail_closed"] is True
    assert result.metrics["external_plugins_enabled_by_launch_config"] is False
    assert result.metrics["external_user_skills_enabled_by_launch_config"] is False
    assert result.metrics["bundled_skills_enabled"] is False
    assert result.metrics["skill_instructions_included"] is False
    assert result.metrics["orchestrator_skills_enabled"] is False
    assert (
        result.metrics["external_user_instructions_enabled_by_launch_config"] is False
    )
    assert result.metrics["external_user_hooks_enabled_by_launch_config"] is False
    assert result.metrics["external_world_state_observation"] == "not_observed"
    assert result.metrics["disabled_optional_features"] == list(
        permissions.SITE_AI_CODEX_DISABLED_FEATURES
    )
    assert result.metrics["timeout_seconds"] is None
    assert result.metrics["model_invoked"] is True
    assert result.metrics["output_schema_bytes"] > 0
    assert "output_schema_sha256" not in result.metrics
    assert result.metrics["final_message_bytes"] > 0
    assert "final_message_sha256" not in result.metrics
    assert captured["schemas"] == [output_schema]
    assert set(captured["schemas"][0]["properties"]) == {
        "action",
        "reason",
        "payload_json",
    }


def test_codex_agent_turn_forwards_authoring_handoff_to_every_cli_attempt(
    monkeypatch,
    tmp_path,
) -> None:
    captured: dict = {}
    handoff = object()
    cgroup_root = tmp_path / "delegated-cgroup"
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        _fake_run_factory(captured, _valid_build_finish_envelope()),
    )

    codex_agent_turn(
        phase="build",
        sandbox="workspace-write",
        cwd=tmp_path,
        resume_session=None,
        prompt="author",
        output_schema=control_envelope_schema(),
        authoring_handoff=handoff,  # type: ignore[arg-type]
        authoring_cgroup_root=cgroup_root,
    )

    assert captured["authoring_handoffs"] == [handoff]
    assert captured["authoring_cgroup_roots"] == [cgroup_root]


def test_codex_agent_turn_build_resumes_session(monkeypatch, tmp_path) -> None:
    captured: dict = {}
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        _fake_run_factory(
            captured,
            _valid_build_finish_envelope(),
            session_event="",
        ),
    )

    result = codex_agent_turn(
        phase="build",
        sandbox="workspace-write",
        cwd=tmp_path,
        resume_session="sess-7",
        prompt="edit",
        output_schema=control_envelope_schema(),
    )

    assert result.envelope.action == "finish"
    # No session event emitted -> fall back to the resumed id.
    assert result.session_id == "sess-7"
    argv = captured["argvs"][0]
    resume_index = argv.index("resume")
    assert argv[:2] == ["codex", "exec"]
    assert argv[resume_index + 1] == "sess-7"
    assert argv[resume_index + 2] == "-"
    assert "--sandbox" not in argv
    assert argv.index("--cd") < resume_index
    assert result.metrics["workspace_access"] == "write"


def test_codex_agent_turn_resume_failure_never_opens_a_fresh_session(
    monkeypatch,
    tmp_path,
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
        return SimpleNamespace(returncode=0, stdout="", stderr="resume unsupported")

    monkeypatch.setattr(turn, "run_process_tree", fake_run)

    with pytest.raises(CodexAgentTurnError, match="produced no envelope") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session="sess-7",
            prompt="continue",
            output_schema=control_envelope_schema(),
            model="gpt-5.6-terra",
        )

    assert len(captured) == 1
    assert captured[0][-3:] == ["resume", "sess-7", "-"]
    assert captured[0][captured[0].index("-m") + 1] == "gpt-5.6-terra"
    assert raised.value.metrics["resume_attempted"] is True
