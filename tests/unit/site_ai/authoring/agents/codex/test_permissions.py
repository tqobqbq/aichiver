from __future__ import annotations

import json
import os
import shlex
from pathlib import Path
from types import SimpleNamespace

import pytest

from aichiver.runtime_safety import (
    SQLALCHEMY_CEXT_RUNTIME_DISABLED,
    SQLALCHEMY_CEXT_RUNTIME_ENV,
)
from aichiver.site_ai.authoring.agents.codex import (
    home,
    native_runtime,
    permissions,
    turn,
)
from aichiver.site_ai.authoring.agents.codex.errors import CodexAgentTurnError
from aichiver.site_ai.authoring.agents.codex.permissions import (
    SITE_AI_CODEX_PERMISSION_PROFILE,
)
from aichiver.site_ai.authoring.agents.codex.turn import codex_agent_turn
from aichiver.site_ai.authoring.agents.lease import control_envelope_schema
from aichiver.site_ai.authoring.mcp.runtime import (
    BROKER_SOCKET_ENV,
    BROKER_TOKEN_ENV,
    site_ai_mcp_pythonpath,
)
from aichiver.site_ai.authoring.tools.catalog import (
    VALIDATION_REVISION_DIRECT_TOOL_NAMES,
)
from tests.unit.site_ai.authoring.agents.codex.support import (
    _REAL_ASSERT_EFFECTIVE_MCP_SURFACE,
    _TEST_NATIVE_CODEX_HELPER,
    _config_values,
    _fake_run_factory,
    _valid_build_finish_envelope,
)


@pytest.mark.parametrize(
    ("sandbox", "workspace_access"),
    (("read-only", "read"), ("workspace-write", "write")),
)
def test_codex_permission_profile_is_minimal_and_path_scoped(
    sandbox,
    workspace_access,
) -> None:
    config, audit = permissions._site_ai_codex_permission_profile_config(
        sandbox=sandbox,
        native_helper=Path("/opt/codex/native/codex"),
        rtk_path=Path("/root/.codex/RTK.md"),
        discover_rtk=False,
        profile_name=SITE_AI_CODEX_PERMISSION_PROFILE,
    )

    assert config.startswith(f"permissions.{SITE_AI_CODEX_PERMISSION_PROFILE}=")
    assert '":minimal"="read"' in config
    assert f'":workspace_roots"="{workspace_access}"' in config
    assert '"/etc"="deny"' in config
    assert '"/proc"="deny"' in config
    assert '"/opt/codex/native/codex"="read"' in config
    assert '"/opt/codex/native/codex-code-mode-host"="read"' in config
    assert '"/opt/codex/codex-resources/zsh/bin/zsh"="read"' in config
    assert '"/root/.codex/RTK.md"="read"' in config
    assert "network={enabled=false}" in config
    assert "config.toml" not in config
    assert "auth.json" not in config
    assert audit["workspace_access"] == workspace_access
    assert audit["native_codex_helper_readable"] is True
    assert audit["native_code_mode_host_readable"] is True
    assert audit["native_zsh_readable"] is True
    assert audit["native_runtime_model_access"] == "exact_files_read_only"
    assert audit["proc_model_access"] == "private_namespace_scrubbed"
    assert audit["rtk_guide_readable"] is True
    assert audit["direct_network_enabled"] is False
    assert audit["additional_read_paths"] == 0


def test_codex_permission_profile_can_expose_explicit_cli_authoring_inputs(
    tmp_path: Path,
) -> None:
    packfiles = tmp_path / "packfiles"
    packfiles.mkdir()
    config, audit = permissions._site_ai_codex_permission_profile_config(
        sandbox="workspace-write",
        native_helper=Path("/opt/codex/native/codex"),
        rtk_path=None,
        discover_rtk=False,
        profile_name=SITE_AI_CODEX_PERMISSION_PROFILE,
        network_enabled=True,
        additional_read_paths=(packfiles,),
    )

    assert "network={enabled=true}" in config
    assert f'{json.dumps(str(packfiles.resolve()))}="read"' in config
    assert audit["direct_network_enabled"] is True
    assert audit["additional_read_paths"] == 1


def test_effective_mcp_probe_rejects_same_name_transport_residue() -> None:
    responses = iter(
        (
            [
                {
                    "name": "aichiver",
                }
            ],
            {
                "name": "aichiver",
                "enabled": True,
                "disabled_reason": None,
                "transport": {
                    "type": "stdio",
                    "command": "/usr/bin/python3",
                    "args": ["-B", "-m", "aichiver.site_ai.authoring.mcp.server"],
                    "env": {"INJECTED": "value"},
                    "env_vars": [],
                    "cwd": None,
                },
                "enabled_tools": None,
                "disabled_tools": None,
                "startup_timeout_sec": None,
                "tool_timeout_sec": None,
            },
        )
    )

    def runner(_argv, **_kwargs):
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps(next(responses)),
            stderr="",
        )

    with pytest.raises(
        CodexAgentTurnError, match="effective MCP surface is not isolated"
    ):
        _REAL_ASSERT_EFFECTIVE_MCP_SURFACE(
            native_helper=Path("/opt/codex"),
            exec_argv=["codex", "exec", "-c", "mcp_servers={}"],
            run_env={"CODEX_HOME": "/isolated"},
            expected_command="/usr/bin/python3",
            expected_args=["-B", "-m", "aichiver.site_ai.authoring.mcp.server"],
            expected_env_names=[],
            runner=runner,
        )


def test_codex_agent_turn_validation_revision_uses_bounded_capabilities(
    monkeypatch,
    tmp_path,
) -> None:
    captured: dict = {}
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        _fake_run_factory(captured, _valid_build_finish_envelope()),
    )
    turn_kwargs = {
        "phase": "build",
        "sandbox": "workspace-write",
        "cwd": tmp_path,
        "resume_session": None,
        "prompt": "repair the validated draft",
        "output_schema": control_envelope_schema(),
    }

    fresh = codex_agent_turn(**turn_kwargs)
    validation = codex_agent_turn(**turn_kwargs, validation_revision=True)

    fresh_argv, validation_argv = captured["argvs"]
    assert "--strict-config" in validation_argv
    assert any(
        validation_argv[index : index + 2] == ["--enable", "hooks"]
        for index in range(len(validation_argv) - 1)
    )
    for candidate_argv in (fresh_argv, validation_argv):
        assert any(
            candidate_argv[index : index + 2] == ["--disable", "apps"]
            for index in range(len(candidate_argv) - 1)
        )
        assert not any(
            candidate_argv[index : index + 2] == ["--enable", "apps"]
            for index in range(len(candidate_argv) - 1)
        )
        candidate_config = _config_values(candidate_argv)
        assert "apps._default.enabled=false" in candidate_config
        assert "apps._default.open_world_enabled=false" in candidate_config
    validation_config = _config_values(validation_argv)
    assert 'web_search="disabled"' in validation_config
    assert "apps._default.enabled=false" in validation_config
    assert "apps._default.open_world_enabled=false" in validation_config
    validation_hook = next(
        value for value in validation_config if value.startswith("hooks.PreToolUse=")
    )
    assert (
        "-B -m aichiver.site_ai.authoring.agents.codex.permissions validation"
        in validation_hook
    )
    fresh_hook = next(
        value
        for value in _config_values(fresh_argv)
        if value.startswith("hooks.PreToolUse=")
    )
    assert (
        "-B -m aichiver.site_ai.authoring.agents.codex.permissions fresh" in fresh_hook
    )

    metrics = validation.metrics
    assert metrics["validation_revision_capability_profile"] == "bounded_repair"
    assert metrics["web_search_enabled"] is False
    assert metrics["web_search_mode"] == "disabled"
    assert metrics["apps_enabled"] is False
    assert metrics["apps_open_world_enabled"] is False
    assert metrics["native_tool_guard_mode"] == "validation"
    assert metrics["native_tool_guard_allowed_local_tools"] == ["exec"]
    assert metrics["native_tool_guard_mcp_tools"] == [
        f"mcp__aichiver__{name}" for name in VALIDATION_REVISION_DIRECT_TOOL_NAMES
    ]
    assert metrics["native_tool_guard_allowed_prefixes"] == []
    assert fresh.metrics["apps_enabled"] is False
    assert fresh.metrics["apps_open_world_enabled"] is False
    assert metrics["launch_config"]["capability_profile"] == "bounded_repair"
    assert fresh.metrics["launch_config"]["capability_profile"] == "fresh_authoring"
    assert metrics["launch_config"] != fresh.metrics["launch_config"]


def test_site_ai_mcp_pythonpath_uses_only_the_pinned_source_snapshot(
    tmp_path: Path,
) -> None:
    snapshot = tmp_path / "reference"
    (snapshot / "src" / "aichiver").mkdir(parents=True)
    live_scripts = tmp_path / "mutable-checkout" / "scripts"
    live_scripts.mkdir(parents=True)

    value = site_ai_mcp_pythonpath(
        scripts_root=live_scripts,
        runtime_source_root=snapshot,
    )

    assert value == str((snapshot / "src").resolve())
    assert os.pathsep not in value
    assert str(live_scripts.parent) not in value


def test_codex_agent_turn_rejects_an_unknown_permission_field(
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
        return SimpleNamespace(
            returncode=1,
            stdout="",
            stderr="unknown configuration field `permissions`",
        )

    monkeypatch.setattr(turn, "run_process_tree", fake_run)

    with pytest.raises(CodexAgentTurnError, match="failed"):
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt="explore",
            output_schema=control_envelope_schema(),
        )

    assert len(captured) == 1
    assert "--strict-config" in captured[0]


def test_codex_agent_turn_rejects_mcp_capability_without_anonymous_runtime(
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.setattr(
        home,
        "prepare_site_ai_codex_home",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("the isolated home must not be prepared")
        ),
    )
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("the model process must not start")
        ),
    )

    with pytest.raises(
        CodexAgentTurnError,
        match="authoring MCP requires the anonymous CLI runtime",
    ):
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt="explore",
            output_schema=control_envelope_schema(),
            mcp_env={
                BROKER_SOCKET_ENV: "/tmp/site-ai-broker.sock",
                BROKER_TOKEN_ENV: "a" * 64,
            },
        )


def test_codex_agent_turn_forwards_only_explicit_mcp_capability_env(
    monkeypatch,
    tmp_path,
) -> None:
    captured: dict = {}
    monkeypatch.setenv("PYTHONPATH", "/private/repo:/private/reference")
    monkeypatch.setenv("OPENAI_API_KEY", "provider-secret")
    monkeypatch.setenv("HOST_ONLY_CANARY", "must-not-reach-child")
    monkeypatch.setenv("HOME", "/private/home")
    monkeypatch.setenv("AICHIVER_DATABASE_URL", "postgresql://owner:secret@db/aichiver")
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        _fake_run_factory(captured, _valid_build_finish_envelope("package complete")),
    )
    runtime_root = tmp_path / "mcp-runtime"
    (runtime_root / "src" / "aichiver").mkdir(parents=True)
    runtime_sha256 = "b" * 64
    monkeypatch.setattr(
        turn,
        "validated_site_ai_mcp_runtime_root",
        lambda root, *, runtime_source_sha256: Path(root),
    )
    anonymous_root = tmp_path / "anonymous-runtime"
    anonymous_root.mkdir(mode=0o700)
    monkeypatch.setattr(
        native_runtime,
        "site_ai_codex_anonymous_runtime_root",
        lambda: anonymous_root,
    )
    session_root = anonymous_root / (
        native_runtime.SITE_AI_CODEX_ANONYMOUS_SESSION_PREFIX + "1" * 32
    )
    workspace = session_root / "workspace"
    codex_home = session_root / "codex-home"
    workspace.mkdir(mode=0o700, parents=True)
    codex_home.mkdir(mode=0o700)
    monkeypatch.setattr(
        native_runtime,
        "_prepare_anonymous_codex_native_runtime",
        lambda home, *_args: (
            _TEST_NATIVE_CODEX_HELPER,
            Path(home).parent / "native-runtime",
        ),
    )

    codex_agent_turn(
        phase="build",
        sandbox="read-only",
        cwd=workspace,
        codex_home=codex_home,
        anonymous_cli_runtime=True,
        resume_session=None,
        prompt="explore",
        output_schema=control_envelope_schema(),
        mcp_env={
            BROKER_SOCKET_ENV: "/tmp/site-ai-broker.sock",
            BROKER_TOKEN_ENV: "a" * 64,
        },
        mcp_runtime_root=runtime_root,
        mcp_runtime_sha256=runtime_sha256,
    )

    argv = captured["argvs"][0]
    assert "mcp_servers.aichiver.env_vars" in " ".join(argv)
    mcp_env_vars = json.loads(
        next(
            item for item in argv if item.startswith("mcp_servers.aichiver.env_vars=")
        ).split("=", 1)[1]
    )
    assert "PYTHONPATH" in mcp_env_vars
    shell_exclude = next(
        item for item in argv if item.startswith("shell_environment_policy.exclude=")
    )
    excluded_names = json.loads(shell_exclude.split("=", 1)[1])
    assert "PYTHONPATH" in excluded_names
    # Built-in OpenAI may consume this transport credential, but model shell
    # commands must never see it.
    assert "OPENAI_API_KEY" in excluded_names
    assert "HOME" in excluded_names
    assert BROKER_SOCKET_ENV in excluded_names
    assert BROKER_TOKEN_ENV in excluded_names
    assert SQLALCHEMY_CEXT_RUNTIME_ENV in excluded_names
    assert SQLALCHEMY_CEXT_RUNTIME_ENV in " ".join(argv)
    assert "mcp_servers.aichiver.default_tools_approval_mode=approve" in argv
    assert "mcp_servers.aichiver.required=true" in argv
    assert BROKER_SOCKET_ENV in captured["envs"][0]
    assert BROKER_TOKEN_ENV in captured["envs"][0]
    assert (
        captured["envs"][0][SQLALCHEMY_CEXT_RUNTIME_ENV]
        == SQLALCHEMY_CEXT_RUNTIME_DISABLED
    )
    assert "AICHIVER_DATABASE_URL" not in captured["envs"][0]
    broker_pythonpath = captured["envs"][0]["PYTHONPATH"]
    assert all(Path(item).is_absolute() for item in broker_pythonpath.split(os.pathsep))
    assert broker_pythonpath not in " ".join(argv)
    assert captured["envs"][0]["OPENAI_API_KEY"] == "provider-secret"
    assert "HOST_ONLY_CANARY" not in captured["envs"][0]
    assert "provider-secret" not in " ".join(argv)


def test_codex_agent_turn_rejects_additional_workspace_roots(
    monkeypatch, tmp_path
) -> None:
    captured: dict = {}
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        _fake_run_factory(captured, _valid_build_finish_envelope("x")),
    )

    with pytest.raises(
        CodexAgentTurnError, match="additional workspace roots are forbidden"
    ):
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt="explore",
            output_schema=control_envelope_schema(),
            add_dirs=["/run/input"],
        )

    assert captured == {}


def test_codex_agent_turn_rejects_legacy_or_widened_sandbox(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        lambda *_args, **_kwargs: pytest.fail("provider must not start"),
    )

    with pytest.raises(CodexAgentTurnError, match="read-only or workspace-write"):
        codex_agent_turn(
            phase="build",
            sandbox="danger-full-access",
            cwd=tmp_path,
            resume_session=None,
            prompt="explore",
            output_schema=control_envelope_schema(),
        )


def test_codex_agent_turn_rejects_source_config_profiles(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        lambda *_args, **_kwargs: pytest.fail("provider must not start"),
    )

    with pytest.raises(CodexAgentTurnError, match="config profiles are forbidden"):
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt="explore",
            output_schema=control_envelope_schema(),
            profile="source-profile",
        )


def test_codex_agent_turn_fails_closed_on_command_filesystem_boundary_violation(
    monkeypatch,
    tmp_path,
) -> None:
    captured: dict = {}
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "id": "unsafe-command",
                "type": "command_execution",
                "command": "cat ../.artifacts/site-ai-real-generation/prior.json",
            },
        }
    )
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        _fake_run_factory(
            captured,
            _valid_build_finish_envelope("x"),
            session_event=stdout,
        ),
    )

    with pytest.raises(CodexAgentTurnError, match="filesystem reference boundary"):
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt="explore",
            output_schema=control_envelope_schema(),
        )


def test_codex_agent_turn_allows_codex_injected_rtk_instruction_read(
    monkeypatch,
    tmp_path,
) -> None:
    captured: dict = {}
    monkeypatch.setattr(
        native_runtime,
        "_resolve_site_ai_codex_rtk_path",
        lambda: Path("/root/.codex/RTK.md"),
    )
    command = shlex.join(
        [
            "/bin/bash",
            "-lc",
            "sed -n '1,240p' /root/.codex/RTK.md",
        ]
    )
    stdout = "\n".join(
        (
            '{"type":"thread.started","thread_id":"sess-rtk"}',
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "rtk-instructions",
                        "type": "command_execution",
                        "command": command,
                    },
                }
            ),
        )
    )
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        _fake_run_factory(
            captured,
            _valid_build_finish_envelope("x"),
            session_event=stdout,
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

    assert result.metrics["filesystem_boundary_violation_count"] == 0
