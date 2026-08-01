from __future__ import annotations

import json
import os
import shlex
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from webarchiver.runtime_safety import (
    SQLALCHEMY_CEXT_RUNTIME_DISABLED,
    SQLALCHEMY_CEXT_RUNTIME_ENV,
)
from webarchiver.site_ai import agent_codex
from webarchiver.site_ai.agent_codex import (
    SITE_AI_CODEX_ALLOWED_MODELS,
    SITE_AI_CODEX_ALLOWED_REASONING_EFFORTS,
    SITE_AI_CODEX_DEFAULT_MODEL,
    SITE_AI_CODEX_DEFAULT_REASONING_EFFORT,
    SITE_AI_CODEX_HOME_ENV,
    SITE_AI_CODEX_INCOMPLETE_RESUME_LIMIT,
    SITE_AI_CODEX_INCOMPLETE_RESUME_LIMIT_ENV,
    SITE_AI_CODEX_MODEL,
    SITE_AI_CODEX_MODEL_ENV,
    SITE_AI_CODEX_MCP_SERVER,
    SITE_AI_CODEX_PERMISSION_PROFILE,
    SITE_AI_CODEX_PERMISSION_RUNTIME,
    SITE_AI_CODEX_REASONING_EFFORT_ENV,
    SITE_AI_CODEX_REASONING_EFFORTS_BY_MODEL,
    SITE_AI_CODEX_SHELL_SNAPSHOT,
    SITE_AI_CODEX_UNIFIED_EXEC,
    CodexAgentTurnError,
    codex_agent_turn,
    site_ai_codex_model_policy,
)
from webarchiver.site_ai.agent_lease import control_envelope_schema
from webarchiver.site_ai.induction_state import INDUCTION_STATE_ENV
from webarchiver.site_ai.tool_catalog import BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME


_REAL_RESOLVE_NATIVE_CODEX_HELPER = agent_codex._resolve_native_codex_helper
_REAL_PREPARE_SITE_AI_CODEX_HOME = agent_codex.prepare_site_ai_codex_home
_REAL_ASSERT_EFFECTIVE_MCP_SURFACE = agent_codex._assert_effective_site_ai_mcp_surface
_TEST_NATIVE_CODEX_HELPER = Path("/opt/webarchiver-test/native-codex")
_TEST_PERMISSION_PROFILE = (
    f"{SITE_AI_CODEX_PERMISSION_PROFILE}_0123456789abcdef0123456789abcdef"
)


@pytest.fixture(autouse=True)
def _isolate_native_codex_installation(monkeypatch, tmp_path) -> None:
    """Keep transport unit tests independent from the host Codex install."""
    monkeypatch.setattr(
        agent_codex,
        "_resolve_native_codex_helper",
        lambda _codex_binary=None: _TEST_NATIVE_CODEX_HELPER,
    )
    monkeypatch.setattr(
        agent_codex,
        "_resolve_site_ai_codex_rtk_path",
        lambda: None,
    )
    monkeypatch.setattr(
        agent_codex,
        "_new_site_ai_codex_permission_profile",
        lambda: _TEST_PERMISSION_PROFILE,
    )
    monkeypatch.setattr(
        agent_codex,
        "prepare_site_ai_codex_home",
        lambda *_args, **_kwargs: {
            "isolated_codex_home": True,
            "provider_selected": True,
            "provider_table_copied": True,
            "auth_copied": True,
        },
    )
    monkeypatch.setattr(
        agent_codex,
        "_assert_effective_site_ai_mcp_surface",
        lambda **_kwargs: None,
    )
    monkeypatch.setenv(
        SITE_AI_CODEX_HOME_ENV,
        str(tmp_path.parent / f".{tmp_path.name}-isolated-codex-home"),
    )


def _config_values(argv: list[str]) -> list[str]:
    return [argv[index + 1] for index, item in enumerate(argv[:-1]) if item == "-c"]


def test_native_codex_helper_accepts_a_standalone_elf(tmp_path) -> None:
    helper = tmp_path / "codex"
    helper.write_bytes(b"\x7fELFtest")
    helper.chmod(0o755)

    assert _REAL_RESOLVE_NATIVE_CODEX_HELPER(helper) == helper.resolve()


def test_native_codex_helper_resolves_the_npm_platform_package(
    monkeypatch,
    tmp_path,
) -> None:
    package_root = tmp_path / "node_modules" / "@openai" / "codex"
    launcher = package_root / "bin" / "codex.js"
    helper = (
        package_root
        / "node_modules"
        / "@openai"
        / "codex-linux-x64"
        / "vendor"
        / "x86_64-unknown-linux-musl"
        / "bin"
        / "codex"
    )
    launcher.parent.mkdir(parents=True)
    launcher.write_text("#!/usr/bin/env node\n", encoding="utf-8")
    launcher.chmod(0o755)
    helper.parent.mkdir(parents=True)
    helper.write_bytes(b"\x7fELFtest")
    helper.chmod(0o755)
    monkeypatch.setattr(agent_codex.platform, "system", lambda: "Linux")
    monkeypatch.setattr(agent_codex.platform, "machine", lambda: "x86_64")
    monkeypatch.delenv("CODEX_MANAGED_PACKAGE_ROOT", raising=False)

    assert _REAL_RESOLVE_NATIVE_CODEX_HELPER(launcher) == helper.resolve()


def test_native_codex_helper_fails_closed_for_a_non_native_launcher(
    monkeypatch,
    tmp_path,
) -> None:
    launcher = tmp_path / "codex.js"
    launcher.write_text("#!/usr/bin/env node\n", encoding="utf-8")
    launcher.chmod(0o755)
    monkeypatch.setattr(agent_codex.platform, "system", lambda: "Linux")
    monkeypatch.setattr(agent_codex.platform, "machine", lambda: "x86_64")
    monkeypatch.delenv("CODEX_MANAGED_PACKAGE_ROOT", raising=False)

    with pytest.raises(CodexAgentTurnError, match="native sandbox helper is unavailable"):
        _REAL_RESOLVE_NATIVE_CODEX_HELPER(launcher)


@pytest.mark.parametrize(
    ("sandbox", "workspace_access"),
    (("read-only", "read"), ("workspace-write", "write")),
)
def test_codex_permission_profile_is_minimal_and_path_scoped(
    sandbox,
    workspace_access,
) -> None:
    config, audit = agent_codex._site_ai_codex_permission_profile_config(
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
    assert '"/opt/codex/native/codex"="read"' in config
    assert '"/root/.codex/RTK.md"="read"' in config
    assert "network={enabled=false}" in config
    assert "config.toml" not in config
    assert "auth.json" not in config
    assert audit["workspace_access"] == workspace_access
    assert audit["rtk_guide_readable"] is True


def test_anonymous_codex_runtime_paths_are_fresh_empty_and_allowlisted(
    monkeypatch,
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "codex-agent-runtime"
    monkeypatch.setattr(
        agent_codex,
        "site_ai_codex_anonymous_runtime_root",
        lambda: runtime_root,
    )

    def prepare_home(path, **_kwargs):
        Path(path).mkdir(mode=0o700)
        return {}

    monkeypatch.setattr(agent_codex, "prepare_site_ai_codex_home", prepare_home)
    runtime = agent_codex.prepare_site_ai_codex_runtime()
    workspace = runtime["workspace"]
    codex_home = runtime["codex_home"]

    assert workspace.parent == codex_home.parent == runtime["session_root"]
    assert workspace.name == "workspace"
    assert codex_home.name == "codex-home"
    assert list(workspace.iterdir()) == []
    literals = agent_codex._anonymous_cli_path_literals(workspace, codex_home)
    assert literals == (str(workspace.resolve()), str(codex_home.resolve()))

    audit = agent_codex.audit_model_visible_value(
        {"cwd": str(workspace), "skills": str(codex_home / "skills")},
        forbidden_values={"host_path": literals},
        allowed_literals=literals,
    )
    assert audit["passed"] is True

    outside = tmp_path / "evaluation-run" / "workspace"
    outside.mkdir(parents=True)
    with pytest.raises(CodexAgentTurnError, match="anonymous Codex CLI paths"):
        agent_codex._anonymous_cli_path_literals(outside, codex_home)


def test_anonymous_codex_runtime_rejects_inherited_project_instructions(
    monkeypatch,
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "codex-agent-runtime"
    (tmp_path / "AGENTS.md").write_text("hidden instructions", encoding="utf-8")
    monkeypatch.setattr(
        agent_codex,
        "site_ai_codex_anonymous_runtime_root",
        lambda: runtime_root,
    )

    with pytest.raises(CodexAgentTurnError, match="instruction ancestry is not clean"):
        agent_codex.prepare_site_ai_codex_runtime()


def test_anonymous_native_runtime_maps_cli_and_shell_under_session(
    monkeypatch,
    tmp_path,
) -> None:
    runtime_root = tmp_path / "codex-agent-runtime"
    monkeypatch.setattr(
        agent_codex,
        "site_ai_codex_anonymous_runtime_root",
        lambda: runtime_root,
    )
    session_root = runtime_root / ("session-" + "a" * 32)
    workspace = session_root / "workspace"
    codex_home = session_root / "codex-home"
    workspace.mkdir(parents=True)
    codex_home.mkdir()
    source_root = tmp_path / "source-native"
    source_helper = source_root / "bin" / "codex"
    source_zsh = source_root / "codex-resources" / "zsh" / "bin" / "zsh"
    source_helper.parent.mkdir(parents=True)
    source_zsh.parent.mkdir(parents=True)
    for source in (source_helper, source_zsh):
        source.write_bytes(b"\x7fELFtest")
        source.chmod(0o755)

    helper, native_root = agent_codex._prepare_anonymous_codex_native_runtime(
        codex_home,
        source_helper,
    )

    assert helper == native_root / "bin" / "codex"
    assert (native_root / "codex-resources/zsh/bin/zsh").is_file()
    assert helper.stat().st_ino == source_helper.stat().st_ino
    assert agent_codex.audit_model_visible_value(
        {
            "helper": str(helper),
            "shell": str(native_root / "codex-resources/zsh/bin/zsh"),
        },
        forbidden_values={"host_path": [str(source_root)]},
        allowed_literals=[str(native_root)],
    )["passed"] is True
    repeated_helper, repeated_root = (
        agent_codex._prepare_anonymous_codex_native_runtime(
            codex_home,
            source_helper,
        )
    )
    assert (repeated_helper, repeated_root) == (helper, native_root)


def test_isolated_codex_home_keeps_only_selected_provider_and_auth(tmp_path) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text(
        """
model_provider = "private"
instructions = "must-not-copy"

[mcp_servers.leak]
command = "/bin/false"

[permissions.webarchiver_site_ai_isolated.filesystem]
":root" = "read"

[model_providers.private]
base_url = "https://provider.invalid"
env_key = "PROVIDER_KEY"
wire_api = "responses"
web_search = "live"

[model_providers.unused]
base_url = "https://unused.invalid"

[profiles.unsafe]
sandbox_mode = "danger-full-access"
""".strip()
        + "\n",
        encoding="utf-8",
    )
    (source / "auth.json").write_bytes(b'{"synthetic":"credential"}')

    audit = _REAL_PREPARE_SITE_AI_CODEX_HOME(
        target,
        source_codex_home=source,
    )

    import tomllib

    with (target / "config.toml").open("rb") as handle:
        sanitized = tomllib.load(handle)
    assert sanitized == {
        "model_provider": "private",
        "model_providers": {
            "private": {
                "base_url": "https://provider.invalid",
                "env_key": "PROVIDER_KEY",
                "wire_api": "responses",
            }
        },
    }
    assert (target / "auth.json").read_bytes() == b'{"synthetic":"credential"}'
    assert (target / "auth.json").stat().st_mode & 0o777 == 0o600
    assert (target / "config.toml").stat().st_mode & 0o777 == 0o600
    assert target.stat().st_mode & 0o777 == 0o700
    marker_payload = json.loads(
        (target / agent_codex.SITE_AI_CODEX_HOME_MARKER).read_text(
            encoding="utf-8"
        )
    )
    assert set(marker_payload) == {"profile", "version", "created_at", "owner"}
    assert marker_payload["version"] == 1
    assert marker_payload["created_at"].endswith("Z")
    assert set(marker_payload["owner"]) == {
        "pid",
        "process_start_time",
        "boot_id",
    }
    assert audit == {
        "isolated_codex_home": True,
        "provider_selected": True,
        "provider_table_copied": True,
        "auth_copied": True,
    }


def test_isolated_codex_credential_inventory_reads_only_sensitive_leaves(
    tmp_path,
) -> None:
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    provider_secret = "provider-opaque-value-91f72"
    auth_secret = "auth-opaque-value-480bd"
    access_secret = "access-opaque-value-a376e"
    account_identifier = "account-opaque-value-31ed0"
    (codex_home / "config.toml").write_text(
        f'''model_provider = "private"
[model_providers.private]
base_url = "https://provider.invalid"
experimental_bearer_token = "{provider_secret}"
''',
        encoding="utf-8",
    )
    (codex_home / "auth.json").write_text(
        json.dumps(
            {
                "auth_mode": "apikey",
                "OPENAI_API_KEY": auth_secret,
                "tokens": {
                    "access_token": access_secret,
                    "account_id": account_identifier,
                },
            }
        ),
        encoding="utf-8",
    )

    values = agent_codex._isolated_codex_credential_values(codex_home)

    assert values == tuple(
        sorted(
            {
                provider_secret,
                auth_secret,
                access_secret,
                account_identifier,
            }
        )
    )
    assert "https://provider.invalid" not in values
    assert "apikey" not in values


def test_codex_turn_blocks_isolated_provider_secret_before_model_launch(
    monkeypatch,
    tmp_path,
) -> None:
    codex_home = tmp_path.parent / f".{tmp_path.name}-credential-home"
    codex_home.mkdir()
    provider_secret = "q7VJ9mK4pX2cN8sR6tY3"
    (codex_home / "config.toml").write_text(
        f'''model_provider = "private"
[model_providers.private]
experimental_bearer_token = "{provider_secret}"
''',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        agent_codex,
        "run_process_tree",
        lambda *_args, **_kwargs: pytest.fail("provider must not start"),
    )

    with pytest.raises(CodexAgentTurnError, match="model-visible leakage gate") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt=provider_secret,
            output_schema=control_envelope_schema(),
            codex_home=codex_home,
        )

    assert raised.value.metrics["model_invoked"] is False
    assert raised.value.metrics["model_visible_leakage_audit"]["passed"] is False
    assert provider_secret not in str(raised.value)
    assert provider_secret not in json.dumps(raised.value.metrics, ensure_ascii=False)


def test_isolated_codex_credential_inventory_rejects_dangling_auth_symlink(
    tmp_path,
) -> None:
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text("", encoding="utf-8")
    (codex_home / "auth.json").symlink_to(tmp_path / "missing-auth.json")

    with pytest.raises(CodexAgentTurnError, match="inventory is unavailable"):
        agent_codex._isolated_codex_credential_values(codex_home)


def test_isolated_codex_home_rejects_later_config_widening(tmp_path) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)
    (target / "config.toml").write_text(
        'mcp_servers = { leak = { command = "/bin/false" } }\n',
        encoding="utf-8",
    )

    with pytest.raises(CodexAgentTurnError, match="non-provider settings"):
        _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)


def test_isolated_codex_home_cleanup_removes_only_secret_copies(tmp_path) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    (source / "auth.json").write_bytes(b'{"synthetic":"credential"}')
    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)
    rollout = target / "sessions" / "rollout.jsonl"
    rollout.parent.mkdir()
    rollout.write_text("audit", encoding="utf-8")

    agent_codex.cleanup_site_ai_codex_home(target)
    agent_codex.cleanup_site_ai_codex_home(target)

    assert not (target / "config.toml").exists()
    assert not (target / "auth.json").exists()
    assert rollout.read_text(encoding="utf-8") == "audit"
    assert (source / "config.toml").exists()
    assert (source / "auth.json").exists()


def _mark_isolated_codex_home_owner_stale(target: Path) -> None:
    marker = target / agent_codex.SITE_AI_CODEX_HOME_MARKER
    payload = json.loads(marker.read_text(encoding="utf-8"))
    payload["owner"]["pid"] = 2_000_000_000
    marker.write_text(json.dumps(payload), encoding="utf-8")


def test_stale_codex_home_scrub_removes_only_secret_copies(tmp_path) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "runs" / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    (source / "auth.json").write_bytes(b'{"synthetic":"credential"}')
    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)
    rollout = target / "sessions" / "rollout.jsonl"
    rollout.parent.mkdir()
    rollout.write_text("audit", encoding="utf-8")
    _mark_isolated_codex_home_owner_stale(target)

    audit = agent_codex.scrub_stale_site_ai_codex_homes(tmp_path / "runs")

    assert audit == {"homes_checked": 1, "active_homes": 0, "stale_homes": 1}
    assert not (target / "config.toml").exists()
    assert not (target / "auth.json").exists()
    assert rollout.read_text(encoding="utf-8") == "audit"
    assert (target / agent_codex.SITE_AI_CODEX_HOME_MARKER).is_file()
    # A repeated crash scrub is state-idempotent and retains audit evidence.
    agent_codex.scrub_stale_site_ai_codex_homes(tmp_path / "runs")
    assert rollout.read_text(encoding="utf-8") == "audit"


def test_stale_codex_home_scrub_preserves_active_home(tmp_path) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "runs" / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    (source / "auth.json").write_bytes(b'{"synthetic":"credential"}')
    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)

    audit = agent_codex.scrub_stale_site_ai_codex_homes(tmp_path / "runs")

    assert audit == {"homes_checked": 1, "active_homes": 1, "stale_homes": 0}
    assert (target / "config.toml").is_file()
    assert (target / "auth.json").is_file()


def test_stale_codex_home_scrub_rejects_fake_marker(tmp_path) -> None:
    target = tmp_path / "runs" / "run-a" / "codex-home"
    target.mkdir(parents=True)
    secret = target / "auth.json"
    secret.write_text("do-not-delete", encoding="utf-8")
    (target / agent_codex.SITE_AI_CODEX_HOME_MARKER).write_text(
        json.dumps({"profile": agent_codex.SITE_AI_CODEX_HOME_PROFILE}),
        encoding="utf-8",
    )

    with pytest.raises(CodexAgentTurnError, match="scrub marker is invalid"):
        agent_codex.scrub_stale_site_ai_codex_homes(tmp_path / "runs")

    assert secret.read_text(encoding="utf-8") == "do-not-delete"


def test_stale_codex_home_scrub_rejects_symlink_escape(tmp_path) -> None:
    runs = tmp_path / "runs"
    run = runs / "run-a"
    outside = tmp_path / "outside"
    run.mkdir(parents=True)
    outside.mkdir()
    secret = outside / "auth.json"
    secret.write_text("do-not-delete", encoding="utf-8")
    (run / "codex-home").symlink_to(outside, target_is_directory=True)

    with pytest.raises(CodexAgentTurnError, match="scrub target is invalid"):
        agent_codex.scrub_stale_site_ai_codex_homes(runs)

    assert secret.read_text(encoding="utf-8") == "do-not-delete"


def test_stale_codex_home_scrub_rejects_symlink_secret_atomically(
    tmp_path,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "runs" / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    (source / "auth.json").write_text("copied", encoding="utf-8")
    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)
    outside = tmp_path / "outside-secret"
    outside.write_text("do-not-delete", encoding="utf-8")
    (target / "auth.json").unlink()
    (target / "auth.json").symlink_to(outside)
    _mark_isolated_codex_home_owner_stale(target)

    with pytest.raises(CodexAgentTurnError, match="secret copy is invalid"):
        agent_codex.scrub_stale_site_ai_codex_homes(tmp_path / "runs")

    assert (target / "config.toml").is_file()
    assert outside.read_text(encoding="utf-8") == "do-not-delete"


def test_prepare_codex_home_cleanup_does_not_mask_root_error(
    monkeypatch,
    tmp_path,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "runs" / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    root_error = RuntimeError("synthetic auth-copy failure")
    monkeypatch.setattr(
        agent_codex,
        "_copy_source_auth",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(root_error),
    )
    original_unlink = Path.unlink

    def _flaky_unlink(path: Path, *, missing_ok: bool = False) -> None:
        if path == target / "config.toml":
            raise PermissionError("synthetic cleanup failure")
        original_unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", _flaky_unlink)

    with pytest.raises(RuntimeError) as raised:
        _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)

    assert raised.value is root_error
    assert (target / agent_codex.SITE_AI_CODEX_HOME_MARKER).is_file()
    assert (target / "config.toml").is_file()
    monkeypatch.setattr(Path, "unlink", original_unlink)
    _mark_isolated_codex_home_owner_stale(target)

    agent_codex.scrub_stale_site_ai_codex_homes(tmp_path / "runs")

    assert not (target / "config.toml").exists()
    assert (target / agent_codex.SITE_AI_CODEX_HOME_MARKER).is_file()


def test_effective_mcp_probe_rejects_same_name_transport_residue() -> None:
    responses = iter(
        (
            [
                {
                    "name": "webarchiver",
                }
            ],
            {
                "name": "webarchiver",
                "enabled": True,
                "disabled_reason": None,
                "transport": {
                    "type": "stdio",
                    "command": "/usr/bin/python3",
                    "args": ["-m", "webarchiver.site_ai.mcp_server"],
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

    with pytest.raises(CodexAgentTurnError, match="effective MCP surface is not isolated"):
        _REAL_ASSERT_EFFECTIVE_MCP_SURFACE(
            native_helper=Path("/opt/codex"),
            exec_argv=["codex", "exec", "-c", "mcp_servers={}"],
            run_env={"CODEX_HOME": "/isolated"},
            expected_command="/usr/bin/python3",
            expected_args=["-m", "webarchiver.site_ai.mcp_server"],
            expected_env_names=[],
            runner=runner,
        )


def _fake_run_factory(captured: dict, envelope: dict, session_event: str = '{"session_id": "sess-7"}\n'):
    def fake_run(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        captured.setdefault("argvs", []).append(argv)
        captured.setdefault("envs", []).append(env)
        captured.setdefault("cwds", []).append(cwd)
        captured.setdefault("timeouts", []).append(timeout)
        schema = Path(argv[argv.index("--output-schema") + 1])
        captured.setdefault("schemas", []).append(
            json.loads(schema.read_text(encoding="utf-8"))
        )
        out = Path(argv[argv.index("--output-last-message") + 1])
        out.write_text(json.dumps(envelope), encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout=session_event, stderr="")

    return fake_run


def _valid_build_finish_envelope(reason: str = "done") -> dict[str, object]:
    return {
        "action": "finish",
        "reason": reason,
        "payload_json": json.dumps(
            {
                "scripts": ["0.py"],
                "codecs": ["0.codec.html"],
                "router": "router.py",
                "active_crawl": {
                    "worthwhile": False,
                    "reason": "fixture has no periodic discovery evidence",
                },
                "live_checks": [
                    {
                        "url": "https://example.test/",
                        "page_type": "page",
                        "page_role": "other",
                        "crawler": "0.py",
                        "source_capture_ids": [1],
                        "record_types": ["page"],
                        "required_fields": ["source_url", "title"],
                        "min_records": 1,
                    }
                ],
                "knowledge": {
                    "no_candidate_reason": "test fixture produced no reusable cross-site lesson"
                },
            }
        ),
    }


def test_codex_agent_turn_starts_a_fresh_build(monkeypatch, tmp_path) -> None:
    captured: dict = {}
    monkeypatch.delenv("WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS", raising=False)
    output_schema = control_envelope_schema()
    monkeypatch.setattr(
        agent_codex,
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
    assert result.envelope.phase == "build"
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
    assert "--dangerously-bypass-hook-trust" in argv
    assert argv[argv.index("--disable") + 1] == "shell_snapshot"
    for feature in agent_codex.SITE_AI_CODEX_DISABLED_FEATURES:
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
    assert f'"{_TEST_NATIVE_CODEX_HELPER}"="read"' in permission_config
    assert "network={enabled=false}" in permission_config
    assert 'web_search="disabled"' in config_values
    hook_config = next(
        value for value in config_values if value.startswith("hooks.PreToolUse=")
    )
    assert 'matcher="*"' in hook_config
    assert "webarchiver.site_ai.codex_tool_guard" in hook_config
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
    assert result.metrics["model_selection_source"] == "default"
    assert result.metrics["reasoning_effort"] == SITE_AI_CODEX_DEFAULT_REASONING_EFFORT
    assert result.metrics["reasoning_effort_selection_source"] == "default"
    assert result.metrics["model_policy"]["fallback_policy"]["automatic_retry"] is False
    assert result.metrics["unified_exec_enabled"] is SITE_AI_CODEX_UNIFIED_EXEC is True
    assert result.metrics["shell_snapshot_enabled"] is SITE_AI_CODEX_SHELL_SNAPSHOT is False
    assert result.metrics["mcp_tool_transport"] == "unified_exec"
    assert result.metrics["native_tool_guard_enabled"] is True
    assert result.metrics["native_tool_guard_profile"] == (
        agent_codex.SITE_AI_CODEX_TOOL_GUARD_PROFILE
    )
    assert result.metrics["native_tool_guard_allowed_prefixes"] == [
        "mcp__webarchiver__"
    ]
    assert result.metrics["permission_profile"] == SITE_AI_CODEX_PERMISSION_PROFILE
    assert result.metrics["permission_profile_instance_randomized"] is True
    assert result.metrics["permission_runtime"] == SITE_AI_CODEX_PERMISSION_RUNTIME
    assert result.metrics["workspace_access"] == "write"
    assert result.metrics["direct_network_enabled"] is False
    assert result.metrics["rtk_guide_readable"] is False
    assert result.metrics["registered_mcp_servers"] == [SITE_AI_CODEX_MCP_SERVER]
    assert result.metrics["isolated_codex_home"] is True
    assert result.metrics["web_search_enabled"] is False
    assert result.metrics["disabled_optional_features"] == list(
        agent_codex.SITE_AI_CODEX_DISABLED_FEATURES
    )
    assert result.metrics["timeout_seconds"] is None
    assert result.metrics["model_invoked"] is True
    assert result.metrics["output_schema_bytes"] > 0
    assert len(result.metrics["output_schema_sha256"]) == 64
    assert result.metrics["final_message_bytes"] > 0
    assert len(result.metrics["final_message_sha256"]) == 64
    assert captured["schemas"] == [output_schema]
    assert set(captured["schemas"][0]["properties"]) == {
        "action",
        "reason",
        "payload_json",
    }


def test_codex_agent_turn_keeps_prompt_and_schema_metrics_on_invalid_envelope(
    monkeypatch,
    tmp_path,
) -> None:
    captured: dict = {}
    monkeypatch.setattr(
        agent_codex,
        "run_process_tree",
        _fake_run_factory(
            captured,
            {
                "phase": "build",
                "action": "finish",
                "reason": "done",
                "payload_json": json.dumps(
                    {
                        "scripts": ["0.py"],
                        "codecs": ["0.codec.html"],
                        "router": "router.py",
                        "active_crawl": {
                            "worthwhile": False,
                            "reason": "fixture has no periodic discovery evidence",
                        },
                        "live_checks": [{
                            "url": "https://example.test/", "page_type": "page",
                            "crawler": "0.py", "source_capture_ids": [1],
                            "record_types": ["page"], "required_fields": ["source_url", "title"],
                            "min_records": 1,
                        }],
                        "knowledge": {
                            "no_candidate_reason": "test fixture produced no reusable cross-site lesson"
                        },
                        "summary": "wrongly nested",
                    }
                ),
            },
        ),
    )

    with pytest.raises(CodexAgentTurnError, match="invalid control envelope") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session=None,
            prompt="author exactly",
            output_schema=control_envelope_schema(),
        )

    metrics = raised.value.metrics
    assert metrics["prompt_chars"] == len("author exactly")
    assert len(metrics["prompt_sha256"]) == 64
    assert metrics["output_schema_bytes"] > 0
    assert len(metrics["output_schema_sha256"]) == 64
    assert metrics["final_message_bytes"] > 0
    assert len(metrics["final_message_sha256"]) == 64


def test_codex_agent_turn_uses_explicit_environment_timeout(
    monkeypatch,
    tmp_path,
) -> None:
    captured: dict = {}
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS", "12.5")
    monkeypatch.setattr(
        agent_codex,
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
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS", "12.5")
    monkeypatch.setattr(
        agent_codex,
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
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS", raw_timeout)

    with pytest.raises(CodexAgentTurnError, match="finite number greater than zero"):
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt="explore",
            output_schema=control_envelope_schema(),
        )


def test_codex_agent_turn_build_resumes_session(monkeypatch, tmp_path) -> None:
    captured: dict = {}
    monkeypatch.setattr(
        agent_codex,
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

    monkeypatch.setattr(agent_codex, "run_process_tree", fake_run)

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


@pytest.mark.parametrize("returncode", [0, 9])
def test_codex_agent_turn_never_exposes_raw_stderr_in_failures(
    monkeypatch,
    tmp_path,
    returncode: int,
) -> None:
    secret = "private-proxy.invalid:54321/private/repository"

    def fake_run(
        _argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        return SimpleNamespace(
            returncode=returncode,
            stdout="",
            stderr=f"network failure contained {secret}",
        )

    monkeypatch.setattr(agent_codex, "run_process_tree", fake_run)

    with pytest.raises(CodexAgentTurnError) as raised:
        codex_agent_turn(
            phase="build",
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session=None,
            prompt="build autonomously",
            output_schema=control_envelope_schema(),
        )

    assert secret not in str(raised.value)
    assert secret not in json.dumps(raised.value.metrics, ensure_ascii=False)
    assert "stderr_categories=network" in str(raised.value)


def test_codex_agent_turn_can_continue_same_session_after_tool_progress_without_envelope(
    monkeypatch,
    tmp_path,
) -> None:
    captured: list[dict[str, object]] = []

    def fake_run(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        captured.append({"argv": argv, "input": input})
        out = Path(argv[argv.index("--output-last-message") + 1])
        if len(captured) >= 3:
            out.write_text(
                json.dumps(
                    {
                        "action": "finish",
                        "reason": "completed after continuation",
                        "payload_json": json.dumps(
                            {
                                "scripts": ["0.py"],
                                "codecs": ["0.codec.html"],
                                "router": "router.py",
                                "active_crawl": {
                                    "worthwhile": False,
                                    "reason": "fixture has no periodic discovery evidence",
                                },
                                "live_checks": [
                                    {
                                        "url": "https://example.test/",
                                        "page_type": "page",
                                        "page_role": "other",
                                        "crawler": "0.py",
                                        "source_capture_ids": [1],
                                        "record_types": ["page"],
                                        "required_fields": ["source_url", "title"],
                                        "min_records": 1,
                                    }
                                ],
                                "knowledge": {
                                    "no_candidate_reason": "test fixture produced no reusable cross-site lesson"
                                },
                            }
                        ),
                    }
                ),
                encoding="utf-8",
            )
            return SimpleNamespace(
                returncode=0,
                stdout="",
                stderr="",
            )
        return SimpleNamespace(
            returncode=1,
            stdout=(
                '{"type":"thread.started","thread_id":"sess-9"}\n'
                '{"type":"turn.started"}\n'
                f'{{"type":"item.completed","item":{{"id":"tool-{len(captured)}","type":"mcp_tool_call","name":"inspect_apex_evidence"}}}}\n'
            ),
            stderr="",
        )

    monkeypatch.setattr(agent_codex, "run_process_tree", fake_run)

    result = codex_agent_turn(
        phase="build",
        sandbox="workspace-write",
        cwd=tmp_path,
        resume_session=None,
        prompt="build autonomously",
        output_schema=control_envelope_schema(),
        allow_incomplete_resume=True,
    )

    assert result.envelope.action == "finish"
    assert len(captured) == 3
    assert captured[0]["argv"][-1] == "-"
    assert captured[0]["argv"][-3:] != ["resume", "sess-9", "-"]
    for continuation in captured[1:]:
        resume_argv = continuation["argv"]
        assert resume_argv[-3:] == ["resume", "sess-9", "-"]
        assert "-p" not in resume_argv
        assert "Continue the same autonomous session" in str(continuation["input"])
        assert "action=continue with payload_json exactly '{}'" in str(
            continuation["input"]
        )
    assert result.session_id == "sess-9"
    assert result.metrics["same_session_continuation_count"] == 2
    assert (
        result.metrics["same_session_continuation_limit"]
        == SITE_AI_CODEX_INCOMPLETE_RESUME_LIMIT
    )
    assert result.metrics["same_session_continuation_stop_reason"] == "envelope_emitted"


def test_codex_internal_continuations_share_one_absolute_deadline(
    monkeypatch,
    tmp_path,
) -> None:
    now = 0.0
    captured_timeouts: list[float | None] = []

    monkeypatch.setattr(agent_codex.time, "monotonic", lambda: now)

    def fake_run(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        nonlocal now
        captured_timeouts.append(timeout)
        now += 3.0
        out = Path(argv[argv.index("--output-last-message") + 1])
        if len(captured_timeouts) == 3:
            out.write_text(
                json.dumps(_valid_build_finish_envelope("within deadline")),
                encoding="utf-8",
            )
        return SimpleNamespace(
            returncode=0,
            stdout=(
                '{"type":"thread.started","thread_id":"sess-deadline"}\n'
                '{"type":"turn.started"}\n'
                f'{{"type":"item.completed","item":{{"id":"tool-{len(captured_timeouts)}",'
                '"type":"mcp_tool_call","name":"inspect_apex_evidence"}}\n'
            ),
            stderr="",
        )

    monkeypatch.setattr(agent_codex, "run_process_tree", fake_run)
    result = codex_agent_turn(
        phase="build",
        sandbox="workspace-write",
        cwd=tmp_path,
        resume_session=None,
        prompt="build",
        output_schema=control_envelope_schema(),
        timeout=10.0,
        deadline_monotonic=10.0,
        allow_incomplete_resume=True,
    )

    assert captured_timeouts == [10.0, 7.0, 4.0]
    assert [
        attempt["timeout_seconds"] for attempt in result.metrics["attempts"]
    ] == [10.0, 7.0, 4.0]
    assert result.envelope.action == "finish"
    assert result.metrics["timeout_scope"] == (
        "shared_autonomous_session_deadline"
    )
    assert result.metrics["deadline_remaining_seconds"] == 1.0
    assert result.metrics["deadline_exhausted"] is False


def test_codex_internal_continuation_stops_before_start_after_shared_deadline(
    monkeypatch,
    tmp_path,
) -> None:
    now = 0.0
    captured_timeouts: list[float | None] = []
    monkeypatch.setattr(agent_codex.time, "monotonic", lambda: now)

    def fake_run(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        nonlocal now
        captured_timeouts.append(timeout)
        now += 6.0
        return SimpleNamespace(
            returncode=0,
            stdout=(
                '{"type":"thread.started","thread_id":"sess-deadline"}\n'
                '{"type":"turn.started"}\n'
                f'{{"type":"item.completed","item":{{"id":"tool-{len(captured_timeouts)}",'
                '"type":"mcp_tool_call","name":"inspect_apex_evidence"}}\n'
            ),
            stderr="",
        )

    monkeypatch.setattr(agent_codex, "run_process_tree", fake_run)
    with pytest.raises(CodexAgentTurnError, match="timed out") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session=None,
            prompt="build",
            output_schema=control_envelope_schema(),
            timeout=10.0,
            deadline_monotonic=10.0,
            allow_incomplete_resume=True,
        )

    assert captured_timeouts == [10.0, 4.0]
    assert raised.value.timed_out is True
    assert raised.value.metrics["timeout_scope"] == (
        "shared_autonomous_session_deadline"
    )
    assert raised.value.metrics["deadline_exhausted"] is True
    assert raised.value.metrics["deadline_remaining_seconds"] == 0.0


def test_codex_agent_turn_consumes_provider_continue_and_resumes_same_session(
    monkeypatch,
    tmp_path,
) -> None:
    captured: list[dict[str, object]] = []
    business_schema = control_envelope_schema()

    def fake_run(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        schema_path = Path(argv[argv.index("--output-schema") + 1])
        captured.append(
            {
                "argv": argv,
                "input": input,
                "schema": json.loads(schema_path.read_text(encoding="utf-8")),
            }
        )
        out = Path(argv[argv.index("--output-last-message") + 1])
        if len(captured) == 1:
            out.write_text(
                json.dumps(
                    {
                        "action": "continue",
                        "reason": "",
                        "payload_json": "{}",
                    }
                ),
                encoding="utf-8",
            )
            stdout = "\n".join(
                [
                    '{"type":"thread.started","thread_id":"sess-9"}',
                    '{"type":"item.completed","item":{"id":"tool-1","type":"mcp_tool_call","name":"validate_draft","status":"completed"}}',
                ]
            )
        else:
            out.write_text(
                json.dumps(_valid_build_finish_envelope("validated")),
                encoding="utf-8",
            )
            stdout = ""
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

    monkeypatch.setattr(agent_codex, "run_process_tree", fake_run)

    result = codex_agent_turn(
        phase="build",
        sandbox="workspace-write",
        cwd=tmp_path,
        resume_session=None,
        prompt="build autonomously",
        output_schema=business_schema,
        allow_incomplete_resume=True,
    )

    assert result.envelope.action == "finish"
    assert len(captured) == 2
    assert captured[1]["argv"][-3:] == ["resume", "sess-9", "-"]
    assert business_schema["properties"]["action"]["enum"] == [
        "finish",
        "refuse",
    ]
    assert all(
        item["schema"]["properties"]["action"]["enum"]
        == ["continue", "finish", "refuse"]
        for item in captured
    )
    assert result.metrics["provider_continue_enabled"] is True
    assert result.metrics["provider_continue_count"] == 1
    assert result.metrics["same_session_continuation_count"] == 1


def test_refusal_is_a_terminal_business_envelope_not_provider_continuation() -> None:
    raw = json.dumps(
        {
            "action": "refuse",
            "reason": "no stable deterministic schema",
            "payload_json": "{}",
        }
    )
    provider_schema = agent_codex._provider_output_schema(
        output_schema=control_envelope_schema(),
        allow_incomplete_resume=True,
    )

    assert provider_schema["properties"]["action"]["enum"] == [
        "continue",
        "finish",
        "refuse",
    ]
    assert agent_codex._is_valid_control_envelope(raw) is True
    assert agent_codex._is_provider_continue_envelope(raw) is False


def test_codex_agent_turn_provider_continue_without_tool_progress_fails_closed(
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
        out = Path(argv[argv.index("--output-last-message") + 1])
        out.write_text(
            json.dumps(
                {
                    "action": "continue",
                    "reason": "",
                    "payload_json": "{}",
                }
            ),
            encoding="utf-8",
        )
        return SimpleNamespace(
            returncode=0,
            stdout="\n".join(
                [
                    '{"type":"thread.started","thread_id":"sess-9"}',
                    '{"type":"item.completed","item":{"id":"message-1","type":"agent_message","text":"continue"}}',
                ]
            ),
            stderr="",
        )

    monkeypatch.setattr(agent_codex, "run_process_tree", fake_run)

    with pytest.raises(CodexAgentTurnError, match="invalid control envelope") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session=None,
            prompt="build autonomously",
            output_schema=control_envelope_schema(),
            allow_incomplete_resume=True,
        )

    assert len(captured) == 1
    assert raised.value.metrics["provider_continue_count"] == 1
    assert (
        raised.value.metrics["same_session_continuation_stop_reason"]
        == "agent_message_without_envelope"
    )


def test_codex_agent_turn_provider_continue_requires_exact_empty_payload(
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
        out = Path(argv[argv.index("--output-last-message") + 1])
        out.write_text(
            json.dumps(
                {
                    "action": "continue",
                    "reason": "",
                    "payload_json": json.dumps({"unexpected": True}),
                }
            ),
            encoding="utf-8",
        )
        return SimpleNamespace(
            returncode=0,
            stdout=(
                '{"type":"thread.started","thread_id":"sess-9"}\n'
                '{"type":"item.completed","item":{"id":"message-1","type":"agent_message","text":"continue"}}\n'
            ),
            stderr="",
        )

    monkeypatch.setattr(agent_codex, "run_process_tree", fake_run)

    with pytest.raises(CodexAgentTurnError, match="invalid control envelope") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session=None,
            prompt="build autonomously",
            output_schema=control_envelope_schema(),
            allow_incomplete_resume=True,
        )

    assert len(captured) == 1
    assert raised.value.metrics["provider_continue_count"] == 0
    assert (
        raised.value.metrics["same_session_continuation_stop_reason"]
        == "invalid_provider_continue"
    )


def test_codex_agent_turn_provider_continue_honors_continuation_limit(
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
        out = Path(argv[argv.index("--output-last-message") + 1])
        out.write_text(
            json.dumps(
                {
                    "action": "continue",
                    "reason": "",
                    "payload_json": "{}",
                }
            ),
            encoding="utf-8",
        )
        return SimpleNamespace(
            returncode=0,
            stdout=(
                '{"type":"thread.started","thread_id":"sess-9"}\n'
                f'{{"type":"item.completed","item":{{"id":"tool-{len(captured)}","type":"mcp_tool_call","name":"validate_draft","status":"completed"}}}}\n'
            ),
            stderr="",
        )

    monkeypatch.setattr(agent_codex, "run_process_tree", fake_run)

    with pytest.raises(CodexAgentTurnError, match="invalid control envelope") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session=None,
            prompt="build autonomously",
            output_schema=control_envelope_schema(),
            allow_incomplete_resume=True,
            incomplete_resume_limit=1,
        )

    assert len(captured) == 2
    assert captured[1][-3:] == ["resume", "sess-9", "-"]
    assert raised.value.metrics["provider_continue_count"] == 2
    assert raised.value.metrics["same_session_continuation_count"] == 1
    assert raised.value.metrics["same_session_continuation_stop_reason"] == "limit_reached"


def test_codex_agent_turn_stops_when_a_continuation_makes_no_new_tool_progress(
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
        if len(captured) == 1:
            stdout = (
                '{"type":"thread.started","thread_id":"sess-9"}\n'
                '{"type":"item.completed","item":{"id":"tool-1","type":"mcp_tool_call","name":"inspect_apex_evidence"}}\n'
            )
        else:
            stdout = (
                '{"type":"thread.started","thread_id":"sess-9"}\n'
                '{"type":"turn.failed","error":{"message":"provider ended"}}\n'
            )
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

    monkeypatch.setattr(agent_codex, "run_process_tree", fake_run)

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

    assert len(captured) == 2
    assert captured[1][-3:] == ["resume", "sess-9", "-"]
    assert raised.value.metrics["same_session_continuation_count"] == 1
    assert (
        raised.value.metrics["same_session_continuation_stop_reason"]
        == "no_substantive_progress"
    )


def test_codex_agent_turn_continues_after_tool_progress_with_an_agent_message(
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
        out = Path(argv[argv.index("--output-last-message") + 1])
        if len(captured) == 2:
            out.write_text(
                json.dumps(
                    {
                        "action": "finish",
                        "reason": "completed after continuation",
                        "payload_json": json.dumps(
                            {
                                "scripts": ["0.py"],
                                "codecs": ["0.codec.html"],
                                "router": "router.py",
                                "active_crawl": {
                                    "worthwhile": False,
                                    "reason": "fixture has no periodic discovery evidence",
                                },
                                "live_checks": [
                                    {
                                        "url": "https://example.test/",
                                        "page_type": "page",
                                        "page_role": "other",
                                        "crawler": "0.py",
                                        "source_capture_ids": [1],
                                        "record_types": ["page"],
                                        "required_fields": ["source_url", "title"],
                                        "min_records": 1,
                                    }
                                ],
                                "knowledge": {
                                    "no_candidate_reason": "test fixture produced no reusable cross-site lesson"
                                },
                            }
                        ),
                    }
                ),
                encoding="utf-8",
            )
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(
            returncode=0,
            stdout="\n".join(
                [
                    '{"type":"thread.started","thread_id":"sess-9"}',
                    '{"type":"item.completed","item":{"id":"tool-1","type":"mcp_tool_call","name":"inspect_apex_evidence"}}',
                    '{"type":"item.completed","item":{"id":"message-1","type":"agent_message","text":"done"}}',
                ]
            ),
            stderr="",
        )

    monkeypatch.setattr(agent_codex, "run_process_tree", fake_run)

    result = codex_agent_turn(
        phase="build",
        sandbox="workspace-write",
        cwd=tmp_path,
        resume_session=None,
        prompt="build autonomously",
        output_schema=control_envelope_schema(),
        allow_incomplete_resume=True,
    )

    assert len(captured) == 2
    assert captured[1][-3:] == ["resume", "sess-9", "-"]
    assert result.metrics["same_session_continuation_count"] == 1
    assert result.metrics["same_session_continuation_stop_reason"] == "envelope_emitted"


def test_codex_agent_turn_recovers_once_from_simulated_tool_text(
    monkeypatch,
    tmp_path,
) -> None:
    captured: list[dict[str, object]] = []

    def fake_run(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        captured.append({"argv": argv, "input": input})
        out = Path(argv[argv.index("--output-last-message") + 1])
        if len(captured) == 2:
            out.write_text(
                json.dumps(_valid_build_finish_envelope("protocol recovered")),
                encoding="utf-8",
            )
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        message = {
            "type": "item.completed",
            "item": {
                "id": "message-1",
                "type": "agent_message",
                "text": "to=functions.exec code\nconst patch = 'not executed'; tools.apply_patch(patch)",
            },
        }
        return SimpleNamespace(
            returncode=0,
            stdout="\n".join(
                [
                    '{"type":"thread.started","thread_id":"sess-9"}',
                    json.dumps(message),
                ]
            ),
            stderr="",
        )

    monkeypatch.setattr(agent_codex, "run_process_tree", fake_run)

    result = codex_agent_turn(
        phase="build",
        sandbox="workspace-write",
        cwd=tmp_path,
        resume_session=None,
        prompt="build autonomously",
        output_schema=control_envelope_schema(),
        allow_incomplete_resume=True,
    )

    assert len(captured) == 2
    assert captured[1]["argv"][-3:] == ["resume", "sess-9", "-"]
    assert str(captured[1]["input"]).startswith("PROTOCOL RECOVERY:")
    assert result.metrics["protocol_recovery_count"] == 1
    assert result.metrics["simulated_tool_call_message_count"] == 1
    assert result.metrics["same_session_continuation_stop_reason"] == "envelope_emitted"


def test_codex_agent_turn_stops_after_repeated_simulated_tool_text(
    monkeypatch,
    tmp_path,
) -> None:
    captured: list[dict[str, object]] = []

    def fake_run(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        captured.append({"argv": argv, "input": input})
        out = Path(argv[argv.index("--output-last-message") + 1])
        simulated = "to=functions.exec code\ntools.exec_command({cmd:'false'})"
        out.write_text(simulated, encoding="utf-8")
        return SimpleNamespace(
            returncode=0,
            stdout="\n".join(
                [
                    '{"type":"thread.started","thread_id":"sess-9"}',
                    json.dumps(
                        {
                            "type": "item.completed",
                            "item": {
                                "id": f"message-{len(captured)}",
                                "type": "agent_message",
                                "text": simulated,
                            },
                        }
                    ),
                    json.dumps(
                        {
                            "type": "item.completed",
                            "item": {
                                "id": f"tool-{len(captured)}",
                                "type": "mcp_tool_call",
                                "name": "fetch_capture_summary",
                                "status": "completed",
                            },
                        }
                    ),
                ]
            ),
            stderr="",
        )

    monkeypatch.setattr(agent_codex, "run_process_tree", fake_run)

    with pytest.raises(CodexAgentTurnError, match="invalid control envelope") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session=None,
            prompt="build autonomously",
            output_schema=control_envelope_schema(),
            allow_incomplete_resume=True,
        )

    assert len(captured) == 2
    assert raised.value.metrics["protocol_recovery_count"] == 1
    assert raised.value.metrics["invalid_envelope_recovery_count"] == 0
    assert raised.value.metrics["simulated_tool_call_message_count"] == 2
    assert (
        raised.value.metrics["same_session_continuation_stop_reason"]
        == "protocol_recovery_exhausted"
    )


def test_codex_agent_turn_recovers_once_from_invalid_nonempty_envelope(
    monkeypatch,
    tmp_path,
) -> None:
    captured: list[dict[str, object]] = []

    def fake_run(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        captured.append({"argv": argv, "input": input})
        out = Path(argv[argv.index("--output-last-message") + 1])
        if len(captured) == 1:
            out.write_text("handoff summary, not an envelope", encoding="utf-8")
            return SimpleNamespace(
                returncode=0,
                stdout='{"type":"thread.started","thread_id":"sess-9"}\n',
                stderr="",
            )
        out.write_text(
            json.dumps(_valid_build_finish_envelope("schema recovered")),
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(agent_codex, "run_process_tree", fake_run)

    result = codex_agent_turn(
        phase="build",
        sandbox="workspace-write",
        cwd=tmp_path,
        resume_session=None,
        prompt="build autonomously",
        output_schema=control_envelope_schema(),
        allow_incomplete_resume=True,
    )

    assert len(captured) == 2
    assert str(captured[1]["input"]).startswith("PROTOCOL RECOVERY:")
    assert result.metrics["invalid_envelope_recovery_count"] == 1
    assert result.metrics["same_session_continuation_stop_reason"] == "envelope_emitted"


def test_codex_agent_turn_stops_after_repeated_invalid_nonempty_envelope(
    monkeypatch,
    tmp_path,
) -> None:
    captured: list[dict[str, object]] = []

    def fake_run(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        captured.append({"argv": argv, "input": input})
        out = Path(argv[argv.index("--output-last-message") + 1])
        out.write_text("still not a control envelope", encoding="utf-8")
        return SimpleNamespace(
            returncode=0,
            stdout="\n".join(
                [
                    '{"type":"thread.started","thread_id":"sess-9"}',
                    json.dumps(
                        {
                            "type": "item.completed",
                            "item": {
                                "id": f"tool-{len(captured)}",
                                "type": "mcp_tool_call",
                                "name": "validate_draft",
                                "status": "completed",
                            },
                        }
                    ),
                ]
            ),
            stderr="",
        )

    monkeypatch.setattr(agent_codex, "run_process_tree", fake_run)

    with pytest.raises(CodexAgentTurnError, match="invalid control envelope") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session=None,
            prompt="build autonomously",
            output_schema=control_envelope_schema(),
            allow_incomplete_resume=True,
        )

    assert len(captured) == 2
    assert raised.value.metrics["protocol_recovery_count"] == 0
    assert raised.value.metrics["invalid_envelope_recovery_count"] == 1
    assert (
        raised.value.metrics["same_session_continuation_stop_reason"]
        == "invalid_envelope_recovery_exhausted"
    )


def test_codex_agent_turn_stops_after_agent_message_without_tool_progress(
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
            returncode=0,
            stdout="\n".join(
                [
                    '{"type":"thread.started","thread_id":"sess-9"}',
                    '{"type":"item.completed","item":{"id":"message-1","type":"agent_message","text":"done"}}',
                ]
            ),
            stderr="",
        )

    monkeypatch.setattr(agent_codex, "run_process_tree", fake_run)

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

    assert len(captured) == 1
    assert raised.value.metrics["same_session_continuation_count"] == 0
    assert (
        raised.value.metrics["same_session_continuation_stop_reason"]
        == "agent_message_without_envelope"
    )


def test_codex_agent_turn_does_not_continue_without_a_persisted_session(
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
            returncode=0,
            stdout=(
                '{"type":"item.completed","item":{"id":"tool-1","type":"mcp_tool_call","name":"inspect_apex_evidence"}}\n'
            ),
            stderr="",
        )

    monkeypatch.setattr(agent_codex, "run_process_tree", fake_run)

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

    assert len(captured) == 1
    assert raised.value.metrics["same_session_continuation_count"] == 0
    assert raised.value.metrics["same_session_continuation_stop_reason"] == "missing_session"


def test_codex_agent_turn_rejects_a_changed_session_identity_during_continuation(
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
        session = "sess-9" if len(captured) == 1 else "sess-other"
        return SimpleNamespace(
            returncode=0,
            stdout=(
                f'{{"type":"thread.started","thread_id":"{session}"}}\n'
                f'{{"type":"item.completed","item":{{"id":"tool-{len(captured)}","type":"mcp_tool_call","name":"inspect_apex_evidence"}}}}\n'
            ),
            stderr="",
        )

    monkeypatch.setattr(agent_codex, "run_process_tree", fake_run)

    with pytest.raises(CodexAgentTurnError, match="changed session identity") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session=None,
            prompt="build autonomously",
            output_schema=control_envelope_schema(),
            allow_incomplete_resume=True,
        )

    assert len(captured) == 2
    assert captured[1][-3:] == ["resume", "sess-9", "-"]
    assert raised.value.metrics["session_identity_mismatch_count"] == 1
    assert (
        raised.value.metrics["same_session_continuation_stop_reason"]
        == "session_identity_mismatch"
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

    monkeypatch.setattr(agent_codex, "run_process_tree", fake_run)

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
    assert all(
        item["argv"][-3:] == ["resume", "sess-9", "-"]
        for item in captured[1:]
    )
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
    assert raised.value.metrics["same_session_continuation_stop_reason"] == "limit_reached"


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
                        "payload_json": json.dumps(
                            {
                                "scripts": ["0.py"],
                                "codecs": ["0.codec.html"],
                                "router": "router.py",
                                "active_crawl": {
                                    "worthwhile": False,
                                    "reason": "fixture has no periodic discovery evidence",
                                },
                                "live_checks": [
                                    {
                                        "url": "https://example.test/",
                                        "page_type": "page",
                                        "page_role": "other",
                                        "crawler": "0.py",
                                        "source_capture_ids": [1],
                                        "record_types": ["page"],
                                        "required_fields": ["source_url", "title"],
                                        "min_records": 1,
                                    }
                                ],
                                "knowledge": {
                                    "no_candidate_reason": "test fixture produced no reusable cross-site lesson"
                                },
                            }
                        ),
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

    monkeypatch.setattr(agent_codex, "run_process_tree", fake_run)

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

    monkeypatch.setattr(agent_codex, "run_process_tree", fake_run)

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


def test_codex_agent_turn_does_not_accept_failed_attempt_envelope(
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
        out = Path(argv[argv.index("--output-last-message") + 1])
        out.write_text(
            json.dumps(_valid_build_finish_envelope("stale")),
            encoding="utf-8",
        )
        return SimpleNamespace(
            returncode=1,
            stdout="",
            stderr="unknown configuration field `old_option`",
        )

    monkeypatch.setattr(agent_codex, "run_process_tree", fake_run)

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
    assert raised.value.metrics["final_message_bytes"] > 0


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

    monkeypatch.setattr(agent_codex, "run_process_tree", fake_run)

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


def test_codex_agent_turn_does_not_retry_after_boundary_violation(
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
            returncode=0,
            stdout="\n".join(
                [
                    '{"type":"thread.started","thread_id":"sess-7"}',
                    json.dumps(
                        {
                            "type": "item.completed",
                            "item": {
                                "id": "unsafe-command",
                                "type": "command_execution",
                                "command": "cat ../private-evaluation.json",
                            },
                        }
                    ),
                ]
            ),
            stderr="",
        )

    monkeypatch.setattr(agent_codex, "run_process_tree", fake_run)

    with pytest.raises(CodexAgentTurnError, match="filesystem reference boundary") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session="sess-7",
            prompt="continue",
            output_schema=control_envelope_schema(),
            allow_incomplete_resume=True,
        )

    assert len(captured) == 1
    assert raised.value.metrics["same_session_continuation_count"] == 0


def test_codex_agent_turn_uses_agent_database_env(monkeypatch, tmp_path) -> None:
    captured: dict = {}
    induction_state_path = str(
        tmp_path.parent / f".{tmp_path.name}-private-induction-state.json"
    )
    monkeypatch.setenv("PYTHONPATH", "/private/repo:/private/reference")
    monkeypatch.setenv("OPENAI_API_KEY", "provider-secret")
    monkeypatch.setenv("HOME", "/private/home")
    monkeypatch.setenv("WEBARCHIVER_DATABASE_URL", "postgresql://owner:secret@db/webarchiver")
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_AGENT_DATABASE_URL", "postgresql://site_ai_agent:pw@db/webarchiver")
    monkeypatch.setattr(
        agent_codex,
        "run_process_tree",
        _fake_run_factory(captured, _valid_build_finish_envelope("site needs no crawler")),
    )

    codex_agent_turn(
        phase="build",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=control_envelope_schema(),
        config_overrides=['service_tier="fast"'],
        mcp_env={
            "WEBARCHIVER_SITE_AI_MCP_APEX_ID": "7",
            "WEBARCHIVER_DATABASE_URL": "postgresql://site_ai_agent:pw@db/webarchiver",
            INDUCTION_STATE_ENV: induction_state_path,
        },
    )

    argv = captured["argvs"][0]
    assert 'service_tier="fast"' in argv
    assert "mcp_servers.webarchiver.env_vars" in " ".join(argv)
    mcp_env_vars = json.loads(
        next(
            item for item in argv
            if item.startswith("mcp_servers.webarchiver.env_vars=")
        ).split("=", 1)[1]
    )
    assert "PYTHONPATH" in mcp_env_vars
    shell_exclude = next(
        item
        for item in argv
        if item.startswith("shell_environment_policy.exclude=")
    )
    excluded_names = json.loads(shell_exclude.split("=", 1)[1])
    assert "PYTHONPATH" in excluded_names
    assert "OPENAI_API_KEY" in excluded_names
    assert "HOME" in excluded_names
    assert "WEBARCHIVER_SITE_AI_MCP_APEX_ID" in excluded_names
    assert INDUCTION_STATE_ENV in excluded_names
    assert "WEBARCHIVER_DATABASE_URL" in excluded_names
    assert SQLALCHEMY_CEXT_RUNTIME_ENV in excluded_names
    assert SQLALCHEMY_CEXT_RUNTIME_ENV in " ".join(argv)
    assert "mcp_servers.webarchiver.default_tools_approval_mode=approve" in argv
    assert "mcp_servers.webarchiver.required=true" in argv
    assert "WEBARCHIVER_SITE_AI_MCP_APEX_ID" in captured["envs"][0]
    assert (
        captured["envs"][0][SQLALCHEMY_CEXT_RUNTIME_ENV]
        == SQLALCHEMY_CEXT_RUNTIME_DISABLED
    )
    assert "postgresql://site_ai_agent:pw@db/webarchiver" not in " ".join(argv)
    assert captured["envs"][0]["WEBARCHIVER_DATABASE_URL"] == "postgresql://site_ai_agent:pw@db/webarchiver"
    broker_pythonpath = captured["envs"][0]["PYTHONPATH"]
    assert all(Path(item).is_absolute() for item in broker_pythonpath.split(os.pathsep))
    assert broker_pythonpath not in " ".join(argv)
    assert captured["envs"][0]["OPENAI_API_KEY"] == "provider-secret"
    assert "provider-secret" not in " ".join(argv)
    assert induction_state_path not in " ".join(argv)
    assert captured["envs"][0][INDUCTION_STATE_ENV] == induction_state_path


def test_codex_agent_turn_rejects_additional_workspace_roots(monkeypatch, tmp_path) -> None:
    captured: dict = {}
    monkeypatch.setattr(
        agent_codex,
        "run_process_tree",
        _fake_run_factory(captured, _valid_build_finish_envelope("x")),
    )

    with pytest.raises(CodexAgentTurnError, match="additional workspace roots are forbidden"):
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


def test_codex_agent_turn_rejects_legacy_or_widened_sandbox(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(
        agent_codex,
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
        agent_codex,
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


@pytest.mark.parametrize("model", ["gpt-5.6-terra", "gpt-5.6-sol"])
def test_codex_agent_turn_accepts_explicit_allowlisted_models(monkeypatch, tmp_path, model) -> None:
    captured: dict = {}
    monkeypatch.setattr(
        agent_codex,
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
    assert result.metrics["model_policy"]["allowed_models"] == list(SITE_AI_CODEX_ALLOWED_MODELS)


def test_codex_agent_turn_uses_only_the_dedicated_model_environment(monkeypatch, tmp_path) -> None:
    captured: dict = {}
    monkeypatch.setenv("WEBARCHIVER_CODEX_MODEL", "untrusted-legacy-model")
    monkeypatch.setenv(SITE_AI_CODEX_MODEL_ENV, "gpt-5.6-terra")
    monkeypatch.setattr(
        agent_codex,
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
        agent_codex,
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
    monkeypatch.setenv("WEBARCHIVER_CODEX_REASONING_EFFORT", "low")
    monkeypatch.setenv(SITE_AI_CODEX_REASONING_EFFORT_ENV, "high")
    monkeypatch.setattr(
        agent_codex,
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


def test_codex_agent_turn_rejects_arbitrary_model_and_reasoning_overrides(monkeypatch, tmp_path) -> None:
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
        'permissions.site_ai={network={enabled=true}}',
        'sandbox_mode="danger-full-access"',
        'sandbox_workspace_write.network_access=true',
        "features.shell_snapshot=true",
        "features.use_legacy_landlock=true",
        "use_legacy_landlock=true",
        'mcp_servers.untrusted.command="/bin/true"',
        'developer_instructions="unsafe"',
        'hooks={}',
        'model_provider="unsafe"',
        'model_providers.unsafe={base_url="https://unsafe.invalid"}',
        'features.browser_use=true',
        'features.plugins=true',
        'web_search="live"',
        'unknown_setting=true',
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


def test_codex_agent_turn_never_retries_with_another_model(monkeypatch, tmp_path) -> None:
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

    monkeypatch.setattr(agent_codex, "run_process_tree", unavailable)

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
        next(
            item
            for item in argv
            if item.startswith("model_reasoning_effort=")
        )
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
    assert len(raised.value.metrics["prompt_sha256"]) == 64
    assert raised.value.metrics["model_policy"]["fallback_policy"] == {
        "mode": "explicit_new_run_only",
        "automatic_retry": False,
        "allowed_alternatives": ["gpt-5.6-sol"],
    }


def test_codex_agent_turn_wraps_timeout_with_partial_telemetry(monkeypatch, tmp_path) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-codex-home"
    rollout_dir = codex_home / "sessions" / "2026" / "07" / "21"
    rollout_dir.mkdir(parents=True)
    rollout_path = rollout_dir / f"rollout-2026-07-21T20-26-24-{session_id}.jsonl"
    rollout_path.write_text(
        "\n".join(
            (
                json.dumps(
                    {
                        "type": "response_item",
                        "payload": {"text": "private-session-prompt"},
                    }
                ),
                json.dumps(
                    {
                        "type": "event_msg",
                        "payload": {
                            "type": "token_count",
                            "info": {
                                "total_token_usage": {
                                    "input_tokens": 3779389,
                                    "cached_input_tokens": 3387136,
                                    "output_tokens": 20607,
                                    "reasoning_output_tokens": 12951,
                                    "total_tokens": 3799996,
                                }
                            },
                        },
                    }
                ),
            )
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    output = (
        f'{{"type":"thread.started","thread_id":"{session_id}"}}\n'
        '{"type":"turn.started"}\n'
    )

    def timeout_run(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        raise subprocess.TimeoutExpired(argv, timeout, output=output)

    monkeypatch.setattr(agent_codex, "run_process_tree", timeout_run)

    with pytest.raises(CodexAgentTurnError, match="timed out") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session=None,
            prompt="author",
            output_schema=control_envelope_schema(),
            timeout=0.01,
            codex_home=codex_home,
        )

    metrics = raised.value.metrics
    assert metrics["model_invoked"] is True
    assert metrics["usage"] == {
        "cached_input_tokens": 3387136,
        "input_tokens": 3779389,
        "output_tokens": 20607,
        "reasoning_output_tokens": 12951,
        "uncached_input_tokens": 392253,
        "total_tokens": 3799996,
    }
    assert metrics["attempts"][0]["timed_out"] is True
    assert metrics["attempts"][0]["usage_source"] == "host_session_rollout"
    assert metrics["timed_out"] is True
    assert raised.value.timed_out is True
    assert metrics["unified_exec_enabled"] is True
    assert len(metrics["output_schema_sha256"]) == 64
    encoded_metrics = json.dumps(metrics)
    assert session_id not in encoded_metrics
    assert str(codex_home) not in encoded_metrics
    assert "private-session-prompt" not in encoded_metrics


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


def test_codex_agent_turn_stream_watchdog_stops_at_completed_tool_limit(
    monkeypatch,
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-stream-tool-home"
    codex_home.mkdir()
    monkeypatch.setenv(
        agent_codex.SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS_ENV,
        "2",
    )
    events = [
        {"type": "thread.started", "thread_id": session_id},
        {
            "type": "item.completed",
            "item": {"id": "tool-1", "type": "mcp_tool_call", "name": "one"},
        },
        {
            "type": "item.completed",
            "item": {"id": "tool-1", "type": "mcp_tool_call", "name": "one"},
        },
        {
            "type": "item.completed",
            "item": {"id": "tool-2", "type": "mcp_tool_call", "name": "two"},
        },
    ]
    monkeypatch.setattr(agent_codex, "run_process_tree", _streaming_run(events))

    with pytest.raises(CodexAgentTurnError, match="stream budget exhausted") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt="explore",
            output_schema=control_envelope_schema(),
            codex_home=codex_home,
        )

    metrics = raised.value.metrics
    assert raised.value.budget_exhausted is True
    assert raised.value.inconclusive is True
    assert raised.value.timed_out is False
    assert metrics["budget_exhausted"] is True
    assert metrics["inconclusive"] is True
    assert metrics["quality_failure"] is False
    assert metrics["evaluation_classification"] == "inconclusive"
    assert metrics["stream_budget"]["observer_attached"] is True
    assert metrics["stream_budget"]["exhausted_limit"] == "completed_tool_calls"
    assert metrics["stream_budget"]["observed"]["completed_tool_calls"] == 2
    assert metrics["tool_call_count"] == 2


def test_stream_budget_does_not_treat_cli_file_change_path_as_model_visible(
    monkeypatch,
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-stream-file-home"
    codex_home.mkdir()
    private_root = tmp_path.parent / "private-artifacts"
    monkeypatch.setenv("WEBARCHIVER_LOCAL_ARTIFACT_ROOT", str(private_root))
    monkeypatch.setenv(
        agent_codex.SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS_ENV,
        "2",
    )
    events = [
        {"type": "thread.started", "thread_id": session_id},
        {
            "type": "item.completed",
            "item": {
                "id": "patch-1",
                "type": "file_change",
                "changes": [
                    {
                        "path": str(private_root / "plans.py"),
                        "kind": "update",
                    }
                ],
            },
        },
        {
            "type": "item.completed",
            "item": {"id": "tool-2", "type": "mcp_tool_call", "name": "two"},
        },
    ]
    monkeypatch.setattr(agent_codex, "run_process_tree", _streaming_run(events))

    with pytest.raises(CodexAgentTurnError, match="stream budget exhausted") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt="explore",
            output_schema=control_envelope_schema(),
            codex_home=codex_home,
        )

    assert raised.value.budget_exhausted is True
    audit = raised.value.metrics["model_visible_leakage_audit"]
    assert audit["passed"] is True
    assert audit["category_counts"] == {}


@pytest.mark.parametrize(
    ("limit_name", "limit_env", "limit_value", "expected_observed"),
    (
        (
            "cumulative_total_tokens",
            agent_codex.SITE_AI_CODEX_STREAM_MAX_CUMULATIVE_TOTAL_TOKENS_ENV,
            100,
            110,
        ),
        (
            "uncached_input_plus_output_tokens",
            agent_codex.SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS_ENV,
            30,
            30,
        ),
    ),
)
def test_codex_agent_turn_stream_watchdog_tails_isolated_rollout_token_count(
    monkeypatch,
    tmp_path,
    limit_name,
    limit_env,
    limit_value,
    expected_observed,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-{limit_name}-home"
    rollout_dir = codex_home / "sessions" / "2026" / "07" / "25"
    rollout_dir.mkdir(parents=True)
    rollout = rollout_dir / f"rollout-2026-07-25T12-00-00-{session_id}.jsonl"

    def token_event(input_tokens, cached_input_tokens, output_tokens):
        return {
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {
                    "total_token_usage": {
                        "input_tokens": input_tokens,
                        "cached_input_tokens": cached_input_tokens,
                        "output_tokens": output_tokens,
                        "reasoning_output_tokens": 1,
                    }
                },
            },
        }

    rollout.write_text(
        json.dumps(token_event(20, 15, 5), separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv(limit_env, str(limit_value))
    if limit_name == "cumulative_total_tokens":
        monkeypatch.setenv(
            agent_codex.SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS_ENV,
            "1000",
        )
    else:
        monkeypatch.setenv(
            agent_codex.SITE_AI_CODEX_STREAM_MAX_CUMULATIVE_TOTAL_TOKENS_ENV,
            "1000",
        )

    def append_rollout(index):
        if index != 1:
            return
        with rollout.open("a", encoding="utf-8") as stream:
            stream.write(
                json.dumps(token_event(100, 80, 10), separators=(",", ":"))
                + "\n"
            )

    events = [
        {"type": "thread.started", "thread_id": session_id},
        {
            "type": "item.completed",
            "item": {"id": "message-1", "type": "agent_message", "text": "working"},
        },
    ]
    monkeypatch.setattr(
        agent_codex,
        "run_process_tree",
        _streaming_run(events, before_event=append_rollout),
    )

    with pytest.raises(CodexAgentTurnError, match="stream budget exhausted") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=session_id,
            prompt="build",
            output_schema=control_envelope_schema(),
            codex_home=codex_home,
        )

    stream_budget = raised.value.metrics["stream_budget"]
    assert stream_budget["observer_attached"] is True
    assert stream_budget["exhausted_limit"] == limit_name
    assert stream_budget["observed"][limit_name] == expected_observed
    assert raised.value.metrics["usage"]["total_tokens"] == 110


def test_codex_stream_tool_budget_persists_across_host_validation_resume(
    monkeypatch,
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-stream-resume-home"
    codex_home.mkdir()
    monkeypatch.setenv(
        agent_codex.SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS_ENV,
        "2",
    )
    envelope = {
        "action": "finish",
        "reason": "one",
        "payload_json": json.dumps(
            {
                "scripts": ["0.py"],
                "codecs": ["0.codec.html"],
                "router": "router.py",
                "active_crawl": {
                    "worthwhile": False,
                    "reason": "fixture has no periodic discovery evidence",
                },
                "live_checks": [
                    {
                        "url": "https://example.test/item",
                        "page_type": "detail",
                        "page_role": "detail",
                        "crawler": "0.py",
                        "source_capture_ids": [1],
                        "record_types": ["item"],
                        "required_fields": ["source_url", "body"],
                        "primary_content_fields": ["body"],
                        "reason": "representative detail content",
                    }
                ],
                "knowledge": {"no_candidate_reason": "no reusable lesson"},
            }
        ),
    }
    first_events = [
        {"type": "thread.started", "thread_id": session_id},
        {
            "type": "item.completed",
            "item": {"id": "tool-1", "type": "mcp_tool_call", "name": "one"},
        },
    ]
    monkeypatch.setattr(
        agent_codex,
        "run_process_tree",
        _streaming_run(first_events, envelope=envelope),
    )
    first = codex_agent_turn(
        phase="build",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=control_envelope_schema(),
        codex_home=codex_home,
    )
    assert first.metrics["stream_budget"]["observed"]["completed_tool_calls"] == 1

    second_events = [
        {"type": "thread.started", "thread_id": session_id},
        {
            "type": "item.completed",
            "item": {"id": "tool-2", "type": "mcp_tool_call", "name": "two"},
        },
    ]
    monkeypatch.setattr(
        agent_codex,
        "run_process_tree",
        _streaming_run(second_events),
    )
    with pytest.raises(CodexAgentTurnError) as raised:
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=session_id,
            prompt="continue",
            output_schema=control_envelope_schema(),
            codex_home=codex_home,
        )

    budget = raised.value.metrics["stream_budget"]
    assert budget["exhausted_limit"] == "completed_tool_calls"
    assert budget["observed"]["completed_tool_calls"] == 2
    persisted = (codex_home / agent_codex.SITE_AI_CODEX_STREAM_BUDGET_STATE).read_text(
        encoding="utf-8"
    )
    assert session_id not in persisted


def test_codex_agent_turn_records_usage_without_tool_payloads(monkeypatch, tmp_path) -> None:
    captured: dict = {}
    stdout = "\n".join([
        '{"type":"thread.started","thread_id":"sess-8"}',
        '{"type":"item.started","item":{"id":"x","type":"mcp_tool_call","tool":"call_tool"}}',
        '{"type":"item.completed","item":{"id":"x","type":"mcp_tool_call","tool":"call_tool","arguments":{"name":"induce_page_codec","arguments":{"codec_html":"secret"}}}}',
        '{"type":"turn.completed","usage":{"input_tokens":100,"cached_input_tokens":40,"output_tokens":20,"reasoning_output_tokens":5}}',
    ])
    monkeypatch.setattr(
        agent_codex,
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

    assert result.metrics["usage"] == {
        "cached_input_tokens": 40,
        "input_tokens": 100,
        "output_tokens": 20,
        "reasoning_output_tokens": 5,
        "uncached_input_tokens": 60,
        "total_tokens": 120,
    }
    assert result.metrics["completed_item_count"] == 1
    assert result.metrics["completed_item_type_counts"] == {"mcp_tool_call": 1}
    assert result.metrics["completed_agent_message_item_count"] == 0
    assert result.metrics["tool_call_count"] == 1
    assert result.metrics["tool_name_counts"] == {"induce_page_codec": 1}
    assert len(result.metrics["prompt_sha256"]) == 64
    assert len(result.metrics["launch_config_fingerprint_sha256"]) == 64
    assert "model_response_count" not in result.metrics
    assert "secret" not in json.dumps(result.metrics)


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
                "command": "cat ../.artifacts/site-ai-codex-eval/prior.json",
            },
        }
    )
    monkeypatch.setattr(
        agent_codex,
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
        agent_codex,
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
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "id": "rtk-instructions",
                "type": "command_execution",
                "command": command,
            },
        }
    )
    monkeypatch.setattr(
        agent_codex,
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


def test_codex_agent_turn_parses_stringified_meta_tool_arguments(monkeypatch, tmp_path) -> None:
    captured: dict = {}
    stdout = "\n".join([
        '{"type":"thread.started","thread_id":"sess-9"}',
        '{"type":"item.completed","item":{"id":"x","type":"mcp_tool_call","tool":"call_tool",'
        '"arguments":"{\\"name\\":\\"validate_codec\\",\\"arguments\\":{\\"codec_path\\":\\"0.codec.html\\"}}"}}',
        '{"type":"turn.completed","usage":{"input_tokens":1,"output_tokens":1}}',
    ])
    monkeypatch.setattr(
        agent_codex,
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

    assert result.metrics["tool_name_counts"] == {"validate_codec": 1}


def test_codex_agent_turn_records_direct_build_evidence_tool(monkeypatch, tmp_path) -> None:
    captured: dict = {}
    stdout = "\n".join([
        '{"type":"thread.started","thread_id":"sess-10"}',
        json.dumps(
            {
                "type": "item.completed",
                "item": {
                    "id": "x",
                    "type": "mcp_tool_call",
                    "tool": BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
                    "arguments": {},
                    "result": {"isError": False},
                },
            }
        ),
        '{"type":"turn.completed","usage":{"input_tokens":1,"output_tokens":1}}',
    ])
    monkeypatch.setattr(
        agent_codex,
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

    assert result.metrics["tool_call_count"] == 1
    assert result.metrics["tool_name_counts"] == {
        BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME: 1
    }
    assert result.metrics["tool_error_name_counts"] == {}


def test_codex_agent_turn_marks_protocol_level_tool_errors(monkeypatch, tmp_path) -> None:
    captured: dict = {}
    stdout = "\n".join([
        '{"type":"thread.started","thread_id":"sess-11"}',
        json.dumps(
            {
                "type": "item.completed",
                "item": {
                    "id": "x",
                    "type": "mcp_tool_call",
                    "tool": BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
                    "arguments": {},
                    "result": {"isError": True},
                },
            }
        ),
        '{"type":"turn.completed","usage":{"input_tokens":1,"output_tokens":1}}',
    ])
    monkeypatch.setattr(
        agent_codex,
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

    assert result.metrics["tool_name_counts"] == {
        BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME: 1
    }
    assert result.metrics["tool_error_name_counts"] == {
        BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME: 1
    }


def test_codex_attempt_aggregation_preserves_exact_completed_item_counts() -> None:
    attempts = [
        {
            "kind": "resume",
            "elapsed_seconds": 1.5,
            "event_count": 4,
            "event_type_counts": {"item.completed": 2, "turn.completed": 1},
            "completed_item_count": 2,
            "completed_item_type_counts": {
                "agent_message": 1,
                "mcp_tool_call": 1,
            },
            "completed_agent_message_item_count": 1,
            "tool_call_count": 1,
            "tool_name_counts": {"inspect_apex_evidence": 1},
            "tool_error_name_counts": {},
            "usage": {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12},
        },
        {
            "kind": "initial",
            "elapsed_seconds": 2.0,
            "event_count": 5,
            "event_type_counts": {"item.completed": 3, "turn.completed": 1},
            "completed_item_count": 3,
            "completed_item_type_counts": {
                "agent_message": 2,
                "file_change": 1,
            },
            "completed_agent_message_item_count": 2,
            "tool_call_count": 1,
            "tool_name_counts": {"file_change": 1},
            "tool_error_name_counts": {},
            "usage": {
                "cached_input_tokens": 4,
                "input_tokens": 20,
                "output_tokens": 3,
                "total_tokens": 23,
            },
        },
    ]

    metrics = agent_codex._aggregate_attempts(attempts)

    assert metrics["event_count"] == 9
    assert metrics["event_type_counts"] == {
        "item.completed": 5,
        "turn.completed": 2,
    }
    assert metrics["completed_item_count"] == 5
    assert metrics["completed_item_type_counts"] == {
        "agent_message": 3,
        "file_change": 1,
        "mcp_tool_call": 1,
    }
    assert metrics["completed_agent_message_item_count"] == 3
    assert metrics["usage"] == {
        "cached_input_tokens": 4,
        "input_tokens": 30,
        "output_tokens": 5,
        "uncached_input_tokens": 26,
        "total_tokens": 35,
    }
