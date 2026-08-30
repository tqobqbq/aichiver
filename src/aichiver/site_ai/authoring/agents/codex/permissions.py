"""Fail-closed PreToolUse policy for the autonomous Codex build."""

from __future__ import annotations

import json
import re
import secrets
import shlex
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import aichiver.site_ai.authoring.agents.codex.errors as errors
import aichiver.site_ai.authoring.agents.codex.native_runtime as native_runtime

SITE_AI_CODEX_TOOL_GUARD_PROFILE = "aichiver-site-ai-tool-guard-v3"
SITE_AI_CODEX_TOOL_GUARD_FRESH = "fresh"
SITE_AI_CODEX_TOOL_GUARD_VALIDATION = "validation"
SITE_AI_CODEX_ALLOWED_LOCAL_TOOLS = frozenset({"exec", "web_search"})
SITE_AI_CODEX_TOOL_DENIAL_REASON = (
    "This optional tool is unavailable in direct Site-AI authoring."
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
        allowed = tool_name in SITE_AI_CODEX_ALLOWED_LOCAL_TOOLS
    elif profile == SITE_AI_CODEX_TOOL_GUARD_VALIDATION:
        allowed = tool_name in SITE_AI_CODEX_ALLOWED_LOCAL_TOOLS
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
SITE_AI_CODEX_PERMISSION_RUNTIME = "direct_candidate_workspace"
SITE_AI_CODEX_FRESH_WEB_SEARCH_MODE = "live"
SITE_AI_CODEX_VALIDATION_WEB_SEARCH_MODE = "live"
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
# ``codex sandbox`` resolves filesystem rules by specificity, not by order, so a
# blanket ``/etc`` deny cannot be re-opened by a later, narrower read rule.  A
# denied ``/etc`` removes NSS (``getent``, libpq's local user lookup), the
# resolver stub, and the CA bundle, which leaves the model with no working DNS,
# TLS, or PostgreSQL client at all.  Deny the specific host secrets instead and
# keep system configuration readable; ``:minimal`` already excludes ``/root``
# and every project path, so the explicit read list stays the only route to
# repository content.
SITE_AI_CODEX_DENIED_HOST_PATHS = (
    "/etc/shadow",
    "/etc/shadow-",
    "/etc/gshadow",
    "/etc/gshadow-",
    "/etc/sudoers",
    "/etc/sudoers.d",
    "/etc/ssh",
    "/etc/ssl/private",
    "/proc",
)
# ``/etc/resolv.conf`` is a symlink into this runtime directory on
# systemd-resolved hosts; the sandbox refuses to bind a dangling symlink, so
# the target is granted directly and the symlink resolves through it.
SITE_AI_CODEX_RESOLVER_READ_PATHS = (
    "/run/systemd/resolve/stub-resolv.conf",
    "/run/systemd/resolve/resolv.conf",
)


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
    additional_write_paths: tuple[str | Path, ...] = (),
    allowed_network_domains: tuple[str, ...] = (),
    allowed_unix_sockets: tuple[str | Path, ...] = (),
) -> tuple[str, dict[str, object]]:
    """Build one named profile for a writable candidate and direct inputs."""
    if type(network_enabled) is not bool:
        raise TypeError("network_enabled must be bool")
    if type(additional_read_paths) is not tuple:
        raise TypeError("additional_read_paths must be a tuple")
    if type(additional_write_paths) is not tuple:
        raise TypeError("additional_write_paths must be a tuple")
    if type(allowed_network_domains) is not tuple:
        raise TypeError("allowed_network_domains must be a tuple")
    if type(allowed_unix_sockets) is not tuple:
        raise TypeError("allowed_unix_sockets must be a tuple")
    if not network_enabled and (allowed_network_domains or allowed_unix_sockets):
        raise errors.CodexAgentTurnError(
            "network allowlists require an enabled Codex network profile"
        )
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
        *(
            (path, "read")
            for path in SITE_AI_CODEX_RESOLVER_READ_PATHS
            if Path(path).exists()
        ),
        *((path, "deny") for path in SITE_AI_CODEX_DENIED_HOST_PATHS),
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
    normalized_write_paths: list[str] = []
    for raw_path in additional_write_paths:
        path = Path(raw_path).expanduser()
        if not path.is_absolute() or path.is_symlink():
            raise errors.CodexAgentTurnError(
                "additional Codex write path must be an absolute non-symlink path"
            )
        normalized = str(path.resolve(strict=False))
        if normalized not in normalized_write_paths:
            normalized_write_paths.append(normalized)
            filesystem.append((normalized, "write"))
    normalized_unix_sockets: list[str] = []
    for raw_path in allowed_unix_sockets:
        path = Path(raw_path).expanduser()
        if not path.is_absolute() or path.is_symlink():
            raise errors.CodexAgentTurnError(
                "allowed Codex Unix socket must be an absolute non-symlink path"
            )
        normalized = str(path.resolve(strict=False))
        if normalized not in normalized_unix_sockets:
            normalized_unix_sockets.append(normalized)
            # The network rule authorizes connect(2); the filesystem rule
            # makes the exact socket node visible in Codex's private /run.
            filesystem.append((normalized, "read"))
    normalized_network_domains: list[str] = []
    for raw_domain in allowed_network_domains:
        if not isinstance(raw_domain, str):
            raise TypeError("allowed_network_domains must contain strings")
        domain = raw_domain.strip().casefold()
        if (
            not domain
            or len(domain) > 253
            or any(ord(character) < 33 for character in domain)
            or any(character in {'"', "'", "\\"} for character in domain)
        ):
            raise errors.CodexAgentTurnError(
                "allowed Codex network domain is invalid"
            )
        if domain not in normalized_network_domains:
            normalized_network_domains.append(domain)
    encoded_filesystem = ",".join(
        f"{json.dumps(path)}={json.dumps(access)}" for path, access in filesystem
    )
    selected_profile = profile_name or _new_site_ai_codex_permission_profile()
    if not re.fullmatch(r"[a-z][a-z0-9_]{15,96}", selected_profile):
        raise errors.CodexAgentTurnError(
            "site-ai Codex permission profile name is invalid"
        )
    encoded_network = "enabled=" + ("true" if network_enabled else "false")
    if network_enabled:
        encoded_network += ",allow_local_binding=false"
    if normalized_network_domains:
        encoded_domains = ",".join(
            f'{json.dumps(domain)}="allow"'
            for domain in normalized_network_domains
        )
        encoded_network += f",domains={{{encoded_domains}}}"
    if normalized_unix_sockets:
        encoded_sockets = ",".join(
            f'{json.dumps(path)}="allow"' for path in normalized_unix_sockets
        )
        encoded_network += f",unix_sockets={{{encoded_sockets}}}"
    config = (
        f"permissions.{selected_profile}="
        + "{filesystem={"
        + encoded_filesystem
        + "},network={"
        + encoded_network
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
        "additional_write_paths": len(normalized_write_paths),
        "allowed_unix_sockets": len(normalized_unix_sockets),
        "allowed_network_domains": len(normalized_network_domains),
        "local_private_network_guard_enabled": network_enabled,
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
        "denied_host_paths": len(SITE_AI_CODEX_DENIED_HOST_PATHS),
        "system_configuration_readable": True,
        "rtk_guide_readable": guide is not None,
        "additional_workspace_roots": len(normalized_write_paths),
        "inherited_user_mcp_config_loaded": False,
        "custom_mcp_servers": 0,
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
    network_enabled: bool = False,
    additional_read_paths: tuple[str | Path, ...] = (),
    additional_write_paths: tuple[str | Path, ...] = (),
    allowed_network_domains: tuple[str, ...] = (),
    allowed_unix_sockets: tuple[str | Path, ...] = (),
) -> tuple[list[str], dict[str, object]]:
    selected_profile = _new_site_ai_codex_permission_profile()
    config, audit = _site_ai_codex_permission_profile_config(
        sandbox=sandbox,
        native_helper=native_helper,
        rtk_path=rtk_path,
        discover_rtk=discover_rtk,
        profile_name=selected_profile,
        network_enabled=network_enabled,
        additional_read_paths=additional_read_paths,
        additional_write_paths=additional_write_paths,
        allowed_network_domains=allowed_network_domains,
        allowed_unix_sockets=allowed_unix_sockets,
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
            "mcp_tools": (),
            "tool_prefixes": (),
        }
    if capability_profile == "bounded_repair":
        return {
            "guard_mode": SITE_AI_CODEX_TOOL_GUARD_VALIDATION,
            "local_tools": tuple(sorted(SITE_AI_CODEX_ALLOWED_LOCAL_TOOLS)),
            "mcp_tools": (),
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


if __name__ == "__main__":  # pragma: no cover
    main()
