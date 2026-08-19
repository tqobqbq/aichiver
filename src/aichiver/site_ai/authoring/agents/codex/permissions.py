"""Fail-closed PreToolUse policy for the autonomous Codex build."""

from __future__ import annotations

import json
import sys

import re
import secrets
import shlex
import subprocess
from pathlib import Path

import aichiver.site_ai.authoring.agents.codex.errors as errors
import aichiver.site_ai.authoring.agents.codex.native_runtime as native_runtime
import aichiver.site_ai.authoring.agents.codex.policy as policy
from aichiver.site_ai.authoring.mcp.runtime import BROKER_SOCKET_ENV, BROKER_TOKEN_ENV
from aichiver.site_ai.authoring.tools.catalog import BUILD_DIRECT_TOOL_NAMES
from collections.abc import Mapping
from typing import Any

from aichiver.site_ai.authoring.tools.catalog import (
    VALIDATION_REVISION_DIRECT_TOOL_NAMES,
)

SITE_AI_CODEX_TOOL_GUARD_PROFILE = "aichiver-site-ai-tool-guard-v3"
SITE_AI_CODEX_TOOL_GUARD_FRESH = "fresh"
SITE_AI_CODEX_TOOL_GUARD_VALIDATION = "validation"
# ``web_search`` is Codex's built-in web search tool.  It is allowed only in the
# fresh authoring profile so the model can research the public target site and
# existing reference crawlers before writing package code.  The bounded-repair
# (validation) profile keeps the minimal ``exec`` surface and never reaches the
# network for search.
SITE_AI_CODEX_ALLOWED_LOCAL_TOOLS = frozenset({"exec", "web_search"})
SITE_AI_CODEX_VALIDATION_LOCAL_TOOLS = frozenset({"exec"})
SITE_AI_CODEX_ALLOWED_TOOL_PREFIXES = ("mcp__aichiver__",)
SITE_AI_CODEX_VALIDATION_MCP_TOOLS = tuple(
    f"mcp__aichiver__{name}" for name in VALIDATION_REVISION_DIRECT_TOOL_NAMES
)
_SITE_AI_CODEX_VALIDATION_MCP_TOOL_SET = frozenset(SITE_AI_CODEX_VALIDATION_MCP_TOOLS)
SITE_AI_CODEX_TOOL_DENIAL_REASON = (
    "This local tool is unavailable; use the aichiver MCP tools."
)


def codex_tool_guard_result(
    payload: object,
    *,
    profile: str = SITE_AI_CODEX_TOOL_GUARD_FRESH,
) -> dict[str, object]:
    tool_name = (
        str(payload.get("tool_name") or "") if isinstance(payload, Mapping) else ""
    )
    if profile == SITE_AI_CODEX_TOOL_GUARD_FRESH:
        allowed = (
            tool_name in SITE_AI_CODEX_ALLOWED_LOCAL_TOOLS
            or tool_name.startswith(SITE_AI_CODEX_ALLOWED_TOOL_PREFIXES)
        )
    elif profile == SITE_AI_CODEX_TOOL_GUARD_VALIDATION:
        allowed = (
            tool_name in SITE_AI_CODEX_VALIDATION_LOCAL_TOOLS
            or tool_name in _SITE_AI_CODEX_VALIDATION_MCP_TOOL_SET
        )
    else:
        allowed = False
    if allowed:
        return {}
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": SITE_AI_CODEX_TOOL_DENIAL_REASON,
        }
    }


def main() -> None:
    try:
        payload: Any = json.load(sys.stdin)
    except (OSError, TypeError, ValueError):
        payload = None
    json.dump(
        codex_tool_guard_result(
            payload,
            profile=(sys.argv[1] if len(sys.argv) == 2 else ""),
        ),
        sys.stdout,
        ensure_ascii=True,
        separators=(",", ":"),
    )
    sys.stdout.write("\n")
    sys.stdout.flush()


SITE_AI_CODEX_PERMISSION_PROFILE = "aichiver_site_ai_isolated"
SITE_AI_CODEX_PERMISSION_RUNTIME = "minimal_runtime_readonly_workspace"
SITE_AI_CODEX_MCP_SERVER = "aichiver"
# The fresh authoring phase enables Codex's built-in web search ("live") so the
# model may research the public target site and existing reference crawlers
# before it writes package code.  The bounded-repair (validation) phase keeps it
# disabled: that phase only applies small, host-audited code fixes and never
# needs the network for search.  Both values are host-fixed per phase and cannot
# be overridden by a candidate or config override.
SITE_AI_CODEX_FRESH_WEB_SEARCH_MODE = "live"
SITE_AI_CODEX_VALIDATION_WEB_SEARCH_MODE = "disabled"
SITE_AI_CODEX_APPS_DEFAULT_TOOLS_APPROVAL_MODE = "writes"
SITE_AI_CODEX_APPS_DESTRUCTIVE_ENABLED = False
SITE_AI_CODEX_APPS_OPEN_WORLD_ENABLED = False
SITE_AI_CODEX_DISABLED_FEATURES = (
    "apps",
    "browser_use",
    "browser_use_external",
    "browser_use_full_cdp_access",
    "computer_use",
    "enable_mcp_apps",
    "goals",
    "image_generation",
    "in_app_browser",
    "memories",
    "multi_agent",
    "multi_agent_v2",
    "network_proxy",
    "plugin_sharing",
    "plugins",
    "remote_plugin",
    "skill_mcp_dependency_install",
    "skill_search",
    "workspace_dependencies",
)
SITE_AI_CODEX_ENABLED_FEATURES: tuple[str, ...] = ()


def codex_mcp_config_flags(
    name: str,
    *,
    command: str,
    args: list[str],
    env_vars: list[str] | tuple[str, ...] | None = None,
    default_tools_approval_mode: str | None = None,
    required: bool = False,
) -> list[str]:
    """Register a stdio MCP server without putting environment values in argv."""

    flags = [
        "-c",
        f"mcp_servers.{name}.command={policy.codex_config_value(command)}",
        "-c",
        f"mcp_servers.{name}.args={policy.codex_config_value(list(args))}",
    ]
    if env_vars:
        names = sorted({str(item).strip() for item in env_vars if str(item).strip()})
        flags += [
            "-c",
            f"mcp_servers.{name}.env_vars={policy.codex_config_value(names)}",
        ]
    if default_tools_approval_mode:
        flags += [
            "-c",
            f"mcp_servers.{name}.default_tools_approval_mode="
            f"{policy.codex_config_value(default_tools_approval_mode)}",
        ]
    if required:
        flags += ["-c", f"mcp_servers.{name}.required=true"]
    return flags


def _new_site_ai_codex_permission_profile() -> str:
    return f"{SITE_AI_CODEX_PERMISSION_PROFILE}_{secrets.token_hex(16)}"


def _site_ai_codex_permission_profile_config(
    *,
    sandbox: str,
    native_helper: Path | None = None,
    rtk_path: Path | None = None,
    discover_rtk: bool = True,
    profile_name: str | None = None,
    network_enabled: bool = False,
    additional_read_paths: tuple[str | Path, ...] = (),
) -> tuple[str, dict[str, object]]:
    """Build one named permission profile for a clean authoring workspace.

    Production MCP authoring keeps the defaults: no direct network and no
    extra filesystem roots. Local CLI experiments may explicitly enable
    network and expose current-production read-only inputs such as the real
    Artifact packfile root without widening the writable workspace.
    """
    if type(network_enabled) is not bool:
        raise TypeError("network_enabled must be bool")
    if type(additional_read_paths) is not tuple:
        raise TypeError("additional_read_paths must be a tuple")
    workspace_access = {
        "read-only": "read",
        "workspace-write": "write",
    }.get(str(sandbox))
    if workspace_access is None:
        raise errors.CodexAgentTurnError(
            "site-ai Codex sandbox must be read-only or workspace-write"
        )
    helper = native_helper or native_runtime._resolve_native_codex_helper()
    if not helper.is_absolute():
        raise errors.CodexAgentTurnError(
            "site-ai Codex native sandbox helper path must be absolute"
        )
    code_mode_host = helper.with_name(native_runtime.SITE_AI_CODEX_CODE_MODE_HOST)
    native_zsh = helper.parent.parent / "codex-resources" / "zsh" / "bin" / "zsh"
    guide = (
        native_runtime._resolve_site_ai_codex_rtk_path()
        if discover_rtk and rtk_path is None
        else rtk_path
    )
    filesystem: list[tuple[str, str]] = [
        (":minimal", "read"),
        (":workspace_roots", workspace_access),
        ("/etc", "deny"),
        ("/proc", "deny"),
        (str(helper), "read"),
        (str(code_mode_host), "read"),
        (str(native_zsh), "read"),
    ]
    if guide is not None:
        if not guide.is_absolute():
            raise errors.CodexAgentTurnError(
                "site-ai Codex RTK guide path must be absolute"
            )
        filesystem.append((str(guide), "read"))
    normalized_read_paths: list[str] = []
    for raw_path in additional_read_paths:
        path = Path(raw_path).expanduser()
        if not path.is_absolute() or path.is_symlink():
            raise errors.CodexAgentTurnError(
                "additional Codex read path must be an absolute non-symlink path"
            )
        normalized = str(path.resolve(strict=False))
        if normalized not in normalized_read_paths:
            normalized_read_paths.append(normalized)
            filesystem.append((normalized, "read"))
    encoded_filesystem = ",".join(
        f"{json.dumps(path)}={json.dumps(access)}" for path, access in filesystem
    )
    selected_profile = profile_name or _new_site_ai_codex_permission_profile()
    if not re.fullmatch(r"[a-z][a-z0-9_]{15,96}", selected_profile):
        raise errors.CodexAgentTurnError(
            "site-ai Codex permission profile name is invalid"
        )
    config = (
        f"permissions.{selected_profile}="
        f"{{filesystem={{{encoded_filesystem}}},network={{enabled="
        + ("true" if network_enabled else "false")
        + "}}"
    )
    audit = {
        "permission_profile": SITE_AI_CODEX_PERMISSION_PROFILE,
        "permission_profile_instance_randomized": selected_profile
        != SITE_AI_CODEX_PERMISSION_PROFILE,
        "permission_runtime": SITE_AI_CODEX_PERMISSION_RUNTIME,
        "workspace_access": workspace_access,
        "direct_network_enabled": network_enabled,
        "additional_read_paths": len(normalized_read_paths),
        "native_codex_helper_readable": True,
        "native_code_mode_host_readable": True,
        "native_zsh_readable": True,
        "native_runtime_model_access": "exact_files_read_only",
        # Codex's Linux bubblewrap runtime mounts a private procfs for the
        # sandbox PID namespace after applying filesystem path rules.  The
        # profile deny is defense in depth, not a truthful claim that the
        # private procfs is absent.  Preflight verifies that host PIDs are
        # hidden and that the readable private process environments are
        # scrubbed by the shell environment policy.
        "proc_model_access": "private_namespace_scrubbed",
        "rtk_guide_readable": guide is not None,
        "additional_workspace_roots": 0,
        "inherited_user_mcp_config_loaded": False,
        "effective_mcp_surface_verified": True,
        "registered_mcp_servers": [SITE_AI_CODEX_MCP_SERVER],
        # Permission-layer default reflects the fresh authoring phase; the
        # bounded-repair phase is narrowed by the model_audit override below.
        "web_search_enabled": SITE_AI_CODEX_FRESH_WEB_SEARCH_MODE != "disabled",
        "web_search_mode": SITE_AI_CODEX_FRESH_WEB_SEARCH_MODE,
        "apps_enabled": False,
        "apps_default_tools_approval_mode": (
            SITE_AI_CODEX_APPS_DEFAULT_TOOLS_APPROVAL_MODE
        ),
        "apps_destructive_enabled": SITE_AI_CODEX_APPS_DESTRUCTIVE_ENABLED,
        "apps_open_world_enabled": SITE_AI_CODEX_APPS_OPEN_WORLD_ENABLED,
        "apps_annotated_write_actions_require_approval": False,
        "apps_noninteractive_annotated_write_fail_closed": True,
        "external_plugins_enabled_by_launch_config": False,
        "external_user_skills_enabled_by_launch_config": False,
        "bundled_skills_enabled": False,
        "skill_instructions_included": False,
        "orchestrator_skills_enabled": False,
        "external_user_instructions_enabled_by_launch_config": False,
        "external_user_hooks_enabled_by_launch_config": False,
        # This audit describes the code-owned launch configuration.  Runtime
        # prompt-input observation belongs to the no-model preflight canary;
        # do not misreport an unobserved Codex world state as verified here.
        "external_world_state_observation": "not_observed",
        "disabled_optional_features": list(SITE_AI_CODEX_DISABLED_FEATURES),
    }
    return config, audit


def _site_ai_codex_permission_flags(
    *,
    sandbox: str,
    native_helper: Path | None = None,
    rtk_path: Path | None = None,
    discover_rtk: bool = True,
) -> tuple[list[str], dict[str, object]]:
    selected_profile = _new_site_ai_codex_permission_profile()
    config, audit = _site_ai_codex_permission_profile_config(
        sandbox=sandbox,
        native_helper=native_helper,
        rtk_path=rtk_path,
        discover_rtk=discover_rtk,
        profile_name=selected_profile,
    )
    return (
        [
            "-c",
            f'default_permissions="{selected_profile}"',
            "-c",
            config,
        ],
        audit,
    )


def _site_ai_codex_web_search_mode(*, validation_revision: bool) -> str:
    """Return the host-fixed web_search mode for the active capability phase."""

    if validation_revision:
        return SITE_AI_CODEX_VALIDATION_WEB_SEARCH_MODE
    return SITE_AI_CODEX_FRESH_WEB_SEARCH_MODE


def _site_ai_codex_capability_descriptor(
    capability_profile: str,
) -> dict[str, tuple[str, ...] | str]:
    if capability_profile == "fresh_authoring":
        return {
            "guard_mode": SITE_AI_CODEX_TOOL_GUARD_FRESH,
            "local_tools": tuple(sorted(SITE_AI_CODEX_ALLOWED_LOCAL_TOOLS)),
            "mcp_tools": tuple(
                f"mcp__aichiver__{name}" for name in BUILD_DIRECT_TOOL_NAMES
            ),
            "tool_prefixes": tuple(SITE_AI_CODEX_ALLOWED_TOOL_PREFIXES),
        }
    if capability_profile == "bounded_repair":
        return {
            "guard_mode": SITE_AI_CODEX_TOOL_GUARD_VALIDATION,
            "local_tools": tuple(sorted(SITE_AI_CODEX_VALIDATION_LOCAL_TOOLS)),
            "mcp_tools": tuple(SITE_AI_CODEX_VALIDATION_MCP_TOOLS),
            "tool_prefixes": (),
        }
    raise errors.CodexAgentTurnError("site-ai Codex capability profile is invalid")


def _site_ai_codex_tool_guard_flags(
    *,
    validation_revision: bool = False,
) -> list[str]:
    if type(validation_revision) is not bool:
        raise TypeError("validation_revision must be bool")
    capability = _site_ai_codex_capability_descriptor(
        "bounded_repair" if validation_revision else "fresh_authoring"
    )
    guard_profile = str(capability["guard_mode"])
    command = shlex.join(
        [
            sys.executable,
            "-B",
            "-m",
            "aichiver.site_ai.authoring.agents.codex.permissions",
            guard_profile,
        ]
    )
    config = (
        'hooks.PreToolUse=[{matcher="*",hooks=[{type="command",command='
        + json.dumps(command)
        + ',timeout=5,statusMessage="Applying site-AI tool policy"}]}]'
    )
    return [
        "--enable",
        "hooks",
        "--dangerously-bypass-hook-trust",
        "-c",
        config,
    ]


def _site_ai_codex_app_policy_flags() -> list[str]:
    """Disable Apps independently at both feature and config layers."""

    return [
        "-c",
        "apps._default.enabled=false",
        "-c",
        "apps._default.default_tools_approval_mode="
        + json.dumps(SITE_AI_CODEX_APPS_DEFAULT_TOOLS_APPROVAL_MODE),
        "-c",
        "apps._default.destructive_enabled="
        + ("true" if SITE_AI_CODEX_APPS_DESTRUCTIVE_ENABLED else "false"),
        "-c",
        "apps._default.open_world_enabled=false",
    ]


def _site_ai_codex_skill_isolation_flags() -> list[str]:
    """Keep inherited skills and local memory out of the clean room."""

    return [
        "-c",
        "skills.bundled.enabled=false",
        "-c",
        "skills.include_instructions=false",
        "-c",
        "orchestrator.skills.enabled=false",
        "-c",
        "memories.use_memories=false",
        "-c",
        "memories.generate_memories=false",
    ]


def _authoring_mcp_env(values: dict[str, str]) -> dict[str, str]:
    expected = {BROKER_SOCKET_ENV, BROKER_TOKEN_ENV}
    if set(values) != expected:
        raise errors.CodexAgentTurnError(
            "site-AI MCP requires exactly one host broker capability"
        )
    normalized = {str(name): str(value).strip() for name, value in values.items()}
    if any(not value or "\x00" in value for value in normalized.values()):
        raise errors.CodexAgentTurnError("site-AI MCP capability is malformed")
    return normalized


def _assert_effective_site_ai_mcp_surface(
    *,
    native_helper: Path,
    exec_argv: list[str],
    run_env: dict[str, str],
    expected_command: str,
    expected_args: list[str],
    expected_env_names: list[str],
    runner=subprocess.run,
) -> None:
    """Fail before model launch unless effective MCP config is exactly ours."""
    config_values = [
        exec_argv[index + 1]
        for index, item in enumerate(exec_argv[:-1])
        if item == "-c"
    ]
    probe_argv = [str(native_helper)]
    for value in config_values:
        probe_argv += ["-c", value]
    list_argv = [*probe_argv, "mcp", "list", "--json"]
    get_argv = [
        *probe_argv,
        "mcp",
        "get",
        SITE_AI_CODEX_MCP_SERVER,
        "--json",
    ]
    try:
        list_proc = runner(
            list_argv,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            env=run_env,
        )
        get_proc = runner(
            get_argv,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            env=run_env,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise errors.CodexAgentTurnError(
            "site-ai effective MCP isolation probe failed"
        ) from exc
    try:
        payload = json.loads(str(list_proc.stdout or ""))
        effective = json.loads(str(get_proc.stdout or ""))
    except (TypeError, json.JSONDecodeError) as exc:
        raise errors.CodexAgentTurnError(
            "site-ai effective MCP isolation probe failed"
        ) from exc
    names = (
        [item.get("name") for item in payload if isinstance(item, dict)]
        if isinstance(payload, list)
        else None
    )
    expected_transport = {
        "type": "stdio",
        "command": expected_command,
        "args": expected_args,
        "env": None,
        "env_vars": expected_env_names,
        "cwd": None,
    }
    expected_entry = {
        "name": SITE_AI_CODEX_MCP_SERVER,
        "enabled": True,
        "disabled_reason": None,
        "transport": expected_transport,
        "enabled_tools": None,
        "disabled_tools": None,
        "startup_timeout_sec": None,
        "tool_timeout_sec": None,
    }
    if (
        list_proc.returncode != 0
        or get_proc.returncode != 0
        or names != [SITE_AI_CODEX_MCP_SERVER]
        or effective != expected_entry
    ):
        raise errors.CodexAgentTurnError(
            "site-ai effective MCP surface is not isolated"
        )


if __name__ == "__main__":  # pragma: no cover
    main()
