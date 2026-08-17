from __future__ import annotations

import hashlib
import json
import os
import shlex
import stat
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from webarchiver.runtime_safety import (
    SQLALCHEMY_CEXT_RUNTIME_DISABLED,
    SQLALCHEMY_CEXT_RUNTIME_ENV,
)
from webarchiver.site_ai import agent_codex
from webarchiver.site_ai import mcp_server, mcp_stdio_probe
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
from webarchiver.site_ai.agent_reference import build_agent_reference_tree
from webarchiver.site_ai.authoring_tool_broker import AuthoringToolBroker
from webarchiver.site_ai.mcp_runtime import BROKER_SOCKET_ENV, BROKER_TOKEN_ENV
from webarchiver.site_ai.review_assets import ApprovedKnowledgeSnapshot
from webarchiver.site_ai.tool_catalog import (
    BUILD_DIRECT_TOOL_NAMES,
    BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
    VALIDATION_REVISION_DIRECT_TOOL_NAMES,
)

_REAL_RESOLVE_NATIVE_CODEX_HELPER = agent_codex._resolve_native_codex_helper
_REAL_PREPARE_SITE_AI_CODEX_HOME = agent_codex.prepare_site_ai_codex_home
_REAL_ASSERT_EFFECTIVE_MCP_SURFACE = agent_codex._assert_effective_site_ai_mcp_surface
_REAL_AUDIT_CODEX_ROLLOUT = agent_codex.audit_codex_rollout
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

    def prepare_home(path, **_kwargs):
        target = Path(path)
        target.mkdir(mode=0o700, parents=True, exist_ok=True)
        config_path = target / "config.toml"
        if not config_path.exists():
            config_path.write_text("", encoding="utf-8")
        return {
            "isolated_codex_home": True,
            "provider_selected": True,
            "provider_table_copied": True,
            "auth_copied": True,
        }

    monkeypatch.setattr(
        agent_codex,
        "prepare_site_ai_codex_home",
        prepare_home,
    )
    monkeypatch.setattr(
        agent_codex,
        "_assert_effective_site_ai_mcp_surface",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        agent_codex,
        "audit_codex_rollout",
        lambda codex_home, session_id, **kwargs: (
            agent_codex.audit_model_visible_value("")
            if str(session_id or "").startswith("sess-")
            else _REAL_AUDIT_CODEX_ROLLOUT(
                codex_home,
                session_id,
                **kwargs,
            )
        ),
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

    with pytest.raises(
        CodexAgentTurnError, match="native sandbox helper is unavailable"
    ):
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
    native_runtime_root = tmp_path / "codex-agent-native-runtime"
    monkeypatch.setattr(
        agent_codex,
        "site_ai_codex_anonymous_runtime_root",
        lambda: runtime_root,
    )
    monkeypatch.setattr(
        agent_codex,
        "site_ai_codex_anonymous_native_runtime_root",
        lambda: native_runtime_root,
    )
    session_root = runtime_root / ("session-" + "a" * 32)
    workspace = session_root / "workspace"
    codex_home = session_root / "codex-home"
    workspace.mkdir(parents=True)
    codex_home.mkdir()
    source_root = tmp_path / "source-native"
    source_helper = source_root / "bin" / "codex"
    source_code_mode_host = source_root / "bin" / "codex-code-mode-host"
    source_zsh = source_root / "codex-resources" / "zsh" / "bin" / "zsh"
    source_helper.parent.mkdir(parents=True)
    source_zsh.parent.mkdir(parents=True)
    for source in (source_helper, source_code_mode_host, source_zsh):
        source.write_bytes(b"\x7fELFtest")
        source.chmod(0o755)

    helper, native_root = agent_codex._prepare_anonymous_codex_native_runtime(
        codex_home,
        source_helper,
    )

    assert helper == native_root / "bin" / "codex"
    assert native_root == native_runtime_root / session_root.name
    assert native_root.parent != session_root
    code_mode_host = native_root / "bin/codex-code-mode-host"
    assert code_mode_host.is_file()
    assert (native_root / "codex-resources/zsh/bin/zsh").is_file()
    assert helper.stat().st_ino == source_helper.stat().st_ino
    assert code_mode_host.stat().st_ino == source_code_mode_host.stat().st_ino
    assert sorted(
        str(path.relative_to(native_root))
        for path in native_root.rglob("*")
        if path.is_file()
    ) == [
        "bin/codex",
        "bin/codex-code-mode-host",
        "codex-resources/zsh/bin/zsh",
    ]
    assert (
        agent_codex.audit_model_visible_value(
            {
                "helper": str(helper),
                "code_mode_host": str(code_mode_host),
                "shell": str(native_root / "codex-resources/zsh/bin/zsh"),
            },
            forbidden_values={"host_path": [str(source_root)]},
            allowed_literals=[str(native_root)],
        )["passed"]
        is True
    )
    repeated_helper, repeated_root = (
        agent_codex._prepare_anonymous_codex_native_runtime(
            codex_home,
            source_helper,
        )
    )
    assert (repeated_helper, repeated_root) == (helper, native_root)

    agent_codex.cleanup_site_ai_codex_home(codex_home)

    assert not native_root.exists()
    assert codex_home.is_dir()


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
        agent_codex,
        "site_ai_codex_anonymous_runtime_root",
        lambda: runtime_root,
    )
    monkeypatch.setattr(
        agent_codex,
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


def test_anonymous_native_runtime_cleanup_rejects_extra_entry(
    monkeypatch,
    tmp_path,
) -> None:
    codex_home, native_root, expected_files = _build_anonymous_native_cleanup_tree(
        monkeypatch, tmp_path
    )
    unexpected = native_root / "unexpected"
    unexpected.write_bytes(b"must-not-delete")

    with pytest.raises(
        CodexAgentTurnError,
        match="anonymous Codex native runtime cleanup is invalid",
    ):
        agent_codex._cleanup_anonymous_codex_native_runtime(codex_home)

    assert unexpected.read_bytes() == b"must-not-delete"
    assert all(path.is_file() for path in expected_files)


def test_anonymous_native_runtime_cleanup_rejects_nested_symlink_without_escape(
    monkeypatch,
    tmp_path,
) -> None:
    codex_home, native_root, expected_files = _build_anonymous_native_cleanup_tree(
        monkeypatch, tmp_path
    )
    outside = tmp_path / "outside-native-cleanup-target"
    outside.write_bytes(b"must-not-delete")
    nested_link = native_root / "codex-resources/zsh/bin/escape"
    nested_link.symlink_to(outside)

    with pytest.raises(
        CodexAgentTurnError,
        match="anonymous Codex native runtime cleanup is invalid",
    ) as caught:
        agent_codex._cleanup_anonymous_codex_native_runtime(codex_home)

    assert outside.read_bytes() == b"must-not-delete"
    assert nested_link.is_symlink()
    assert all(path.is_file() for path in expected_files)
    assert str(outside) not in str(caught.value)


@pytest.mark.parametrize(
    ("relative_target", "unsafe_mode"),
    (
        ("bin/codex", 0o775),
        ("bin/codex-code-mode-host", 0o757),
        ("bin", 0o770),
        ("codex-resources/zsh", 0o707),
    ),
    ids=(
        "group-writable-file",
        "world-writable-file",
        "group-writable-directory",
        "world-writable-directory",
    ),
)
def test_anonymous_native_runtime_cleanup_rejects_unsafe_modes(
    monkeypatch,
    tmp_path,
    relative_target,
    unsafe_mode,
) -> None:
    codex_home, native_root, expected_files = _build_anonymous_native_cleanup_tree(
        monkeypatch, tmp_path
    )
    unsafe_target = native_root / relative_target
    unsafe_target.chmod(unsafe_mode)

    with pytest.raises(CodexAgentTurnError, match="invalid"):
        agent_codex._cleanup_anonymous_codex_native_runtime(codex_home)

    assert native_root.is_dir()
    assert all(path.is_file() for path in expected_files)
    assert unsafe_target.stat().st_mode & 0o777 == unsafe_mode


@pytest.mark.parametrize(
    ("session_name", "codex_home_name", "native_session_name"),
    (
        ("run-" + "d" * 32, "codex-home", None),
        ("session-" + "e" * 32, "not-codex-home", None),
        ("session-" + "f" * 32, "codex-home", "session-" + "0" * 32),
    ),
    ids=("invalid-session-name", "invalid-home-name", "different-native-session"),
)
def test_anonymous_native_runtime_cleanup_ignores_wrong_mapping(
    monkeypatch,
    tmp_path,
    session_name,
    codex_home_name,
    native_session_name,
) -> None:
    codex_home, native_root, expected_files = _build_anonymous_native_cleanup_tree(
        monkeypatch,
        tmp_path,
        session_name=session_name,
        codex_home_name=codex_home_name,
        native_session_name=native_session_name,
    )

    agent_codex._cleanup_anonymous_codex_native_runtime(codex_home)

    assert native_root.is_dir()
    assert all(path.is_file() for path in expected_files)


def test_anonymous_native_runtime_rejects_missing_code_mode_host_without_paths(
    monkeypatch,
    tmp_path,
) -> None:
    runtime_root = tmp_path / "codex-agent-runtime"
    native_runtime_root = tmp_path / "codex-agent-native-runtime"
    monkeypatch.setattr(
        agent_codex,
        "site_ai_codex_anonymous_runtime_root",
        lambda: runtime_root,
    )
    monkeypatch.setattr(
        agent_codex,
        "site_ai_codex_anonymous_native_runtime_root",
        lambda: native_runtime_root,
    )
    session_root = runtime_root / ("session-" + "b" * 32)
    workspace = session_root / "workspace"
    codex_home = session_root / "codex-home"
    workspace.mkdir(parents=True)
    codex_home.mkdir()
    source_root = tmp_path / "private-source-native"
    source_helper = source_root / "bin" / "codex"
    source_zsh = source_root / "codex-resources/zsh/bin/zsh"
    source_helper.parent.mkdir(parents=True)
    source_zsh.parent.mkdir(parents=True)
    for source in (source_helper, source_zsh):
        source.write_bytes(b"\x7fELFtest")
        source.chmod(0o755)

    with pytest.raises(CodexAgentTurnError) as caught:
        agent_codex._prepare_anonymous_codex_native_runtime(
            codex_home,
            source_helper,
        )

    assert str(caught.value) == "anonymous Codex native runtime source is invalid"
    assert str(source_root) not in str(caught.value)
    assert not (native_runtime_root / session_root.name).exists()


def test_anonymous_native_runtime_rejects_group_writable_source(tmp_path) -> None:
    source_root = tmp_path / "private-source-native"
    source_helper = source_root / "bin/codex"
    source_code_mode_host = source_root / "bin/codex-code-mode-host"
    source_zsh = source_root / "codex-resources/zsh/bin/zsh"
    source_helper.parent.mkdir(parents=True)
    source_zsh.parent.mkdir(parents=True)
    for source in (source_helper, source_code_mode_host, source_zsh):
        source.write_bytes(b"\x7fELFtest")
        source.chmod(0o755)
    source_code_mode_host.chmod(0o775)

    with pytest.raises(CodexAgentTurnError) as caught:
        agent_codex._materialize_codex_native_runtime(
            tmp_path / "anonymous-native",
            source_helper,
        )

    assert str(caught.value) == "anonymous Codex native runtime source is invalid"
    assert str(source_root) not in str(caught.value)


def test_existing_native_runtime_rejects_same_size_elf_replacement(tmp_path) -> None:
    source_root = tmp_path / "private-source-native"
    source_helper = source_root / "bin/codex"
    source_code_mode_host = source_root / "bin/codex-code-mode-host"
    source_zsh = source_root / "codex-resources/zsh/bin/zsh"
    source_helper.parent.mkdir(parents=True)
    source_zsh.parent.mkdir(parents=True)
    for source in (source_helper, source_code_mode_host, source_zsh):
        source.write_bytes(b"\x7fELFtest")
        source.chmod(0o755)

    target_root = tmp_path / "anonymous-native"
    target_helper = target_root / "bin/codex"
    target_code_mode_host = target_root / "bin/codex-code-mode-host"
    target_zsh = target_root / "codex-resources/zsh/bin/zsh"
    target_helper.parent.mkdir(parents=True)
    target_zsh.parent.mkdir(parents=True)
    for target in (target_helper, target_code_mode_host, target_zsh):
        target.write_bytes(b"\x7fELFtest")
        target.chmod(0o755)
    target_code_mode_host.write_bytes(b"\x7fELFevil")

    with pytest.raises(CodexAgentTurnError) as caught:
        agent_codex._materialize_codex_native_runtime(
            target_root,
            source_helper,
        )

    assert str(caught.value) == "anonymous Codex native runtime copy is invalid"
    assert str(target_root) not in str(caught.value)


def test_native_runtime_materialization_failure_is_path_free(
    monkeypatch,
    tmp_path,
) -> None:
    source_root = tmp_path / "private-source-native"
    source_helper = source_root / "bin/codex"
    source_code_mode_host = source_root / "bin/codex-code-mode-host"
    source_zsh = source_root / "codex-resources/zsh/bin/zsh"
    source_helper.parent.mkdir(parents=True)
    source_zsh.parent.mkdir(parents=True)
    for source in (source_helper, source_code_mode_host, source_zsh):
        source.write_bytes(b"\x7fELFtest")
        source.chmod(0o755)
    target_root = tmp_path / "private-target-runtime"
    monkeypatch.setattr(
        agent_codex.os,
        "link",
        lambda source, target: (_ for _ in ()).throw(
            OSError(f"cannot link {source} to {target}")
        ),
    )
    monkeypatch.setattr(
        agent_codex.shutil,
        "copy2",
        lambda source, target, **_kwargs: (_ for _ in ()).throw(
            OSError(f"cannot copy {source} to {target}")
        ),
    )

    with pytest.raises(CodexAgentTurnError) as caught:
        agent_codex._materialize_codex_native_runtime(
            target_root,
            source_helper,
        )

    assert str(caught.value) == (
        "anonymous Codex native runtime materialization failed"
    )
    assert str(source_root) not in str(caught.value)
    assert str(target_root) not in str(caught.value)
    assert not target_root.exists()


def test_isolated_codex_home_keeps_provider_auth_and_safe_transport(tmp_path) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text(
        """
model_provider = "private"
instructions = "must-not-copy"
developer_instructions = "must-not-copy"
hooks = {PreToolUse = []}
apps = {github = {enabled = false}}
skills = {config = []}
disable_response_storage = true
service_tier = "priority"

[features]
apps = false
enable_request_compression = false
hooks = true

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
""".strip() + "\n",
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
        "features": {"enable_request_compression": False},
        "model_provider": "private",
        "model_providers": {
            "private": {
                "base_url": "https://provider.invalid",
                "env_key": "PROVIDER_KEY",
                "wire_api": "responses",
            }
        },
        "service_tier": "priority",
    }
    assert (target / "auth.json").read_bytes() == b'{"synthetic":"credential"}'
    assert (target / "auth.json").stat().st_mode & 0o777 == 0o600
    assert (target / "config.toml").stat().st_mode & 0o777 == 0o600
    assert target.stat().st_mode & 0o777 == 0o700
    marker_payload = json.loads(
        (target / agent_codex.SITE_AI_CODEX_HOME_MARKER).read_text(encoding="utf-8")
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


def test_source_provider_positive_allowlist_preserves_only_transport_schema(
    tmp_path,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text(
        """model_provider = "private"
[model_providers.private]
name = "Synthetic provider"
base_url = "https://provider.invalid/v1"
env_key = "SYNTHETIC_PROVIDER_KEY"
wire_api = "responses"
query_params = {api-version = "2026-08-13"}
http_headers = {X_Feature = "stable"}
env_http_headers = {X_Environment_Feature = "SYNTHETIC_FEATURE"}
request_max_retries = 7
stream_max_retries = 8
stream_idle_timeout_ms = 9000
websocket_connect_timeout_ms = 10000
requires_openai_auth = false
supports_websockets = true
supports_standalone_web_search = false
""",
        encoding="utf-8",
    )

    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)

    import tomllib

    with (target / "config.toml").open("rb") as handle:
        provider = tomllib.load(handle)["model_providers"]["private"]
    assert provider == {
        "name": "Synthetic provider",
        "base_url": "https://provider.invalid/v1",
        "env_key": "SYNTHETIC_PROVIDER_KEY",
        "wire_api": "responses",
        "query_params": {"api-version": "2026-08-13"},
        "http_headers": {"X_Feature": "stable"},
        "env_http_headers": {
            "X_Environment_Feature": "SYNTHETIC_FEATURE"
        },
        "request_max_retries": 7,
        "stream_max_retries": 8,
        "stream_idle_timeout_ms": 9000,
        "websocket_connect_timeout_ms": 10000,
        "requires_openai_auth": False,
        "supports_websockets": True,
        "supports_standalone_web_search": False,
    }


@pytest.mark.parametrize("selection", ("", 'model_provider = "openai"\n'))
def test_builtin_openai_transport_and_environment_auth_are_projected(
    tmp_path,
    selection: str,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text(
        selection + 'openai_base_url = "https://gateway.invalid/v1"\n',
        encoding="utf-8",
    )

    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)

    import tomllib

    with (target / "config.toml").open("rb") as handle:
        isolated = tomllib.load(handle)
    assert isolated["openai_base_url"] == "https://gateway.invalid/v1"
    if selection:
        assert isolated["model_provider"] == "openai"
    env = agent_codex.build_site_ai_codex_subprocess_env(
        codex_home=target,
        home=tmp_path / "anonymous-home",
        base_env={
            "PATH": "/usr/bin",
            "OPENAI_API_KEY": "selected-openai-value",
            "HOST_ONLY_CANARY": "hidden",
        },
    )
    assert env["OPENAI_API_KEY"] == "selected-openai-value"
    assert "HOST_ONLY_CANARY" not in env


def test_builtin_openai_auth_prefers_copied_auth_file_over_environment(tmp_path) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    (source / "auth.json").write_text('{"auth_mode":"chatgpt"}', encoding="utf-8")

    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)
    env = agent_codex.build_site_ai_codex_subprocess_env(
        codex_home=target,
        home=tmp_path / "anonymous-home",
        base_env={"PATH": "/usr/bin", "OPENAI_API_KEY": "must-not-copy"},
    )

    assert "OPENAI_API_KEY" not in env


def test_custom_provider_drops_unrelated_builtin_openai_transport(tmp_path) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text(
        'model_provider = "private"\n'
        'openai_base_url = "https://must-not-copy.invalid/v1"\n'
        '[model_providers.private]\n'
        'base_url = "https://selected.invalid/v1"\n',
        encoding="utf-8",
    )

    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)

    import tomllib

    with (target / "config.toml").open("rb") as handle:
        isolated = tomllib.load(handle)
    assert "openai_base_url" not in isolated
    assert isolated["model_providers"]["private"]["base_url"] == (
        "https://selected.invalid/v1"
    )


@pytest.mark.parametrize(
    ("provider_setting", "message"),
    (
        ('unknown_future_field = "value"', "unsupported setting"),
        ('aws = {profile = "p", region = "r"}', "unsupported setting"),
        ('auth = {command = "/bin/false"}', "command-backed auth"),
        ('experimental_bearer_token = "secret-value"', "direct bearer token"),
        ('env_key_instructions = "run something"', "forbidden setting"),
        ('base_url = "https://user:password@provider.invalid/v1"', "base_url"),
        ('base_url = "https://provider.invalid/v1?token=secret"', "base_url"),
        ('http_headers = {Authorization = "secret"}', "credential-like name"),
        ('http_headers = {Proxy_Authorization = "secret"}', "credential-like name"),
        ('http_headers = {Cookie = "secret"}', "credential-like name"),
        ('query_params = {api-key = "secret"}', "credential-like name"),
        ('query_params = {subscription_key = "secret"}', "credential-like name"),
        ('wire_api = "chat"', "wire_api"),
        ('request_max_retries = -1', "request_max_retries"),
        ('supports_websockets = "yes"', "supports_websockets"),
        (
            'env_key = "SYNTHETIC_KEY"\nrequires_openai_auth = true',
            "authentication settings conflict",
        ),
        ('query_params = {mode = 1}', "query_params"),
    ),
)
def test_source_provider_positive_allowlist_rejects_unsafe_or_invalid_fields(
    tmp_path,
    provider_setting: str,
    message: str,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text(
        f"""model_provider = "private"
[model_providers.private]
{provider_setting}
""",
        encoding="utf-8",
    )

    with pytest.raises(CodexAgentTurnError, match=message) as raised:
        _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)

    assert "secret" not in str(raised.value)
    assert not os.path.lexists(target / "config.toml")


def test_source_provider_rejects_amazon_bedrock_without_isolated_aws_auth(
    tmp_path,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text(
        """model_provider = "amazon-bedrock"
[model_providers.amazon-bedrock.aws]
profile = "synthetic-profile"
region = "us-test-1"
""",
        encoding="utf-8",
    )

    with pytest.raises(CodexAgentTurnError, match="unavailable"):
        _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)

    assert not os.path.lexists(target / "config.toml")


def test_isolated_provider_revalidation_rejects_amazon_bedrock_selection(
    tmp_path,
) -> None:
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text(
        'model_provider = "amazon-bedrock"\n',
        encoding="utf-8",
    )

    with pytest.raises(CodexAgentTurnError, match="unavailable"):
        agent_codex._validate_isolated_provider_config(
            codex_home / "config.toml"
        )


def test_preflight_codex_home_redacts_provider_credentials_without_auth(
    tmp_path,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    literals = {
        "base_user": "synthetic-base-user-a1",
        "base_password": "synthetic-base-password-b2",
        "inline_key": "synthetic-inline-key-c3",
        "http_cookie": "synthetic-http-cookie-d4",
        "http_custom": "synthetic-http-custom-e5",
        "header_cookie": "synthetic-header-cookie-f6",
        "header_custom": "synthetic-header-custom-g7",
        "endpoint_user": "synthetic-endpoint-user-h8",
        "endpoint_password": "synthetic-endpoint-password-i9",
        "auth_copy": "synthetic-auth-copy-j0",
    }
    (source / "config.toml").write_text(
        f"""model_provider = "private"
[model_providers.private]
api_key = "{literals['inline_key']}"
endpoint = "https://{literals['endpoint_user']}:{literals['endpoint_password']}@provider.invalid/custom?mode=test#part"
http_headers = {{Cookie = "{literals['http_cookie']}", X_Custom = "{literals['http_custom']}"}}
headers = {{Cookie = "{literals['header_cookie']}", X_Custom = "{literals['header_custom']}"}}
""",
        encoding="utf-8",
    )
    (source / "auth.json").write_text(
        json.dumps({"synthetic": literals["auth_copy"]}),
        encoding="utf-8",
    )

    with pytest.raises(
        CodexAgentTurnError,
        match="unsupported setting",
    ) as raised:
        _REAL_PREPARE_SITE_AI_CODEX_HOME(
            target,
            source_codex_home=source,
            copy_auth=False,
            redact_provider_credentials=True,
        )

    for literal in literals.values():
        assert literal not in str(raised.value)
    assert not os.path.lexists(target / "config.toml")
    assert not os.path.lexists(target / "auth.json")


def test_preflight_provider_redaction_never_relaxes_base_url_validation(
    tmp_path,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    private_literal = "synthetic-password-39af"
    (source / "config.toml").write_text(
        f"""model_provider = "private"
[model_providers.private]
base_url = "https://user:{private_literal}@provider.invalid/v1"
""",
        encoding="utf-8",
    )

    with pytest.raises(CodexAgentTurnError, match="base_url") as raised:
        _REAL_PREPARE_SITE_AI_CODEX_HOME(
            target,
            source_codex_home=source,
            copy_auth=False,
            redact_provider_credentials=True,
        )

    assert private_literal not in str(raised.value)
    assert not os.path.lexists(target / "config.toml")


def test_isolated_codex_credential_inventory_reads_static_transport_values(
    tmp_path,
) -> None:
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    static_header = "static-header-value-91f72"
    static_query = "static-query-value-7ca21"
    auth_secret = "auth-opaque-value-480bd"
    access_secret = "access-opaque-value-a376e"
    account_identifier = "account-opaque-value-31ed0"
    (codex_home / "config.toml").write_text(
        f"""model_provider = "private"
[model_providers.private]
base_url = "https://provider.invalid"
    http_headers = {{X_Feature = "{static_header}"}}
    query_params = {{api_version = "{static_query}"}}
""",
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
                static_header,
                static_query,
                auth_secret,
                access_secret,
                account_identifier,
            }
        )
    )
    assert "https://provider.invalid" not in values
    assert "apikey" not in values


def test_isolated_codex_credential_inventory_resolves_provider_environment(
    tmp_path,
) -> None:
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    key_environment_name = "CUSTOM_LOGIN"
    header_environment_name = "CUSTOM_HEADER_SOURCE"
    key_secret = "provider-environment-value-20d91"
    header_secret = "header-environment-value-7b6a3"
    (codex_home / "config.toml").write_text(
        f"""model_provider = "private"
[model_providers.private]
base_url = "https://provider.invalid"
env_key = "{key_environment_name}"
env_http_headers = {{X_Custom = "{header_environment_name}"}}
""",
        encoding="utf-8",
    )

    values = agent_codex._isolated_codex_credential_values(
        codex_home,
        environment={
            key_environment_name: f"  {key_secret}  ",
            header_environment_name: header_secret,
        },
    )

    assert values == tuple(sorted({key_secret, header_secret}))
    assert key_environment_name not in values
    assert header_environment_name not in values


def test_codex_subprocess_environment_keeps_only_selected_provider_references(
    tmp_path,
) -> None:
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text(
        """model_provider = "selected"
[model_providers.selected]
env_key = "SELECTED_PROVIDER_KEY"
env_http_headers = {X_Feature = "SELECTED_PROVIDER_FEATURE"}
""",
        encoding="utf-8",
    )

    env = agent_codex.build_site_ai_codex_subprocess_env(
        codex_home=codex_home,
        home=tmp_path / "anonymous-home",
        base_env={
            "PATH": "/usr/bin",
            "SELECTED_PROVIDER_KEY": "selected-key-value",
            "SELECTED_PROVIDER_FEATURE": "selected-feature-value",
            "UNUSED_PROVIDER_KEY": "unused-key-value",
            "OPENAI_API_KEY": "unselected-openai-value",
            "HOST_ONLY_CANARY": "must-not-reach-child",
            "HTTPS_PROXY": "http://proxy.invalid:8080",
            "SSL_CERT_FILE": "/etc/ssl/certs/ca-certificates.crt",
        },
    )

    assert set(env) == {
        "CODEX_HOME",
        "HOME",
        "HTTPS_PROXY",
        "PATH",
        "SELECTED_PROVIDER_FEATURE",
        "SELECTED_PROVIDER_KEY",
        "SSL_CERT_FILE",
    }
    assert "OPENAI_API_KEY" not in env
    assert "UNUSED_PROVIDER_KEY" not in env
    assert "HOST_ONLY_CANARY" not in env


@pytest.mark.parametrize(
    "provider_setting",
    (
        'env_key = "LANG"',
        'env_http_headers = {X_Custom = "SSL_CERT_FILE"}',
    ),
)
def test_codex_subprocess_environment_rejects_reserved_provider_reference(
    tmp_path,
    provider_setting: str,
) -> None:
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text(
        f"""model_provider = "selected"
[model_providers.selected]
{provider_setting}
""",
        encoding="utf-8",
    )
    provider_secret = "provider-secret-444903"

    with pytest.raises(
        CodexAgentTurnError,
        match="subprocess environment is invalid",
    ) as raised:
        agent_codex.build_site_ai_codex_subprocess_env(
            codex_home=codex_home,
            home=tmp_path / "anonymous-home",
            base_env={
                "PATH": "/usr/bin",
                "LANG": provider_secret,
                "SSL_CERT_FILE": provider_secret,
            },
        )

    for private_literal in ("LANG", "SSL_CERT_FILE", provider_secret):
        assert private_literal not in str(raised.value)


@pytest.mark.parametrize(
    ("provider_template", "capability_name"),
    tuple(
        (template, name)
        for template in (
            'env_key = "{name}"',
            'env_http_headers = {{X_Custom = "{name}"}}',
        )
        for name in (
            BROKER_TOKEN_ENV,
            BROKER_SOCKET_ENV,
            "PYTHONPATH",
            SQLALCHEMY_CEXT_RUNTIME_ENV,
        )
    ),
)
def test_codex_subprocess_environment_rejects_provider_mcp_capability_collision(
    tmp_path,
    provider_template: str,
    capability_name: str,
) -> None:
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    provider_name = (
        capability_name.lower()
        if capability_name == BROKER_TOKEN_ENV
        else capability_name
    )
    (codex_home / "config.toml").write_text(
        f"""model_provider = "selected"
[model_providers.selected]
{provider_template.format(name=provider_name)}
""",
        encoding="utf-8",
    )
    provider_secret = "provider-secret-754d90"
    mcp_env = {
        BROKER_SOCKET_ENV: "/private/broker.sock",
        BROKER_TOKEN_ENV: "broker-secret-08a461",
        SQLALCHEMY_CEXT_RUNTIME_ENV: SQLALCHEMY_CEXT_RUNTIME_DISABLED,
        "PYTHONPATH": "/private/runtime",
    }

    with pytest.raises(
        CodexAgentTurnError,
        match="subprocess environment is invalid",
    ) as raised:
        agent_codex.build_site_ai_codex_subprocess_env(
            codex_home=codex_home,
            home=tmp_path / "anonymous-home",
            base_env={"PATH": "/usr/bin", provider_name: provider_secret},
            mcp_env=mcp_env,
        )

    for private_literal in (
        provider_name,
        capability_name,
        provider_secret,
        *mcp_env.values(),
    ):
        assert private_literal not in str(raised.value)


def test_codex_subprocess_environment_rejects_command_backed_provider_auth(
    tmp_path,
) -> None:
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text(
        """model_provider = "selected"
[model_providers.selected]
auth = {command = "/usr/bin/provider-auth", args = []}
""",
        encoding="utf-8",
    )

    with pytest.raises(CodexAgentTurnError, match="command-backed"):
        agent_codex.build_site_ai_codex_subprocess_env(
            codex_home=codex_home,
            home=tmp_path / "anonymous-home",
            base_env={"PATH": "/usr/bin", "HOST_ONLY_CANARY": "hidden"},
        )


@pytest.mark.parametrize(
    ("environment_name", "provider_setting", "provider_secret"),
    (
        (
            "CUSTOM_LOGIN",
            'env_key = "CUSTOM_LOGIN"',
            "q7VJ9mK4pX2cN8sR6tY3",
        ),
        (
            "CUSTOM_HEADER_SOURCE",
            'env_http_headers = {X_Custom = "CUSTOM_HEADER_SOURCE"}',
            "n4C8zL2wQ9hD6sF3vB7m",
        ),
    ),
)
def test_codex_turn_blocks_provider_environment_secret_before_model_launch(
    monkeypatch,
    tmp_path,
    caplog,
    environment_name: str,
    provider_setting: str,
    provider_secret: str,
) -> None:
    # These ordinary provider-defined names are intentionally outside the
    # generic environment-name heuristic; selected-provider dereferencing is
    # what must make their values exact model-boundary forbidden literals.
    assert (
        agent_codex.model_boundary_forbidden_values({environment_name: provider_secret})
        == {}
    )
    codex_home = tmp_path.parent / f".{tmp_path.name}-provider-env-home"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text(
        f"""model_provider = "private"
[model_providers.private]
{provider_setting}
""",
        encoding="utf-8",
    )
    monkeypatch.setenv(environment_name, provider_secret)
    monkeypatch.setattr(
        agent_codex,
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
            prompt=provider_secret,
            output_schema=control_envelope_schema(),
            codex_home=codex_home,
        )

    assert raised.value.metrics["model_invoked"] is False
    audit = raised.value.metrics["model_visible_leakage_audit"]
    assert audit["passed"] is False
    assert audit["category_counts"]["credential_or_connection_string"] >= 1
    serialized_metrics = json.dumps(raised.value.metrics, ensure_ascii=False)
    for private_literal in (provider_secret, environment_name):
        assert private_literal not in str(raised.value)
        assert private_literal not in serialized_metrics
        assert private_literal not in caplog.text


@pytest.mark.parametrize("transport_key", ("http_headers", "query_params"))
def test_codex_turn_blocks_static_provider_transport_value_before_model_launch(
    monkeypatch,
    tmp_path,
    transport_key: str,
) -> None:
    codex_home = tmp_path.parent / f".{tmp_path.name}-credential-home"
    codex_home.mkdir()
    provider_secret = "q7VJ9mK4pX2cN8sR6tY3"
    (codex_home / "config.toml").write_text(
        f"""model_provider = "private"
[model_providers.private]
{transport_key} = {{X_Feature = "{provider_secret}"}}
""",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        agent_codex,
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
            prompt=provider_secret,
            output_schema=control_envelope_schema(),
            codex_home=codex_home,
        )

    assert raised.value.metrics["model_invoked"] is False
    assert raised.value.metrics["model_visible_leakage_audit"]["passed"] is False
    assert provider_secret not in str(raised.value)
    assert provider_secret not in json.dumps(raised.value.metrics, ensure_ascii=False)


def test_codex_turn_blocks_host_only_forbidden_value_before_model_launch(
    monkeypatch,
    tmp_path,
) -> None:
    codex_home = tmp_path.parent / f".{tmp_path.name}-host-only-home"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text("", encoding="utf-8")
    proxy_url = "http://audit_user:never-expose@proxy.invalid:8080"
    monkeypatch.setattr(
        agent_codex,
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
                "WEBARCHIVER_PROXY_URL_0": proxy_url,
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

    with pytest.raises(CodexAgentTurnError, match="unsafe settings"):
        _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)


@pytest.mark.parametrize("mode", (0o755, 0o770))
def test_isolated_codex_home_rejects_widened_home_on_reuse(
    tmp_path: Path,
    mode: int,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)
    target.chmod(mode)

    with pytest.raises(CodexAgentTurnError, match="private owned directory"):
        _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)


@pytest.mark.parametrize(
    "relative",
    (
        agent_codex.SITE_AI_CODEX_HOME_MARKER,
        "config.toml",
        "auth.json",
    ),
)
def test_isolated_codex_home_rejects_widened_private_file_on_reuse(
    tmp_path: Path,
    relative: str,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    (source / "auth.json").write_text("credential", encoding="utf-8")
    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)
    (target / relative).chmod(0o644)

    with pytest.raises(CodexAgentTurnError, match="private owned regular file"):
        _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)


def test_isolated_codex_home_rejects_foreign_home_owner_on_reuse(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)
    real_lstat = Path.lstat

    def foreign_lstat(path: Path):
        identity = real_lstat(path)
        if path == target:
            return SimpleNamespace(
                st_mode=identity.st_mode,
                st_uid=identity.st_uid + 1,
            )
        return identity

    monkeypatch.setattr(Path, "lstat", foreign_lstat)

    with pytest.raises(CodexAgentTurnError, match="private owned directory"):
        _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)


def test_isolated_codex_home_rejects_symlinked_sessions_root_on_reuse(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    outside = tmp_path / "outside-sessions"
    source.mkdir()
    outside.mkdir(mode=0o700)
    (source / "config.toml").write_text("", encoding="utf-8")
    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)
    (target / "sessions").rmdir()
    (target / "sessions").symlink_to(outside, target_is_directory=True)

    with pytest.raises(CodexAgentTurnError, match="private owned directory"):
        _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)

    assert (target / "sessions").is_symlink()
    assert outside.is_dir()


def test_isolated_codex_home_cleanup_removes_only_secret_copies(tmp_path) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    (source / "auth.json").write_bytes(b'{"synthetic":"credential"}')
    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)
    rollout = target / "sessions" / "rollout.jsonl"
    rollout.parent.mkdir(exist_ok=True)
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


def test_stale_codex_home_scrub_removes_fixed_pending_secret_copies(
    tmp_path,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "runs" / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    (source / "auth.json").write_text("copied", encoding="utf-8")
    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)
    pending_paths = (
        target / ".config.toml.pending",
        target / ".auth.json.pending",
    )
    for pending in pending_paths:
        pending.write_text("synthetic-crash-residue", encoding="utf-8")
        pending.chmod(0o600)
    _mark_isolated_codex_home_owner_stale(target)

    audit = agent_codex.scrub_stale_site_ai_codex_homes(tmp_path / "runs")

    assert audit == {"homes_checked": 1, "active_homes": 0, "stale_homes": 1}
    assert all(not os.path.lexists(path) for path in pending_paths)
    assert not (target / "config.toml").exists()
    assert not (target / "auth.json").exists()


def test_stale_codex_home_scrub_rejects_pending_symlink_atomically(
    tmp_path,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "runs" / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    (source / "auth.json").write_text("copied", encoding="utf-8")
    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)
    outside = tmp_path / "outside-pending-target"
    outside.write_text("must-not-delete", encoding="utf-8")
    pending = target / ".auth.json.pending"
    pending.symlink_to(outside)
    _mark_isolated_codex_home_owner_stale(target)

    with pytest.raises(CodexAgentTurnError, match="secret copy is invalid"):
        agent_codex.scrub_stale_site_ai_codex_homes(tmp_path / "runs")

    assert pending.is_symlink()
    assert outside.read_text(encoding="utf-8") == "must-not-delete"
    assert (target / "config.toml").is_file()
    assert (target / "auth.json").is_file()


def test_stale_codex_home_scrub_requires_exact_pending_mode(tmp_path) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "runs" / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    (source / "auth.json").write_text("copied", encoding="utf-8")
    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)
    pending = target / ".config.toml.pending"
    pending.write_text("synthetic-crash-residue", encoding="utf-8")
    pending.chmod(0o400)
    _mark_isolated_codex_home_owner_stale(target)

    with pytest.raises(CodexAgentTurnError, match="secret copy is invalid"):
        agent_codex.scrub_stale_site_ai_codex_homes(tmp_path / "runs")

    assert pending.read_text(encoding="utf-8") == "synthetic-crash-residue"
    assert (target / "config.toml").is_file()
    assert (target / "auth.json").is_file()


def test_stale_codex_home_scrub_requires_current_pending_owner(
    monkeypatch,
    tmp_path,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "runs" / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    (source / "auth.json").write_text("copied", encoding="utf-8")
    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)
    pending = target / ".auth.json.pending"
    pending.write_text("synthetic-crash-residue", encoding="utf-8")
    pending.chmod(0o600)
    _mark_isolated_codex_home_owner_stale(target)
    real_stat = Path.stat

    def foreign_pending_stat(path: Path, *args, **kwargs):
        info = real_stat(path, *args, **kwargs)
        if path == pending:
            return SimpleNamespace(st_mode=info.st_mode, st_uid=info.st_uid + 1)
        return info

    monkeypatch.setattr(Path, "stat", foreign_pending_stat)

    with pytest.raises(CodexAgentTurnError, match="secret copy is invalid"):
        agent_codex.scrub_stale_site_ai_codex_homes(tmp_path / "runs")

    assert pending.read_text(encoding="utf-8") == "synthetic-crash-residue"
    assert (target / "config.toml").is_file()
    assert (target / "auth.json").is_file()


def test_stale_codex_home_scrub_removes_only_secret_copies(tmp_path) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "runs" / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    (source / "auth.json").write_bytes(b'{"synthetic":"credential"}')
    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)
    rollout = target / "sessions" / "rollout.jsonl"
    rollout.parent.mkdir(exist_ok=True)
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
                    "args": ["-B", "-m", "webarchiver.site_ai.mcp_server"],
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
            expected_args=["-B", "-m", "webarchiver.site_ai.mcp_server"],
            expected_env_names=[],
            runner=runner,
        )


def _fake_run_factory(
    captured: dict, envelope: dict, session_event: str = '{"session_id": "sess-7"}\n'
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
        captured.setdefault("authoring_cgroup_roots", []).append(
            authoring_cgroup_root
        )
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
        "payload_json": "{}",
    }


def test_codex_agent_turn_requires_rollout_only_for_an_accepted_terminal(
    monkeypatch,
    tmp_path,
) -> None:
    audit_modes: list[bool] = []

    def passing_audit(_codex_home, _session_id, **kwargs):
        audit_modes.append(bool(kwargs.get("required")))
        return agent_codex.audit_model_visible_value("")

    monkeypatch.setattr(agent_codex, "audit_codex_rollout", passing_audit)
    captured: dict = {}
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

    monkeypatch.setattr(agent_codex, "run_process_tree", no_envelope)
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
        agent_codex,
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
    assert '"/proc"="deny"' in permission_config
    assert f'"{_TEST_NATIVE_CODEX_HELPER}"="read"' in permission_config
    assert (
        f'"{_TEST_NATIVE_CODEX_HELPER.with_name(agent_codex.SITE_AI_CODEX_CODE_MODE_HOST)}"="read"'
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
    assert "-B -m webarchiver.site_ai.codex_tool_guard" in hook_config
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
        agent_codex.SITE_AI_CODEX_TOOL_GUARD_PROFILE
    )
    assert result.metrics["native_tool_guard_mode"] == "fresh"
    assert result.metrics["native_tool_guard_allowed_local_tools"] == [
        "exec",
        "web_search",
    ]
    assert result.metrics["native_tool_guard_mcp_tools"] == [
        f"mcp__webarchiver__{name}" for name in BUILD_DIRECT_TOOL_NAMES
    ]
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


def test_codex_agent_turn_validation_revision_uses_bounded_capabilities(
    monkeypatch,
    tmp_path,
) -> None:
    captured: dict = {}
    monkeypatch.setattr(
        agent_codex,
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
    assert "-B -m webarchiver.site_ai.codex_tool_guard validation" in validation_hook
    fresh_hook = next(
        value
        for value in _config_values(fresh_argv)
        if value.startswith("hooks.PreToolUse=")
    )
    assert "-B -m webarchiver.site_ai.codex_tool_guard fresh" in fresh_hook

    metrics = validation.metrics
    assert metrics["validation_revision_capability_profile"] == "bounded_repair"
    assert metrics["web_search_enabled"] is False
    assert metrics["web_search_mode"] == "disabled"
    assert metrics["apps_enabled"] is False
    assert metrics["apps_open_world_enabled"] is False
    assert metrics["native_tool_guard_mode"] == "validation"
    assert metrics["native_tool_guard_allowed_local_tools"] == ["exec"]
    assert metrics["native_tool_guard_mcp_tools"] == [
        f"mcp__webarchiver__{name}" for name in VALIDATION_REVISION_DIRECT_TOOL_NAMES
    ]
    assert metrics["native_tool_guard_allowed_prefixes"] == []
    assert fresh.metrics["apps_enabled"] is False
    assert fresh.metrics["apps_open_world_enabled"] is False
    assert len(metrics["launch_config_fingerprint_sha256"]) == 64
    assert metrics["launch_config_fingerprint_sha256"] != (
        fresh.metrics["launch_config_fingerprint_sha256"]
    )


def test_config_fingerprint_tracks_exact_tool_names_and_rejects_unknown_profile(
    monkeypatch,
) -> None:
    kwargs = {
        "model": SITE_AI_CODEX_DEFAULT_MODEL,
        "reasoning_effort": SITE_AI_CODEX_DEFAULT_REASONING_EFFORT,
        "profile": None,
        "overrides": [],
        "mcp_env": None,
        "mcp_runtime_sha256": None,
        "sandbox": "read-only",
    }
    original = agent_codex._config_fingerprint(
        **kwargs,
        capability_profile="fresh_authoring",
    )
    renamed_surface = (
        *BUILD_DIRECT_TOOL_NAMES[:-1],
        BUILD_DIRECT_TOOL_NAMES[-1] + "_renamed",
    )
    assert len(renamed_surface) == len(BUILD_DIRECT_TOOL_NAMES)
    monkeypatch.setattr(agent_codex, "BUILD_DIRECT_TOOL_NAMES", renamed_surface)

    renamed = agent_codex._config_fingerprint(
        **kwargs,
        capability_profile="fresh_authoring",
    )

    assert renamed != original
    with pytest.raises(CodexAgentTurnError, match="capability profile is invalid"):
        agent_codex._config_fingerprint(
            **kwargs,
            capability_profile="unknown",
        )


def test_codex_agent_turn_forwards_authoring_handoff_to_every_cli_attempt(
    monkeypatch,
    tmp_path,
) -> None:
    captured: dict = {}
    handoff = object()
    cgroup_root = tmp_path / "delegated-cgroup"
    monkeypatch.setattr(
        agent_codex,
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
                "payload_json": "{}",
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
                        "payload_json": "{}",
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
    assert [attempt["timeout_seconds"] for attempt in result.metrics["attempts"]] == [
        10.0,
        7.0,
        4.0,
    ]
    assert result.envelope.action == "finish"
    assert result.metrics["timeout_scope"] == ("shared_autonomous_session_deadline")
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
                    '{"type":"item.completed","item":{"id":"tool-1","type":"mcp_tool_call","name":"validate_candidate","status":"completed"}}',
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
                f'{{"type":"item.completed","item":{{"id":"tool-{len(captured)}","type":"mcp_tool_call","name":"validate_candidate","status":"completed"}}}}\n'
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
    assert (
        raised.value.metrics["same_session_continuation_stop_reason"] == "limit_reached"
    )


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
                        "payload_json": "{}",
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
                                "name": "validate_candidate",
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
    assert (
        raised.value.metrics["same_session_continuation_stop_reason"]
        == "missing_session"
    )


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


@pytest.mark.parametrize(
    ("stderr", "expected"),
    (
        (
            "required MCP server webarchiver failed to start: Permission denied",
            ["mcp_startup_failure", "required_mcp_unavailable", "permission_denied"],
        ),
        (
            "MCP transport closed: connect failed: Operation not permitted",
            ["mcp_transport_closed", "operation_not_permitted"],
        ),
        (
            "ModuleNotFoundError: No module named 'webarchiver'",
            ["python_import_failure"],
        ),
        (
            "ImportError: cannot import name 'RequestBody' from 'webarchiver.db.models'",
            ["python_import_failure"],
        ),
    ),
)
def test_stderr_telemetry_keeps_only_bounded_diagnostic_codes(
    stderr,
    expected,
) -> None:
    telemetry = agent_codex._stderr_telemetry(stderr)

    assert telemetry["stderr_diagnostic_codes"] == expected
    assert stderr not in json.dumps(telemetry)


def test_attempt_aggregation_counts_value_free_stderr_diagnostics() -> None:
    metrics = agent_codex._aggregate_attempts(
        [
            {"stderr_diagnostic_codes": ["required_mcp_unavailable"]},
            {
                "stderr_diagnostic_codes": [
                    "required_mcp_unavailable",
                    "python_import_failure",
                ]
            },
        ]
    )

    assert metrics["stderr_diagnostic_code_counts"] == {
        "python_import_failure": 1,
        "required_mcp_unavailable": 2,
    }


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
                stderr="required MCP server webarchiver failed",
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

    monkeypatch.setattr(agent_codex, "run_process_tree", fake_run)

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
            stderr="required MCP server webarchiver failed",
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
            stderr="required MCP server webarchiver failed",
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
            stderr="required MCP server webarchiver failed",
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
    assert raised.value.metrics["mcp_startup_retry_count"] == 0
    assert raised.value.metrics["codex_session_store_change_count"] == 1
    assert raised.value.metrics["model_invoked"] is True


@pytest.mark.parametrize(
    ("latest_usage", "expected_usage", "expected_model_invoked"),
    (
        (
            {
                "input_tokens": 100,
                "cached_input_tokens": 80,
                "output_tokens": 10,
                "reasoning_output_tokens": 2,
                "total_tokens": 110,
            },
            {
                "input_tokens": 0,
                "cached_input_tokens": 0,
                "output_tokens": 0,
                "reasoning_output_tokens": 0,
                "uncached_input_tokens": 0,
                "total_tokens": 0,
            },
            False,
        ),
        (
            {
                "input_tokens": 120,
                "cached_input_tokens": 90,
                "output_tokens": 15,
                "reasoning_output_tokens": 3,
                "total_tokens": 135,
            },
            {
                "input_tokens": 20,
                "cached_input_tokens": 10,
                "output_tokens": 5,
                "reasoning_output_tokens": 1,
                "uncached_input_tokens": 10,
                "total_tokens": 25,
            },
            True,
        ),
    ),
)
def test_resumed_turn_accounts_only_usage_after_its_cumulative_baseline(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    latest_usage: dict[str, int],
    expected_usage: dict[str, int],
    expected_model_invoked: bool,
) -> None:
    baseline_usage = {
        "input_tokens": 100,
        "cached_input_tokens": 80,
        "output_tokens": 10,
        "reasoning_output_tokens": 2,
        "total_tokens": 110,
    }
    observed_usage = iter((baseline_usage, latest_usage))

    monkeypatch.setattr(
        agent_codex,
        "codex_session_token_usage",
        lambda *_args, **_kwargs: next(observed_usage),
    )
    monkeypatch.setattr(
        agent_codex,
        "run_process_tree",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=1,
            stdout="",
            stderr="required MCP server webarchiver failed",
        ),
    )

    with pytest.raises(CodexAgentTurnError, match="failed") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session="00000000-0000-0000-0000-000000000001",
            prompt="continue",
            output_schema=control_envelope_schema(),
        )

    assert raised.value.metrics["usage"] == expected_usage
    assert raised.value.metrics["usage_accounting_complete"] is True
    assert raised.value.metrics["model_invoked"] is expected_model_invoked


def test_required_mcp_retry_rejects_permission_or_provider_evidence() -> None:
    baseline = {
        "returncode": 1,
        "stdout_present": False,
        "stdout_bytes": 0,
        "codex_session_store_scan_complete": True,
        "codex_session_store_changed": False,
        "event_count": 0,
        "tool_call_count": 0,
        "completed_item_count": 0,
        "filesystem_boundary_violation_count": 0,
        "usage": {},
        "stderr_category_counts": {"mcp": 1},
    }

    assert (
        agent_codex._retryable_required_mcp_startup_failure(
            {
                **baseline,
                "stderr_diagnostic_codes": [
                    "required_mcp_unavailable",
                    "permission_denied",
                ],
            },
            session_id=None,
            final="",
        )
        is False
    )
    for nonempty_stdout in ("{", "startup diagnostic"):
        assert (
            agent_codex._retryable_required_mcp_startup_failure(
                {
                    **baseline,
                    "stdout_present": True,
                    "stdout_bytes": len(nonempty_stdout.encode("utf-8")),
                    "stderr_diagnostic_codes": ["required_mcp_unavailable"],
                },
                session_id=None,
                final="",
            )
            is False
        )
    assert (
        agent_codex._retryable_required_mcp_startup_failure(
            {
                **baseline,
                "stderr_category_counts": {"mcp": 1, "session": 1},
                "stderr_diagnostic_codes": ["required_mcp_unavailable"],
            },
            session_id=None,
            final="",
        )
        is True
    )
    for provider_category in ("model", "network", "schema"):
        assert (
            agent_codex._retryable_required_mcp_startup_failure(
                {
                    **baseline,
                    "stderr_category_counts": {"mcp": 1, provider_category: 1},
                    "stderr_diagnostic_codes": ["required_mcp_unavailable"],
                },
                session_id=None,
                final="",
            )
            is False
        )
    assert (
        agent_codex._retryable_required_mcp_startup_failure(
            {
                **baseline,
                "event_count": 1,
                "stderr_diagnostic_codes": ["required_mcp_unavailable"],
            },
            session_id=None,
            final="",
        )
        is False
    )


def test_site_ai_mcp_pythonpath_uses_only_the_pinned_source_snapshot(
    tmp_path: Path,
) -> None:
    snapshot = tmp_path / "reference"
    (snapshot / "src" / "webarchiver").mkdir(parents=True)
    live_scripts = tmp_path / "mutable-checkout" / "scripts"
    live_scripts.mkdir(parents=True)

    value = agent_codex.site_ai_mcp_pythonpath(
        scripts_root=live_scripts,
        runtime_source_root=snapshot,
    )

    assert value == str((snapshot / "src").resolve())
    assert os.pathsep not in value
    assert str(live_scripts.parent) not in value


def test_runtime_snapshot_mutation_is_detected_after_timeout(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    runtime_root = tmp_path / "runtime-reference"
    workspace.mkdir()
    (runtime_root / "src" / "webarchiver").mkdir(parents=True)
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
        agent_codex,
        "validated_site_ai_mcp_runtime_root",
        validate_runtime,
    )
    monkeypatch.setattr(agent_codex, "run_process_tree", timeout_runner)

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


def test_session_store_snapshot_detects_an_empty_session_directory(
    tmp_path: Path,
) -> None:
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    before = agent_codex._codex_session_store_snapshot(codex_home)

    (codex_home / "sessions" / "empty-session").mkdir(parents=True)
    after = agent_codex._codex_session_store_snapshot(codex_home)

    assert before is None
    assert after is not None
    assert before != after


def test_codex_sessions_root_is_created_private_and_revalidated(
    tmp_path: Path,
) -> None:
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir(mode=0o700)

    agent_codex._ensure_private_codex_sessions_root(codex_home)
    sessions = codex_home / "sessions"
    assert stat.S_IMODE(sessions.stat().st_mode) == 0o700

    sessions.chmod(0o755)
    with pytest.raises(CodexAgentTurnError, match="private owned directory"):
        agent_codex._ensure_private_codex_sessions_root(codex_home)


def test_two_fresh_required_mcp_startups_survive_first_broker_cleanup(
    monkeypatch,
    tmp_path,
) -> None:
    retired: list[Path] = []
    observations: list[dict[str, object]] = []
    ledgers: list[dict[str, object]] = []

    monkeypatch.setattr(
        agent_codex,
        "audit_codex_rollout",
        lambda *_args, **_kwargs: agent_codex.audit_model_visible_value(""),
    )
    anonymous_root = tmp_path / "anonymous-runtime"
    anonymous_root.mkdir(mode=0o700)
    monkeypatch.setattr(
        agent_codex,
        "site_ai_codex_anonymous_runtime_root",
        lambda: anonymous_root,
    )
    monkeypatch.setattr(
        agent_codex,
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
        assert args == ["-B", "-m", "webarchiver.site_ai.mcp_server"]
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
        assert child.returncode == 0, agent_codex._stderr_telemetry(child.stderr)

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
        assert initialize["protocolVersion"] == mcp_server.PROTOCOL_VERSION
        assert initialize["serverInfo"] == mcp_server.SERVER_INFO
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

    monkeypatch.setattr(agent_codex, "run_process_tree", synthetic_runner)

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
        Path(__file__).resolve().parents[2],
        runtime_root,
    )
    runtime_sha256 = str(runtime_manifest["sha256"])
    for round_number in (1, 2):
        session_root = anonymous_root / (
            agent_codex.SITE_AI_CODEX_ANONYMOUS_SESSION_PREFIX + f"{round_number:032x}"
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

    with pytest.raises(
        CodexAgentTurnError, match="filesystem reference boundary"
    ) as raised:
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


def test_codex_agent_turn_rejects_mcp_capability_without_anonymous_runtime(
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.setattr(
        agent_codex,
        "prepare_site_ai_codex_home",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("the isolated home must not be prepared")
        ),
    )
    monkeypatch.setattr(
        agent_codex,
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
    monkeypatch.setenv(
        "WEBARCHIVER_DATABASE_URL", "postgresql://owner:secret@db/webarchiver"
    )
    monkeypatch.setenv(
        "WEBARCHIVER_SITE_AI_DATA_DATABASE_URL",
        "postgresql://inherited_data:secret@db/webarchiver",
    )
    monkeypatch.setenv(
        "WEBARCHIVER_SITE_AI_BACKEND_CONTROL_DATABASE_URL",
        "postgresql://control:secret@db/webarchiver",
    )
    monkeypatch.setattr(
        agent_codex,
        "run_process_tree",
        _fake_run_factory(captured, _valid_build_finish_envelope("package complete")),
    )
    runtime_root = tmp_path / "mcp-runtime"
    (runtime_root / "src" / "webarchiver").mkdir(parents=True)
    runtime_sha256 = "b" * 64
    monkeypatch.setattr(
        agent_codex,
        "validated_site_ai_mcp_runtime_root",
        lambda root, *, runtime_source_sha256: Path(root),
    )
    anonymous_root = tmp_path / "anonymous-runtime"
    anonymous_root.mkdir(mode=0o700)
    monkeypatch.setattr(
        agent_codex,
        "site_ai_codex_anonymous_runtime_root",
        lambda: anonymous_root,
    )
    session_root = anonymous_root / (
        agent_codex.SITE_AI_CODEX_ANONYMOUS_SESSION_PREFIX + "1" * 32
    )
    workspace = session_root / "workspace"
    codex_home = session_root / "codex-home"
    workspace.mkdir(mode=0o700, parents=True)
    codex_home.mkdir(mode=0o700)
    monkeypatch.setattr(
        agent_codex,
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
    assert "mcp_servers.webarchiver.env_vars" in " ".join(argv)
    mcp_env_vars = json.loads(
        next(
            item
            for item in argv
            if item.startswith("mcp_servers.webarchiver.env_vars=")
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
    assert "mcp_servers.webarchiver.default_tools_approval_mode=approve" in argv
    assert "mcp_servers.webarchiver.required=true" in argv
    assert BROKER_SOCKET_ENV in captured["envs"][0]
    assert BROKER_TOKEN_ENV in captured["envs"][0]
    assert (
        captured["envs"][0][SQLALCHEMY_CEXT_RUNTIME_ENV]
        == SQLALCHEMY_CEXT_RUNTIME_DISABLED
    )
    assert "WEBARCHIVER_DATABASE_URL" not in captured["envs"][0]
    assert "WEBARCHIVER_SITE_AI_DATA_DATABASE_URL" not in captured["envs"][0]
    assert "WEBARCHIVER_SITE_AI_BACKEND_CONTROL_DATABASE_URL" not in captured["envs"][0]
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
        agent_codex,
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
def test_codex_agent_turn_accepts_explicit_allowlisted_models(
    monkeypatch, tmp_path, model
) -> None:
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
    assert result.metrics["model_policy"]["allowed_models"] == list(
        SITE_AI_CODEX_ALLOWED_MODELS
    )


def test_codex_agent_turn_uses_only_the_dedicated_model_environment(
    monkeypatch, tmp_path
) -> None:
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
    assert len(raised.value.metrics["prompt_sha256"]) == 64
    assert raised.value.metrics["model_policy"]["fallback_policy"] == {
        "mode": "explicit_new_run_only",
        "automatic_retry": False,
        "allowed_alternatives": ["gpt-5.6-sol"],
    }


def test_codex_agent_turn_wraps_timeout_with_partial_telemetry(
    monkeypatch, tmp_path
) -> None:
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
        )
        + "\n",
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
        _append_unified_exec_rollout(rollout_path, "timeout-tail")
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
    assert metrics["stream_budget"]["observed"]["exec_attempts"] == 1
    assert metrics["timed_out"] is True
    assert raised.value.timed_out is True
    assert metrics["unified_exec_enabled"] is True
    assert len(metrics["output_schema_sha256"]) == 64
    encoded_metrics = json.dumps(metrics)
    assert session_id not in encoded_metrics
    assert str(codex_home) not in encoded_metrics
    assert "private-session-prompt" not in encoded_metrics


def test_codex_stream_tool_event_limit_accepts_projector_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        agent_codex.SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS_ENV,
        "256",
    )

    status = agent_codex.site_ai_codex_stream_budget_status()

    assert status["configured"] is True
    assert status["limits"]["completed_tool_calls"] == 256


@pytest.mark.parametrize("raw_limit", ["257", "true", "9" * 1000])
def test_codex_stream_tool_event_limit_rejects_unprojectable_values_without_echo(
    monkeypatch: pytest.MonkeyPatch,
    raw_limit: str,
) -> None:
    monkeypatch.setenv(
        agent_codex.SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS_ENV,
        raw_limit,
    )

    status = agent_codex.site_ai_codex_stream_budget_status()

    assert status["configured"] is False
    assert "completed_tool_calls" in status["invalid_fields"]
    assert "completed_tool_calls" not in status["limits"]
    assert raw_limit not in str(status)
    with pytest.raises(
        CodexAgentTurnError,
        match="stream budget is not ready: completed_tool_calls",
    ) as captured:
        agent_codex._validated_stream_budget()
    assert raw_limit not in str(captured.value)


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


def test_stream_watchdog_counts_failed_unified_exec_before_mcp_dispatch(
    monkeypatch,
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-failed-exec-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    monkeypatch.setenv(
        agent_codex.SITE_AI_CODEX_STREAM_MAX_EXEC_ATTEMPTS_ENV,
        "4",
    )
    for index in range(3):
        _append_unified_exec_rollout(rollout, f"failed-{index}")

    watchdog = agent_codex._CodexStreamBudgetWatchdog(
        agent_codex.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )
    watchdog.begin_attempt(session_id)
    snapshot = watchdog.snapshot()

    assert snapshot["observed"]["exec_attempts"] == 3
    assert snapshot["observed"]["completed_tool_calls"] == 0
    assert snapshot["exec_attempt_budget"] == {
        "profile": "webarchiver-codex-exec-attempt-budget-v1",
        "observer_attached": True,
        "scan_complete": True,
        "scan_error": None,
        "limit": 4,
        "observed": 3,
        "exhausted": False,
    }
    watchdog.checkpoint()
    persisted = (codex_home / agent_codex.SITE_AI_CODEX_STREAM_BUDGET_STATE).read_text(
        encoding="utf-8"
    )
    assert "failed-0" not in persisted
    assert "host-visible code" not in persisted


def test_stream_watchdog_keeps_parallel_exec_separate_from_nested_mcp_calls(
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-parallel-exec-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    _append_unified_exec_rollout(rollout, "parallel", failed=False)
    with rollout.open("a", encoding="utf-8") as stream:
        for index in range(8):
            stream.write(
                json.dumps(
                    {
                        "type": "event_msg",
                        "payload": {
                            "type": "mcp_tool_call_end",
                            "invocation": {"tool": f"tool-{index}"},
                            "result": {"Ok": {"status": "ok"}},
                        },
                    },
                    separators=(",", ":"),
                )
                + "\n"
            )

    watchdog = agent_codex._CodexStreamBudgetWatchdog(
        agent_codex.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )
    watchdog.begin_attempt(session_id)

    assert watchdog.snapshot()["observed"] == {
        "completed_tool_calls": 0,
        "exec_attempts": 1,
        "cumulative_total_tokens": 0,
        "uncached_input_plus_output_tokens": 0,
    }


def test_stream_watchdog_reconciles_exec_tail_and_resume_deduplicates(
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-exec-tail-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    configuration = agent_codex.site_ai_codex_stream_budget_status()
    first = agent_codex._CodexStreamBudgetWatchdog(
        configuration,
        codex_home=codex_home,
    )
    first.begin_attempt(session_id)
    _append_unified_exec_rollout(rollout, "tail")
    first.reconcile_terminated_attempt(session_id)
    first.checkpoint()
    assert first.snapshot()["observed"]["exec_attempts"] == 1

    resumed = agent_codex._CodexStreamBudgetWatchdog(
        configuration,
        codex_home=codex_home,
    )
    resumed.begin_attempt(session_id)
    assert resumed.snapshot()["observed"]["exec_attempts"] == 1


def test_stream_watchdog_fails_closed_on_malformed_rollout(tmp_path) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-bad-exec-rollout-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    with rollout.open("ab") as stream:
        stream.write(b"{malformed}\n")
    watchdog = agent_codex._CodexStreamBudgetWatchdog(
        agent_codex.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )

    with pytest.raises(
        agent_codex._CodexStreamBudgetExceeded,
        match="exec_attempt_observation",
    ):
        watchdog.begin_attempt(session_id)

    snapshot = watchdog.snapshot()
    assert snapshot["exec_attempt_budget"]["scan_complete"] is False
    assert snapshot["exec_attempt_budget"]["scan_error"] == "malformed"
    assert snapshot["stop_reason"] == "usage_unavailable"


def test_stream_watchdog_fails_closed_when_terminal_rollout_is_missing(
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-missing-rollout-home"
    codex_home.mkdir()
    watchdog = agent_codex._CodexStreamBudgetWatchdog(
        agent_codex.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )

    watchdog.begin_attempt(session_id)
    with pytest.raises(
        agent_codex._CodexStreamBudgetExceeded,
        match="exec_attempt_observation",
    ):
        watchdog.refresh()

    snapshot = watchdog.snapshot()
    assert snapshot["exec_attempt_budget"]["scan_complete"] is False
    assert snapshot["exec_attempt_budget"]["scan_error"] == "missing"
    assert snapshot["exhausted_limit"] == "exec_attempt_observation"
    assert snapshot["stop_reason"] == "usage_unavailable"


def test_stream_watchdog_fails_closed_when_terminal_rollout_disappears(
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-removed-rollout-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    watchdog = agent_codex._CodexStreamBudgetWatchdog(
        agent_codex.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )

    watchdog.begin_attempt(session_id)
    rollout.unlink()
    watchdog.reconcile_terminated_attempt(session_id)

    snapshot = watchdog.snapshot()
    assert snapshot["exec_attempt_budget"]["scan_complete"] is False
    assert snapshot["exec_attempt_budget"]["scan_error"] == "missing"
    assert snapshot["exhausted_limit"] == "exec_attempt_observation"
    assert snapshot["stop_reason"] == "usage_unavailable"


def test_stream_watchdog_fails_closed_on_same_size_rollout_replacement(
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-replaced-rollout-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    watchdog = agent_codex._CodexStreamBudgetWatchdog(
        agent_codex.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )
    watchdog.begin_attempt(session_id)

    original = rollout.read_text(encoding="utf-8")
    replacement = rollout.with_name("replacement.jsonl")
    replacement.write_text(
        original.replace('"working"', '"changed"'),
        encoding="utf-8",
    )
    assert replacement.stat().st_size == rollout.stat().st_size
    os.replace(replacement, rollout)

    with pytest.raises(
        agent_codex._CodexStreamBudgetExceeded,
        match="exec_attempt_observation",
    ):
        watchdog.refresh()

    snapshot = watchdog.snapshot()
    assert snapshot["exec_attempt_budget"]["scan_complete"] is False
    assert snapshot["exec_attempt_budget"]["scan_error"] == "truncated"
    assert snapshot["stop_reason"] == "usage_unavailable"


def test_stream_watchdog_fails_closed_on_symlinked_sessions_root(
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-symlink-home"
    outside_home = tmp_path.parent / f".{tmp_path.name}-outside-home"
    _write_safe_rollout(outside_home, session_id)
    codex_home.mkdir()
    (codex_home / "sessions").symlink_to(
        outside_home / "sessions",
        target_is_directory=True,
    )
    watchdog = agent_codex._CodexStreamBudgetWatchdog(
        agent_codex.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )

    watchdog.begin_attempt(session_id)
    with pytest.raises(
        agent_codex._CodexStreamBudgetExceeded,
        match="exec_attempt_observation",
    ):
        watchdog.refresh()

    snapshot = watchdog.snapshot()
    assert snapshot["exec_attempt_budget"]["scan_complete"] is False
    assert snapshot["exec_attempt_budget"]["scan_error"] == "missing"
    assert snapshot["stop_reason"] == "usage_unavailable"


def test_codex_agent_turn_stream_watchdog_stops_at_completed_tool_limit(
    monkeypatch,
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-stream-tool-home"
    codex_home.mkdir()
    rollout = _write_safe_rollout(codex_home, session_id)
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

    def append_terminated_tail(index: int) -> None:
        if index == 3:
            _append_unified_exec_rollout(rollout, "budget-tail")

    monkeypatch.setattr(
        agent_codex,
        "run_process_tree",
        _streaming_run(events, before_event=append_terminated_tail),
    )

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
    assert metrics["stream_budget"]["observed"]["exec_attempts"] == 1
    assert metrics["tool_call_count"] == 2


def test_stream_watchdog_counts_and_deduplicates_web_search_items(tmp_path) -> None:
    watchdog = agent_codex._CodexStreamBudgetWatchdog(
        agent_codex.site_ai_codex_stream_budget_status(),
        codex_home=tmp_path,
    )
    watchdog.begin_attempt(None)
    events = [
        {
            "type": "item.completed",
            "item": {"id": "search-1", "type": "web_search"},
        },
        {
            "type": "item.completed",
            "item": {"id": "search-1", "type": "web_search"},
        },
        {
            "type": "item.completed",
            "item": {"id": "message-1", "type": "agent_message"},
        },
    ]

    for event in events:
        watchdog.observe(json.dumps(event))

    assert watchdog.snapshot()["observed"]["completed_tool_calls"] == 1


def test_stream_watchdog_progress_timeout_defaults_are_stage_specific(
    monkeypatch,
) -> None:
    monkeypatch.delenv(
        agent_codex.SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS_ENV,
        raising=False,
    )
    monkeypatch.delenv(
        agent_codex.SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS_ENV,
        raising=False,
    )

    status = agent_codex.site_ai_codex_stream_budget_status()

    assert status["configured"] is True
    assert status["substantive_progress_timeout_seconds"] == 300.0
    assert status["idle_after_progress_timeout_seconds"] == 600.0
    assert status["substantive_progress_timeout_selection_source"] == "default"
    assert status["idle_after_progress_timeout_selection_source"] == "default"


def test_stream_watchdog_generic_progress_timeout_also_controls_idle(
    monkeypatch,
) -> None:
    monkeypatch.setenv(
        agent_codex.SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS_ENV,
        "17.5",
    )
    monkeypatch.delenv(
        agent_codex.SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS_ENV,
        raising=False,
    )

    status = agent_codex.site_ai_codex_stream_budget_status()

    assert status["substantive_progress_timeout_seconds"] == 17.5
    assert status["idle_after_progress_timeout_seconds"] == 17.5
    assert status["substantive_progress_timeout_selection_source"] == "environment"
    assert (
        status["idle_after_progress_timeout_selection_source"]
        == "generic_progress_environment"
    )


def test_stream_watchdog_idle_timeout_environment_overrides_generic_progress(
    monkeypatch,
) -> None:
    monkeypatch.setenv(
        agent_codex.SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS_ENV,
        "17.5",
    )
    monkeypatch.setenv(
        agent_codex.SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS_ENV,
        "29.25",
    )

    status = agent_codex.site_ai_codex_stream_budget_status()

    assert status["substantive_progress_timeout_seconds"] == 17.5
    assert status["idle_after_progress_timeout_seconds"] == 29.25
    assert status["substantive_progress_timeout_selection_source"] == "environment"
    assert status["idle_after_progress_timeout_selection_source"] == "environment"


def test_stream_watchdog_idle_only_environment_preserves_first_progress_default(
    monkeypatch,
) -> None:
    monkeypatch.delenv(
        agent_codex.SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS_ENV,
        raising=False,
    )
    monkeypatch.setenv(
        agent_codex.SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS_ENV,
        "29.25",
    )

    status = agent_codex.site_ai_codex_stream_budget_status()

    assert status["substantive_progress_timeout_seconds"] == 300.0
    assert status["idle_after_progress_timeout_seconds"] == 29.25
    assert status["substantive_progress_timeout_selection_source"] == "default"
    assert status["idle_after_progress_timeout_selection_source"] == "environment"


@pytest.mark.parametrize(
    "raw_timeout",
    ["0", "-1", "nan", "inf", "private-timeout-value"],
)
def test_stream_watchdog_rejects_invalid_idle_timeout_without_echo(
    monkeypatch,
    raw_timeout: str,
) -> None:
    monkeypatch.setenv(
        agent_codex.SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS_ENV,
        raw_timeout,
    )

    status = agent_codex.site_ai_codex_stream_budget_status()

    assert status["configured"] is False
    assert "idle_after_progress_timeout_seconds" in status["invalid_fields"]
    assert status["idle_after_progress_timeout_seconds"] == 0.0
    if raw_timeout == "private-timeout-value":
        assert raw_timeout not in str(status)
    with pytest.raises(
        CodexAgentTurnError,
        match="stream budget is not ready: idle_after_progress_timeout_seconds",
    ) as captured:
        agent_codex._validated_stream_budget()
    if raw_timeout == "private-timeout-value":
        assert raw_timeout not in str(captured.value)


def test_stream_watchdog_invalid_generic_timeout_invalidates_inherited_idle(
    monkeypatch,
) -> None:
    raw_timeout = "private-generic-timeout"
    monkeypatch.setenv(
        agent_codex.SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS_ENV,
        raw_timeout,
    )
    monkeypatch.delenv(
        agent_codex.SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS_ENV,
        raising=False,
    )

    status = agent_codex.site_ai_codex_stream_budget_status()

    assert status["configured"] is False
    assert status["substantive_progress_timeout_seconds"] == 0.0
    assert status["idle_after_progress_timeout_seconds"] == 0.0
    assert set(status["invalid_fields"]) >= {
        "substantive_progress_timeout_seconds",
        "idle_after_progress_timeout_seconds",
    }
    assert (
        status["idle_after_progress_timeout_selection_source"]
        == "generic_progress_environment"
    )
    assert raw_timeout not in str(status)
    with pytest.raises(
        CodexAgentTurnError,
        match=(
            "idle_after_progress_timeout_seconds, "
            "substantive_progress_timeout_seconds"
        ),
    ) as captured:
        agent_codex._validated_stream_budget()
    assert raw_timeout not in str(captured.value)


def test_stream_watchdog_uses_300_seconds_before_first_progress(
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.delenv(
        agent_codex.SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS_ENV,
        raising=False,
    )
    monkeypatch.delenv(
        agent_codex.SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS_ENV,
        raising=False,
    )
    now = [100.0]
    monkeypatch.setattr(agent_codex.time, "monotonic", lambda: now[0])
    watchdog = agent_codex._CodexStreamBudgetWatchdog(
        agent_codex.site_ai_codex_stream_budget_status(),
        codex_home=tmp_path,
    )
    watchdog.begin_attempt(None)

    now[0] = 399.999
    watchdog.poll()
    now[0] = 400.0
    with pytest.raises(agent_codex._CodexStreamProgressTimeout) as raised:
        watchdog.poll()

    assert raised.value.stage == "first_progress"
    assert raised.value.timeout_seconds == 300.0
    snapshot = watchdog.snapshot()
    assert snapshot["substantive_progress_timeout_seconds"] == 300.0
    assert snapshot["idle_after_progress_timeout_seconds"] == 600.0


def test_stream_watchdog_uses_600_seconds_after_progress(
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.delenv(
        agent_codex.SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS_ENV,
        raising=False,
    )
    monkeypatch.delenv(
        agent_codex.SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS_ENV,
        raising=False,
    )
    now = [100.0]
    monkeypatch.setattr(agent_codex.time, "monotonic", lambda: now[0])
    watchdog = agent_codex._CodexStreamBudgetWatchdog(
        agent_codex.site_ai_codex_stream_budget_status(),
        codex_home=tmp_path,
    )
    watchdog.begin_attempt(None)
    now[0] = 101.0
    watchdog.observe(
        json.dumps(
            {
                "type": "item.completed",
                "item": {"id": "message-1", "type": "agent_message"},
            }
        )
    )

    now[0] = 700.999
    watchdog.poll()
    now[0] = 701.0
    with pytest.raises(agent_codex._CodexStreamProgressTimeout) as raised:
        watchdog.poll()

    assert raised.value.stage == "idle_after_progress"
    assert raised.value.timeout_seconds == 600.0
    snapshot = watchdog.snapshot()
    assert snapshot["progress_timeout_stage"] == "idle_after_progress"
    assert snapshot["substantive_progress_timeout_selection_source"] == "default"
    assert snapshot["idle_after_progress_timeout_selection_source"] == "default"


def test_stream_watchdog_stops_when_provider_makes_no_substantive_progress(
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.setenv(
        agent_codex.SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS_ENV,
        "1",
    )
    monkeypatch.delenv(
        agent_codex.SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS_ENV,
        raising=False,
    )
    configuration = agent_codex.site_ai_codex_stream_budget_status()
    assert configuration["configured"] is True
    assert configuration["substantive_progress_timeout_seconds"] == 1.0
    watchdog = agent_codex._CodexStreamBudgetWatchdog(
        configuration,
        codex_home=tmp_path,
    )
    clock = iter((100.0, 102.0))
    monkeypatch.setattr(agent_codex.time, "monotonic", lambda: next(clock))

    watchdog.begin_attempt(None)
    with pytest.raises(agent_codex._CodexStreamProgressTimeout) as raised:
        watchdog.poll()

    assert raised.value.stage == "first_progress"
    snapshot = watchdog.snapshot()
    assert snapshot["progress_timed_out"] is True
    assert snapshot["progress_timeout_stage"] == "first_progress"
    assert snapshot["stop_reason"] == "provider_stall"


def test_stream_watchdog_rechecks_concurrent_progress_before_stall(
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.setenv(
        agent_codex.SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS_ENV,
        "1",
    )
    monkeypatch.delenv(
        agent_codex.SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS_ENV,
        raising=False,
    )
    now = [100.0]
    monkeypatch.setattr(agent_codex.time, "monotonic", lambda: now[0])
    watchdog = agent_codex._CodexStreamBudgetWatchdog(
        agent_codex.site_ai_codex_stream_budget_status(),
        codex_home=tmp_path,
    )
    watchdog.begin_attempt(None)

    raced = False

    def racing_clock() -> float:
        nonlocal raced
        assert watchdog._progress_lock.acquire(blocking=False) is True
        watchdog._progress_lock.release()
        if not raced:
            raced = True
            now[0] = 101.5
            watchdog.observe(
                json.dumps(
                    {
                        "type": "item.completed",
                        "item": {"id": "message-race", "type": "agent_message"},
                    }
                )
            )
            return 102.0
        return now[0]

    monkeypatch.setattr(agent_codex.time, "monotonic", racing_clock)
    watchdog.poll()

    snapshot = watchdog.snapshot()
    assert raced is True
    assert snapshot["substantive_progress_seen"] is True
    assert snapshot["progress_timed_out"] is False


def test_stream_watchdog_redrains_rollout_at_timeout_decision_boundary(
    monkeypatch,
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-rollout-race-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    monkeypatch.setenv(
        agent_codex.SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS_ENV,
        "1",
    )
    monkeypatch.delenv(
        agent_codex.SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS_ENV,
        raising=False,
    )
    now = [100.0]
    monkeypatch.setattr(agent_codex.time, "monotonic", lambda: now[0])
    watchdog = agent_codex._CodexStreamBudgetWatchdog(
        agent_codex.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )
    watchdog.begin_attempt(None)
    watchdog.observe(json.dumps({"type": "thread.started", "thread_id": session_id}))
    assert watchdog.snapshot()["rollout_activity_items"] == 1

    original_drain = watchdog._drain_rollout
    append_after_first_drain = [True]

    def racing_drain(
        raw_session: str,
        *,
        enforce: bool = True,
        final: bool = False,
    ) -> None:
        original_drain(raw_session, enforce=enforce, final=final)
        if not append_after_first_drain[0]:
            return
        append_after_first_drain[0] = False
        with rollout.open("a", encoding="utf-8") as stream:
            stream.write(
                json.dumps(
                    {
                        "type": "response_item",
                        "payload": {
                            "type": "reasoning",
                            "encrypted_content": "race-only-payload",
                        },
                    },
                    separators=(",", ":"),
                )
                + "\n"
            )

    monkeypatch.setattr(watchdog, "_drain_rollout", racing_drain)
    now[0] = 102.0

    watchdog.poll()

    snapshot = watchdog.snapshot()
    assert append_after_first_drain == [False]
    assert snapshot["rollout_activity_items"] == 2
    assert snapshot["substantive_progress_seen"] is True
    assert snapshot["progress_timed_out"] is False
    assert "race-only-payload" not in json.dumps(snapshot)


def test_stream_watchdog_progress_timestamp_never_moves_backwards(
    monkeypatch,
    tmp_path,
) -> None:
    now = [100.0]
    monkeypatch.setattr(agent_codex.time, "monotonic", lambda: now[0])
    watchdog = agent_codex._CodexStreamBudgetWatchdog(
        agent_codex.site_ai_codex_stream_budget_status(),
        codex_home=tmp_path,
    )
    watchdog.begin_attempt(None)

    now[0] = 102.0
    watchdog._record_substantive_progress()
    now[0] = 101.0
    watchdog._record_substantive_progress()

    assert watchdog._last_substantive_progress_at == 102.0


def test_stream_watchdog_treats_new_rollout_reasoning_as_provider_activity(
    monkeypatch,
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-reasoning-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    monkeypatch.setenv(
        agent_codex.SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS_ENV,
        "1",
    )
    monkeypatch.delenv(
        agent_codex.SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS_ENV,
        raising=False,
    )
    now = [100.0]
    monkeypatch.setattr(agent_codex.time, "monotonic", lambda: now[0])
    watchdog = agent_codex._CodexStreamBudgetWatchdog(
        agent_codex.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )

    watchdog.begin_attempt(None)
    watchdog.observe(json.dumps({"type": "thread.started", "thread_id": session_id}))
    now[0] = 100.9
    with rollout.open("a", encoding="utf-8") as stream:
        stream.write(
            json.dumps(
                {
                    "type": "response_item",
                    "payload": {
                        "type": "reasoning",
                        "encrypted_content": "must-not-enter-metrics",
                    },
                },
                separators=(",", ":"),
            )
            + "\n"
        )

    watchdog.poll()
    now[0] = 101.8
    watchdog.poll()
    snapshot = watchdog.snapshot()
    assert snapshot["progress_timed_out"] is False
    assert snapshot["substantive_progress_seen"] is True
    assert snapshot["rollout_activity_items"] == 2
    assert "must-not-enter-metrics" not in json.dumps(snapshot)

    now[0] = 102.0
    with pytest.raises(agent_codex._CodexStreamProgressTimeout) as raised:
        watchdog.poll()
    assert raised.value.stage == "idle_after_progress"


def test_stream_watchdog_does_not_treat_nonassistant_rollout_message_as_activity(
    monkeypatch,
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-user-message-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    now = [100.0]
    monkeypatch.setattr(agent_codex.time, "monotonic", lambda: now[0])
    watchdog = agent_codex._CodexStreamBudgetWatchdog(
        agent_codex.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )
    watchdog.begin_attempt(session_id)
    assert watchdog.snapshot()["rollout_activity_items"] == 1

    with rollout.open("a", encoding="utf-8") as stream:
        stream.write(
            json.dumps(
                {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": "ignored"}],
                    },
                },
                separators=(",", ":"),
            )
            + "\n"
        )
    watchdog.poll()

    assert watchdog.snapshot()["rollout_activity_items"] == 1


def test_provider_stall_reconciles_final_rollout_usage_before_reporting(
    monkeypatch,
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-stalled-usage-home"
    rollout = _write_safe_rollout(codex_home, session_id)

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

    with rollout.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(token_event(79_000, 51_456, 956)) + "\n")

    def stalled_run(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        assert stdout_line_observer is not None
        lines = [
            json.dumps({"type": "thread.started", "thread_id": session_id}) + "\n",
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {"id": "message-1", "type": "agent_message"},
                }
            )
            + "\n",
        ]
        for line in lines:
            stdout_line_observer(line)
        with rollout.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(token_event(112_674, 76_800, 966)) + "\n")
        error = agent_codex._CodexStreamProgressTimeout(
            "idle_after_progress",
            agent_codex.SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS,
        )
        error.output = "".join(lines)
        error.stderr = ""
        raise error

    monkeypatch.setattr(agent_codex, "run_process_tree", stalled_run)

    with pytest.raises(CodexAgentTurnError, match="provider stalled") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt="build",
            output_schema=control_envelope_schema(),
            codex_home=codex_home,
        )

    metrics = raised.value.metrics
    assert metrics["progress_timeout_stage"] == "idle_after_progress"
    assert metrics["progress_timeout_seconds"] == 600.0
    assert metrics["attempts"][0]["progress_timeout_seconds"] == 600.0
    assert metrics["stream_budget"]["substantive_progress_timeout_seconds"] == 300.0
    assert metrics["stream_budget"]["idle_after_progress_timeout_seconds"] == 600.0
    assert metrics["usage"]["total_tokens"] == 113_640
    observed = metrics["stream_budget"]["observed"]
    assert observed["cumulative_total_tokens"] == 113_640
    assert observed["uncached_input_plus_output_tokens"] == 36_840


def test_stream_budget_does_not_treat_cli_file_change_path_as_model_visible(
    monkeypatch,
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-stream-file-home"
    codex_home.mkdir()
    _write_safe_rollout(codex_home, session_id)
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
                        "path": str(private_root / "secrets.json"),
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
    rollout = _write_safe_rollout(codex_home, session_id)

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

    with rollout.open("a", encoding="utf-8") as stream:
        stream.write(
            json.dumps(token_event(20, 15, 5), separators=(",", ":")) + "\n",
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
                json.dumps(token_event(100, 80, 10), separators=(",", ":")) + "\n"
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
    assert raised.value.metrics["usage"] == {
        "cached_input_tokens": 65,
        "input_tokens": 80,
        "output_tokens": 5,
        "reasoning_output_tokens": 0,
        "uncached_input_tokens": 15,
        "total_tokens": 85,
    }


def test_codex_stream_tool_budget_persists_across_host_validation_resume(
    monkeypatch,
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-stream-resume-home"
    codex_home.mkdir()
    _write_safe_rollout(codex_home, session_id)
    monkeypatch.setenv(
        agent_codex.SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS_ENV,
        "2",
    )
    envelope = {
        "action": "finish",
        "reason": "one",
        "payload_json": "{}",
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


def test_codex_agent_turn_records_usage_without_tool_payloads(
    monkeypatch, tmp_path
) -> None:
    captured: dict = {}
    stdout = "\n".join(
        [
            '{"type":"thread.started","thread_id":"sess-8"}',
            '{"type":"item.started","item":{"id":"x","type":"mcp_tool_call","tool":"call_tool"}}',
            '{"type":"item.completed","item":{"id":"x","type":"mcp_tool_call","tool":"call_tool","arguments":{"name":"read_generation_guide","arguments":{"topic":"secret"}}}}',
            '{"type":"turn.completed","usage":{"input_tokens":100,"cached_input_tokens":40,"output_tokens":20,"reasoning_output_tokens":5}}',
        ]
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
    assert result.metrics["tool_name_counts"] == {"read_generation_guide": 1}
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
                "command": "cat ../.artifacts/site-ai-real-generation/prior.json",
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


def test_codex_agent_turn_parses_stringified_meta_tool_arguments(
    monkeypatch, tmp_path
) -> None:
    captured: dict = {}
    stdout = "\n".join(
        [
            '{"type":"thread.started","thread_id":"sess-9"}',
            '{"type":"item.completed","item":{"id":"x","type":"mcp_tool_call","tool":"call_tool",'
            '"arguments":"{\\"name\\":\\"read_generation_guide\\",\\"arguments\\":{\\"topic\\":\\"index\\"}}"}}',
            '{"type":"turn.completed","usage":{"input_tokens":1,"output_tokens":1}}',
        ]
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

    assert result.metrics["tool_name_counts"] == {"read_generation_guide": 1}


def test_codex_agent_turn_records_direct_build_evidence_tool(
    monkeypatch, tmp_path
) -> None:
    captured: dict = {}
    stdout = "\n".join(
        [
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
        ]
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

    assert result.metrics["tool_call_count"] == 1
    assert result.metrics["tool_name_counts"] == {BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME: 1}
    assert result.metrics["tool_error_name_counts"] == {}


def test_codex_agent_turn_marks_protocol_level_tool_errors(
    monkeypatch, tmp_path
) -> None:
    captured: dict = {}
    stdout = "\n".join(
        [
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
        ]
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

    assert result.metrics["tool_name_counts"] == {BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME: 1}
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


def test_codex_attempt_aggregation_deduplicates_cumulative_session_usage() -> None:
    attempts = [
        {
            "_usage_session_group": 1,
            "usage": {
                "cached_input_tokens": 4,
                "input_tokens": 10,
                "output_tokens": 2,
                "total_tokens": 12,
            },
        },
        {
            "_usage_session_group": 1,
            "usage_scope": "session_cumulative",
            "usage": {
                "cached_input_tokens": 10,
                "input_tokens": 25,
                "output_tokens": 4,
                "total_tokens": 29,
            },
        },
        {
            "_usage_session_group": 2,
            "usage_scope": "session_cumulative",
            "usage": {
                "cached_input_tokens": 20,
                "input_tokens": 30,
                "output_tokens": 5,
                "total_tokens": 35,
            },
        },
    ]

    metrics = agent_codex._aggregate_attempts(attempts)

    assert metrics["usage"] == {
        "cached_input_tokens": 30,
        "input_tokens": 55,
        "output_tokens": 9,
        "uncached_input_tokens": 25,
        "total_tokens": 64,
    }


def test_time_only_stream_watchdog_keeps_usage_as_telemetry(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv(
        "WEBARCHIVER_SITE_AI_GENERATION_BUDGET_PROFILE",
        "time_only",
    )
    monkeypatch.setenv(
        agent_codex.SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS_ENV,
        "1",
    )
    monkeypatch.setenv(
        agent_codex.SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS_ENV,
        "not-a-timeout",
    )
    status = agent_codex.site_ai_codex_stream_budget_status()
    assert status["configured"] is True
    assert status["enforcement_mode"] == "telemetry_only"
    assert status["substantive_progress_timeout_seconds"] is None
    assert status["idle_after_progress_timeout_seconds"] is None

    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    watchdog = agent_codex._CodexStreamBudgetWatchdog(
        status,
        codex_home=codex_home,
    )
    watchdog.begin_attempt(None)
    watchdog.mark_observer_attached()
    for index in range(3):
        watchdog.observe(
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": f"tool-{index}",
                        "type": "mcp_tool_call",
                    },
                }
            )
        )
    watchdog.poll()
    snapshot = watchdog.snapshot()
    assert snapshot["observed"]["completed_tool_calls"] == 3
    assert snapshot["exhausted"] is False
    assert snapshot["stop_reason"] == "within_budget"
    assert snapshot["exec_attempt_budget"]["limit"] is None
    for index in range(agent_codex.SITE_AI_CODEX_STREAM_MAX_TRACKED_EXEC_ATTEMPTS + 1):
        watchdog._record_exec_attempt(
            "a" * 64,
            {"call_id": f"exec-{index}"},
            enforce=True,
        )
    truncated = watchdog.snapshot()
    assert truncated["exhausted"] is False
    assert truncated["stop_reason"] == "telemetry_incomplete"
    assert truncated["exec_attempt_budget"]["telemetry_truncated"] is True
    assert not (codex_home / agent_codex.SITE_AI_CODEX_STREAM_BUDGET_STATE).exists()


def test_time_only_resumed_watchdog_reports_only_invocation_delta(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv(
        "WEBARCHIVER_SITE_AI_GENERATION_BUDGET_PROFILE",
        "time_only",
    )
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path / "codex-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    _append_token_usage_rollout(
        rollout,
        input_tokens=90,
        cached_input_tokens=0,
        output_tokens=10,
    )
    _append_unified_exec_rollout(rollout, "previous-invocation")
    watchdog = agent_codex._CodexStreamBudgetWatchdog(
        agent_codex.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )

    watchdog.begin_attempt(session_id)
    _append_token_usage_rollout(
        rollout,
        input_tokens=135,
        cached_input_tokens=0,
        output_tokens=15,
    )
    _append_unified_exec_rollout(rollout, "current-invocation")
    watchdog.observe(
        json.dumps(
            {
                "type": "item.completed",
                "item": {"id": "current-tool", "type": "mcp_tool_call"},
            }
        )
    )
    watchdog.refresh()

    snapshot = watchdog.snapshot()
    assert snapshot["usage_accounting_complete"] is True
    assert snapshot["observed"] == {
        "completed_tool_calls": 1,
        "exec_attempts": 1,
        "cumulative_total_tokens": 50,
        "uncached_input_plus_output_tokens": 50,
    }
    assert snapshot["exec_attempt_budget"]["observed"] == 1


def test_time_only_internal_resume_does_not_reset_invocation_baseline(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv(
        "WEBARCHIVER_SITE_AI_GENERATION_BUDGET_PROFILE",
        "time_only",
    )
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path / "codex-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    _append_token_usage_rollout(
        rollout,
        input_tokens=90,
        cached_input_tokens=0,
        output_tokens=10,
    )
    watchdog = agent_codex._CodexStreamBudgetWatchdog(
        agent_codex.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )

    watchdog.begin_attempt(session_id)
    _append_token_usage_rollout(
        rollout,
        input_tokens=135,
        cached_input_tokens=0,
        output_tokens=15,
    )
    watchdog.refresh()
    assert watchdog.snapshot()["observed"]["cumulative_total_tokens"] == 50

    watchdog.begin_attempt(session_id)
    assert watchdog.snapshot()["observed"]["cumulative_total_tokens"] == 50
    _append_token_usage_rollout(
        rollout,
        input_tokens=162,
        cached_input_tokens=0,
        output_tokens=18,
    )
    watchdog.refresh()
    assert watchdog.snapshot()["observed"]["cumulative_total_tokens"] == 80


def test_time_only_fresh_watchdog_reports_full_invocation_usage(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv(
        "WEBARCHIVER_SITE_AI_GENERATION_BUDGET_PROFILE",
        "time_only",
    )
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path / "codex-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    _append_token_usage_rollout(
        rollout,
        input_tokens=90,
        cached_input_tokens=0,
        output_tokens=10,
    )
    watchdog = agent_codex._CodexStreamBudgetWatchdog(
        agent_codex.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )

    watchdog.begin_attempt(None)
    watchdog.observe(json.dumps({"type": "thread.started", "thread_id": session_id}))

    snapshot = watchdog.snapshot()
    assert snapshot["usage_accounting_complete"] is True
    assert snapshot["observed"]["cumulative_total_tokens"] == 100
    assert snapshot["observed"]["uncached_input_plus_output_tokens"] == 100


def test_time_only_watchdog_fails_closed_on_non_monotonic_usage(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv(
        "WEBARCHIVER_SITE_AI_GENERATION_BUDGET_PROFILE",
        "time_only",
    )
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path / "codex-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    _append_token_usage_rollout(
        rollout,
        input_tokens=90,
        cached_input_tokens=0,
        output_tokens=10,
    )
    watchdog = agent_codex._CodexStreamBudgetWatchdog(
        agent_codex.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )

    watchdog.begin_attempt(session_id)
    _append_token_usage_rollout(
        rollout,
        input_tokens=80,
        cached_input_tokens=0,
        output_tokens=10,
    )
    watchdog.refresh()

    snapshot = watchdog.snapshot()
    assert snapshot["usage_accounting_complete"] is False
    assert snapshot["usage_accounting_error"] == "non_monotonic"
    assert snapshot["observed"]["cumulative_total_tokens"] == 0
    assert snapshot["exhausted"] is False
    assert snapshot["stop_reason"] == "telemetry_incomplete"


@pytest.mark.parametrize(
    "usage",
    (
        {"input_tokens": 10, "output_tokens": 1},
        {
            "input_tokens": 10,
            "cached_input_tokens": 0,
            "output_tokens": -1,
        },
    ),
    ids=("incomplete", "negative"),
)
def test_time_only_watchdog_fails_closed_on_invalid_usage(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    usage: dict[str, int],
) -> None:
    monkeypatch.setenv(
        "WEBARCHIVER_SITE_AI_GENERATION_BUDGET_PROFILE",
        "time_only",
    )
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path / "codex-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    with rollout.open("a", encoding="utf-8") as stream:
        stream.write(
            json.dumps(
                {
                    "type": "event_msg",
                    "payload": {
                        "type": "token_count",
                        "info": {"total_token_usage": usage},
                    },
                },
                separators=(",", ":"),
            )
            + "\n"
        )
    watchdog = agent_codex._CodexStreamBudgetWatchdog(
        agent_codex.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )

    watchdog.begin_attempt(session_id)

    snapshot = watchdog.snapshot()
    assert snapshot["usage_accounting_complete"] is False
    assert snapshot["usage_accounting_error"] == "invalid"
    assert snapshot["stop_reason"] == "telemetry_incomplete"


def test_two_time_only_outer_invocations_do_not_repeat_session_usage(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv(
        "WEBARCHIVER_SITE_AI_GENERATION_BUDGET_PROFILE",
        "time_only",
    )
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path / "codex-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    _append_token_usage_rollout(
        rollout,
        input_tokens=90,
        cached_input_tokens=0,
        output_tokens=10,
    )
    status = agent_codex.site_ai_codex_stream_budget_status()

    fresh = agent_codex._CodexStreamBudgetWatchdog(
        status,
        codex_home=codex_home,
    )
    fresh.begin_attempt(None)
    fresh.observe(json.dumps({"type": "thread.started", "thread_id": session_id}))
    first_total = fresh.snapshot()["observed"]["cumulative_total_tokens"]

    resumed = agent_codex._CodexStreamBudgetWatchdog(
        status,
        codex_home=codex_home,
    )
    resumed.begin_attempt(session_id)
    _append_token_usage_rollout(
        rollout,
        input_tokens=135,
        cached_input_tokens=0,
        output_tokens=15,
    )
    resumed.refresh()
    second_total = resumed.snapshot()["observed"]["cumulative_total_tokens"]

    assert (first_total, second_total) == (100, 50)
    assert first_total + second_total == 150
