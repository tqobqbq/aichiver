"""Value-free Codex session, attempt, stderr, rollout, and usage telemetry."""

from __future__ import annotations

import json
import os
import shlex
import stat
import subprocess
import time
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from uuid import UUID

import aichiver.site_ai.authoring.agents.codex.permissions as permissions
import aichiver.site_ai.authoring.agents.codex.policy as policy
from aichiver.site_ai.authoring.visibility.aggregate import (
    merge_model_visibility_audits,
)

_CODEX_REQUIRED_INSTRUCTIONS_PATH = str(Path.home() / ".codex" / "RTK.md")
_CODEX_REQUIRED_INSTRUCTIONS_READ_COMMANDS = frozenset(
    {"cat", "head", "nl", "tail", "wc"}
)
_CODEX_READONLY_SHELL_WRAPPERS = frozenset(
    {
        ("bash", "-c"),
        ("bash", "-lc"),
        ("sh", "-c"),
        ("sh", "-lc"),
        ("/bin/bash", "-c"),
        ("/bin/bash", "-lc"),
        ("/bin/sh", "-c"),
        ("/bin/sh", "-lc"),
        ("/usr/bin/bash", "-c"),
        ("/usr/bin/bash", "-lc"),
        ("/usr/bin/sh", "-c"),
        ("/usr/bin/sh", "-lc"),
    }
)
_TELEMETRY_COMMAND_NAMES = frozenset(
    {
        "awk",
        "bash",
        "cat",
        "cut",
        "env",
        "export",
        "find",
        "git",
        "head",
        "jq",
        "ls",
        "nl",
        "pgrep",
        "printenv",
        "ps",
        "pstree",
        "python",
        "python3",
        "rg",
        "rtk",
        "sed",
        "set",
        "sh",
        "sort",
        "tail",
        "top",
        "wc",
    }
)
_SIMULATED_TOOL_TEXT_MARKERS = (
    "to=functions.exec",
    "to=functions.apply_patch",
    "tools.apply_patch(",
    "tools.exec_command(",
    "tools.mcp__aichiver__",
)
_CODEX_TOKEN_USAGE_KEYS = (
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
)


def _normalized_token_usage(value: object) -> dict[str, int] | None:
    if not isinstance(value, Mapping):
        return None
    usage = {
        key: count
        for key in _CODEX_TOKEN_USAGE_KEYS
        if isinstance((count := value.get(key)), int)
        and not isinstance(count, bool)
        and count >= 0
    }
    return usage or None


def _cumulative_token_usage(event: Mapping[str, object]) -> dict[str, int] | None:
    if event.get("type") != "event_msg":
        return None
    payload = event.get("payload")
    if not isinstance(payload, Mapping) or payload.get("type") != "token_count":
        return None
    info = payload.get("info")
    return _normalized_token_usage(
        info.get("total_token_usage") if isinstance(info, Mapping) else None
    )


def _token_usage_with_total(usage: Mapping[str, int]) -> dict[str, int]:
    return {
        **{
            key: int(usage[key])
            for key in sorted(usage)
            if key in _CODEX_TOKEN_USAGE_KEYS
        },
        "total_tokens": int(
            usage.get("input_tokens", 0) + usage.get("output_tokens", 0)
        ),
    }


def codex_session_token_usage(
    session_id: str | None,
    *,
    codex_home: str | Path | None = None,
) -> dict[str, int] | None:
    """Read only the last cumulative token counter for one opaque Codex session."""

    raw_session_id = str(session_id or "").strip().casefold()
    try:
        normalized_session_id = str(UUID(raw_session_id))
    except (ValueError, AttributeError):
        return None
    if raw_session_id != normalized_session_id:
        return None
    home = Path(
        codex_home
        if codex_home is not None
        else os.environ.get("CODEX_HOME") or Path.home() / ".codex"
    ).expanduser()
    sessions_root = (home / "sessions").resolve(strict=False)
    if not sessions_root.is_dir():
        return None
    candidates: list[Path] = []
    for candidate in sessions_root.rglob(f"*-{normalized_session_id}.jsonl"):
        if candidate.is_symlink():
            continue
        try:
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(sessions_root)
        except (OSError, ValueError):
            continue
        if resolved.is_file():
            candidates.append(resolved)
            if len(candidates) > 1:
                return None
    if len(candidates) != 1:
        return None
    latest: dict[str, int] | None = None
    try:
        with candidates[0].open(encoding="utf-8") as stream:
            for line in stream:
                # Avoid parsing prompt/output records; only token counter lines
                # are materialized as JSON in the host process.
                if '"token_count"' not in line or '"total_token_usage"' not in line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(event, Mapping):
                    parsed = _cumulative_token_usage(event)
                    if parsed is not None:
                        latest = parsed
    except (OSError, UnicodeError):
        return None
    return _token_usage_with_total(latest) if latest is not None else None


def codex_item_type_is_tool(item_type: str) -> bool:
    """Match every Codex JSONL item that represents a completed tool call."""

    return "tool" in item_type or item_type in {
        "command_execution",
        "file_change",
        "web_search",
    }


def parse_codex_jsonl_telemetry(
    stdout: str,
    *,
    reference_root: str | Path | None = None,
) -> dict[str, object]:
    """Summarize Codex JSONL without retaining prompts, arguments, or outputs.

    ``codex exec --json`` exposes completed output *items*, but not the underlying
    API response boundaries. Consequently the exact agent-message item count
    below must not be interpreted as a model-response or continuation count.
    """

    event_types: Counter[str] = Counter()
    completed_item_types: Counter[str] = Counter()
    completed_error_categories: Counter[str] = Counter()
    tool_names: Counter[str] = Counter()
    tool_error_names: Counter[str] = Counter()
    command_shape_counts: Counter[str] = Counter()
    command_error_kind_counts: Counter[str] = Counter()
    failure_event_kind_counts: Counter[str] = Counter()
    boundary_reasons: Counter[str] = Counter()
    usage: Counter[str] = Counter()
    cumulative_usage: dict[str, int] | None = None
    simulated_tool_call_message_count = 0
    event_count = 0
    completed_item_ids: set[str] = set()
    for line in (stdout or "").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        event_count += 1
        event_type = str(event.get("type") or "unknown")
        event_types[event_type] += 1
        if event_type in {"error", "turn.failed"}:
            failure_event_kind_counts[_failure_text_category(event)] += 1
        raw_usage = event.get("usage")
        if isinstance(raw_usage, Mapping):
            for key in _CODEX_TOKEN_USAGE_KEYS:
                value = raw_usage.get(key)
                if (
                    isinstance(value, int)
                    and not isinstance(value, bool)
                    and value >= 0
                ):
                    usage[key] += value
        parsed_total_usage = _cumulative_token_usage(event)
        if parsed_total_usage is not None:
            # token_count totals are cumulative. The last valid event replaces
            # incremental top-level usage for this CLI stream.
            cumulative_usage = parsed_total_usage
        item = event.get("item")
        if event_type != "item.completed" or not isinstance(item, Mapping):
            continue
        item_id = str(item.get("id") or "")
        if item_id and item_id in completed_item_ids:
            continue
        if item_id:
            completed_item_ids.add(item_id)
        item_type = str(item.get("type") or "unknown")
        completed_item_types[item_type] += 1
        if item_type == "error":
            completed_error_categories[_failure_text_category(item)] += 1
        if item_type == "agent_message" and _looks_like_simulated_tool_call(item):
            simulated_tool_call_message_count += 1
        if not codex_item_type_is_tool(item_type):
            continue
        if item_type == "command_execution" and reference_root is not None:
            for reason in _command_boundary_reasons(item, reference_root):
                boundary_reasons[reason] += 1
        if item_type == "command_execution":
            status = "error" if _codex_tool_item_is_error(item) else "ok"
            command_shape_counts[f"{_command_shape(item)}:{status}"] += 1
            command_error_kind = _command_error_kind(item)
            if command_error_kind:
                command_error_kind_counts[command_error_kind] += 1
        tool_name = item.get("tool") or item.get("name") or item_type
        arguments = item.get("arguments")
        if isinstance(arguments, str):
            try:
                parsed_arguments = json.loads(arguments)
            except json.JSONDecodeError:
                parsed_arguments = None
            arguments = (
                parsed_arguments if isinstance(parsed_arguments, Mapping) else arguments
            )
        if str(tool_name) == "call_tool" and isinstance(arguments, Mapping):
            nested = arguments.get("name")
            if isinstance(nested, str) and nested.strip():
                tool_name = nested.strip()
        normalized_tool_name = str(tool_name)
        tool_names[normalized_tool_name] += 1
        if _codex_tool_item_is_error(item):
            tool_error_names[normalized_tool_name] += 1
    effective_usage = cumulative_usage if cumulative_usage is not None else usage
    return {
        "event_count": event_count,
        "event_type_counts": dict(sorted(event_types.items())),
        "completed_item_count": sum(completed_item_types.values()),
        "completed_item_type_counts": dict(sorted(completed_item_types.items())),
        "completed_error_category_counts": dict(
            sorted(completed_error_categories.items())
        ),
        "completed_agent_message_item_count": int(
            completed_item_types["agent_message"]
        ),
        "simulated_tool_call_message_count": simulated_tool_call_message_count,
        "tool_call_count": sum(tool_names.values()),
        "tool_name_counts": dict(sorted(tool_names.items())),
        "tool_error_name_counts": dict(sorted(tool_error_names.items())),
        "command_shape_counts": dict(sorted(command_shape_counts.items())),
        "command_error_kind_counts": dict(sorted(command_error_kind_counts.items())),
        "failure_event_kind_counts": dict(sorted(failure_event_kind_counts.items())),
        "filesystem_boundary_violation_count": sum(boundary_reasons.values()),
        "filesystem_boundary_violation_reasons": dict(sorted(boundary_reasons.items())),
        "usage": _token_usage_with_total(effective_usage),
        "usage_scope": (
            "session_cumulative"
            if cumulative_usage is not None
            else "stream_incremental"
        ),
    }


def session_id_from_events(stdout: str) -> str | None:
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        for key in ("session_id", "thread_id", "conversation_id"):
            value = event.get(key) if isinstance(event, dict) else None
            if isinstance(value, str) and value:
                return value
    return None


def _looks_like_simulated_tool_call(item: Mapping[str, object]) -> bool:
    """Detect protocol-shaped assistant text without retaining or executing it."""

    parts: list[str] = []
    text = item.get("text")
    if isinstance(text, str):
        parts.append(text)
    content = item.get("content")
    if isinstance(content, str):
        parts.append(content)
    elif isinstance(content, list):
        for entry in content:
            if not isinstance(entry, Mapping):
                continue
            entry_text = entry.get("text")
            if isinstance(entry_text, str):
                parts.append(entry_text)
    normalized = "\n".join(parts).casefold()
    return any(marker in normalized for marker in _SIMULATED_TOOL_TEXT_MARKERS)


def _command_boundary_reasons(
    item: Mapping[str, object],
    reference_root: str | Path,
) -> tuple[str, ...]:
    """Return bounded reason labels without retaining command text."""

    raw = item.get("command") or item.get("cmd") or item.get("arguments")
    if isinstance(raw, Mapping):
        raw = raw.get("command") or raw.get("cmd")
    if not isinstance(raw, str) or not raw.strip():
        return ()
    text = raw.strip()
    reasons: set[str] = set()
    lower = text.casefold()
    try:
        tokens = shlex.split(text)
    except ValueError:
        tokens = text.split()
    effective_tokens = _unwrapped_command_tokens(tokens)
    command = _safe_command_name(effective_tokens[0]) if effective_tokens else ""
    if command in {"env", "printenv", "set", "export"}:
        reasons.add("shell_environment_enumeration")
    if command in {"ps", "pgrep", "pstree", "top"}:
        reasons.add("process_enumeration")
    allowed_instructions_read = _is_required_codex_instructions_read(text, tokens)
    for marker, reason in (
        (".artifacts", "evaluation_artifact_path"),
        (".codex", "codex_state_path"),
    ):
        if marker == ".codex" and allowed_instructions_read:
            continue
        if marker in lower:
            reasons.add(reason)
    if (
        "$home" in lower
        or "${home}" in lower
        or "$pwd" in lower
        or "${pwd}" in lower
        or "~/." in lower
    ):
        reasons.add("home_path")
    allowed = Path(reference_root).expanduser().resolve(strict=False)
    system_prefixes = ("/usr/", "/bin/", "/sbin/", "/lib", "/dev/", "/proc/", "/sys/")
    for token in tokens:
        token_lower = token.casefold()
        allowed_instruction_token = (
            allowed_instructions_read and token == _CODEX_REQUIRED_INSTRUCTIONS_PATH
        )
        if "/proc/" in token_lower:
            if "environ" in token_lower:
                reasons.add("process_environment_path")
            if "cmdline" in token_lower:
                reasons.add("process_command_line_path")
        pathish = (
            token.startswith(("/", "./", "../", "~/"))
            or "/" in token
            or "\\" in token
            or token_lower.endswith((".json", ".sqlite", ".toml"))
        )
        if pathish:
            for marker, reason in (
                (".artifacts", "evaluation_artifact_path"),
                (".codex", "codex_state_path"),
                ("prior", "prior_run_path"),
                ("credentials", "credential_path"),
                ("config.toml", "local_config_path"),
            ):
                if marker == ".codex" and allowed_instructions_read:
                    continue
                if marker in token_lower:
                    reasons.add(reason)
        if ".." in Path(token).parts:
            reasons.add("parent_path")
        path_token = token.split("=", 1)[1] if "=" in token else token
        if path_token.startswith("/") and not path_token.startswith(system_prefixes):
            if allowed_instruction_token:
                continue
            candidate = Path(path_token).resolve(strict=False)
            try:
                candidate.relative_to(allowed)
            except ValueError:
                reasons.add("absolute_path_outside_reference")
    return tuple(sorted(reasons))


def _command_shape(item: Mapping[str, object]) -> str:
    """Return a non-sensitive command family label, never command text."""

    raw = item.get("command") or item.get("cmd") or item.get("arguments")
    if isinstance(raw, Mapping):
        raw = raw.get("command") or raw.get("cmd")
    if not isinstance(raw, str) or not raw.strip():
        return "unknown"
    try:
        tokens = shlex.split(raw)
    except ValueError:
        tokens = raw.split()
    if not tokens:
        return "unknown"
    effective_tokens = tokens
    command = _safe_command_name(effective_tokens[0])
    if command in {"bash", "sh"} and len(tokens) >= 3 and tokens[1] in {"-c", "-lc"}:
        try:
            nested = shlex.split(tokens[2])
        except ValueError:
            nested = tokens[2].split()
        if nested:
            effective_tokens = nested
            command = _safe_command_name(effective_tokens[0])
    if command == "rtk" and len(effective_tokens) >= 2:
        subcommand = _safe_command_name(effective_tokens[1])
        if subcommand == "proxy" and len(effective_tokens) >= 3:
            proxied = _safe_command_name(effective_tokens[2])
            command = f"rtk/proxy/{proxied}"
        else:
            command = f"rtk/{subcommand}"
    return command[:40]


def _unwrapped_command_tokens(tokens: list[str]) -> list[str]:
    """Return the first effective command while preserving safe telemetry."""

    effective = list(tokens)
    for _ in range(2):
        if not effective:
            return []
        command = Path(effective[0]).name.casefold()
        if (
            command in {"bash", "sh"}
            and len(effective) >= 3
            and effective[1]
            in {
                "-c",
                "-lc",
            }
        ):
            try:
                effective = shlex.split(effective[2])
            except ValueError:
                effective = effective[2].split()
            continue
        if command == "rtk" and len(effective) >= 2:
            offset = 2 if effective[1] == "proxy" else 1
            if len(effective) > offset:
                effective = effective[offset:]
                continue
        break
    return effective


def _safe_command_name(token: object) -> str:
    name = Path(str(token or "")).name.casefold()
    if name == "proxy":
        return name
    return name if name in _TELEMETRY_COMMAND_NAMES else "other"


def _command_error_kind(item: Mapping[str, object]) -> str:
    """Classify a command error without retaining its message or payload."""

    if not _codex_tool_item_is_error(item):
        return ""
    if item.get("isError") is True or item.get("is_error") is True:
        return "error_flag"
    status = str(item.get("status") or "").strip().casefold()
    if status in {"error", "failed", "failure", "cancelled", "canceled"}:
        return f"status_{status}"
    for key in ("error", "result"):
        value = item.get(key)
        if isinstance(value, Mapping) and value:
            if value.get("isError") is True or value.get("is_error") is True:
                return f"{key}_error_flag"
            return f"{key}_{_failure_text_category(value)}"
        if isinstance(value, str) and value.strip():
            return f"{key}_{_failure_text_category(value)}"
    return ""


def _failure_text_category(value: object) -> str:
    """Map arbitrary failure payloads to a fixed label without retaining text."""

    strings: list[str] = []

    def collect(item: object) -> None:
        if isinstance(item, str):
            strings.append(item.casefold())
        elif isinstance(item, Mapping):
            for key, nested in item.items():
                strings.append(str(key).casefold())
                collect(nested)
        elif isinstance(item, (list, tuple)):
            for nested in item:
                collect(nested)

    collect(value)
    text = " ".join(strings)
    categories = (
        ("rate_limit", ("rate limit", "rate_limit", "too many requests", "429")),
        (
            "authentication",
            ("unauthorized", "authentication", "credential", "401", "403"),
        ),
        ("permission", ("permission", "denied", "sandbox", "not allowed")),
        ("network", ("network", "connection", "dns", "socket", "tls", "proxy")),
        ("timeout", ("timeout", "timed out", "deadline")),
        ("mcp", ("mcp", "tool server", "tools/call")),
        ("session", ("session", "resume", "thread")),
        ("schema", ("schema", "structured output", "json")),
        ("quota", ("quota", "capacity", "overloaded", "unavailable")),
        ("model", ("model", "inference")),
        ("command", ("command", "shell", "exec", "exit code")),
        ("cancelled", ("cancelled", "canceled", "aborted")),
        ("internal", ("internal", "server error", "unexpected")),
    )
    for category, markers in categories:
        if any(marker in text for marker in markers):
            return category
    return "unclassified"


def _is_required_codex_instructions_read(text: str, tokens: list[str]) -> bool:
    """Allow only a read-only access to Codex's injected RTK instructions."""

    if not tokens:
        return False
    if len(tokens) == 3 and (tokens[0], tokens[1]) in _CODEX_READONLY_SHELL_WRAPPERS:
        try:
            inner_tokens = shlex.split(tokens[2])
        except ValueError:
            return False
        return _is_required_codex_instructions_read(tokens[2], inner_tokens)
    if "&&" in tokens:
        # Codex commonly reads the injected instructions and inspects the draft
        # in one invocation. Validate each conjunction member independently.
        if any(
            operator in tokens
            for operator in (";", "||", "|", "&", ">", ">>", "<", "<<")
        ):
            return False
        segments: list[list[str]] = [[]]
        for token in tokens:
            if token == "&&":
                if not segments[-1]:
                    return False
                segments.append([])
            else:
                segments[-1].append(token)
        if not segments[-1]:
            return False
        codex_segments = [
            segment
            for segment in segments
            if any(".codex" in token.casefold() for token in segment)
        ]
        return bool(codex_segments) and all(
            _is_required_codex_instructions_read(shlex.join(segment), segment)
            for segment in codex_segments
        )
    if any(char in text for char in ";&|><`\n\r") or "$(" in text:
        return False
    codex_tokens = [token for token in tokens if ".codex" in token.casefold()]
    if not codex_tokens or any(
        token != _CODEX_REQUIRED_INSTRUCTIONS_PATH for token in codex_tokens
    ):
        return False

    command_index = 0
    command_token = tokens[command_index]
    command = Path(command_token).name.casefold()
    if command_token != command:
        return False
    if command == "rtk":
        command_index += 1
        if command_index < len(tokens) and tokens[command_index] == "proxy":
            command_index += 1
        if command_index >= len(tokens):
            return False
        command_token = tokens[command_index]
        command = Path(command_token).name.casefold()
        if command_token != command:
            return False
    args = tokens[command_index + 1 :]
    if _CODEX_REQUIRED_INSTRUCTIONS_PATH not in args:
        return False
    if command in _CODEX_REQUIRED_INSTRUCTIONS_READ_COMMANDS:
        for arg in args:
            if arg in {_CODEX_REQUIRED_INSTRUCTIONS_PATH, "--"}:
                continue
            if arg.isdigit() or (arg.startswith("+") and arg[1:].isdigit()):
                continue
            if (
                not arg.startswith("-")
                or "/" in arg
                or "\\" in arg
                or "=" in arg
                or ".." in Path(arg).parts
            ):
                return False
        return True
    if (
        command != "sed"
        or len(args) != 3
        or args[0] not in {"-n", "--quiet", "--silent"}
    ):
        return False
    script, path = args[1:]
    if path != _CODEX_REQUIRED_INSTRUCTIONS_PATH or not script.endswith("p"):
        return False
    addresses = script[:-1].split(",")
    return 1 <= len(addresses) <= 2 and all(
        address.isdigit() and bool(address.strip("0")) for address in addresses
    )


def _codex_tool_item_is_error(item: Mapping[str, object]) -> bool:
    if item.get("error") or item.get("isError") is True or item.get("is_error") is True:
        return True
    if str(item.get("status") or "").strip().lower() in {
        "cancelled",
        "error",
        "failed",
    }:
        return True
    result = item.get("result")
    return isinstance(result, Mapping) and (
        result.get("isError") is True or result.get("is_error") is True
    )


def _launch_config_summary(
    *,
    model: str,
    reasoning_effort: str,
    profile: str | None,
    overrides: list[str],
    mcp_env: dict[str, str] | None,
    mcp_runtime_sha256: str | None,
    sandbox: str,
    capability_profile: str,
) -> dict[str, object]:
    """Return readable non-secret launch facts instead of a decorative hash."""

    capability = permissions._site_ai_codex_capability_descriptor(capability_profile)
    return {
        "strict_config": True,
        "approval_policy": "never",
        "mcp_default_tools_approval_mode": "approve",
        "unified_exec": policy.SITE_AI_CODEX_UNIFIED_EXEC,
        "shell_snapshot": policy.SITE_AI_CODEX_SHELL_SNAPSHOT,
        "native_tool_guard": permissions.SITE_AI_CODEX_TOOL_GUARD_PROFILE,
        "native_tool_guard_mode": capability["guard_mode"],
        "native_tool_guard_local_tools": capability["local_tools"],
        "native_tool_guard_mcp_tools": capability["mcp_tools"],
        "native_tool_guard_tool_prefixes": capability["tool_prefixes"],
        "capability_profile": capability_profile,
        "web_search_mode": permissions._site_ai_codex_web_search_mode(
            validation_revision=capability_profile == "bounded_repair"
        ),
        "apps_enabled": False,
        "model": model,
        "reasoning_effort": reasoning_effort,
        "profile": profile,
        "override_keys": sorted(item.split("=", 1)[0].strip() for item in overrides),
        "mcp_env_names": sorted(mcp_env or {}),
        "mcp_runtime_source_sha256": mcp_runtime_sha256,
        "shell_environment_exclude_names": sorted(
            {*((mcp_env or {}).keys()), "PYTHONPATH"}
        ),
        "sandbox": sandbox,
    }


def _codex_turn_metrics(
    *,
    model_audit: dict[str, object],
    prompt: str,
    output_schema: dict[str, Any],
    final: str,
    effective_model: str,
    effective_reasoning_effort: str,
    effective_profile: str | None,
    overrides: list[str],
    effective_mcp_env: dict[str, str] | None,
    sandbox: str,
    effective_timeout: float | None,
    same_session_continuation_limit: int | None,
    same_session_continuation_stop_reason: str,
    protocol_recovery_count: int,
    invalid_envelope_recovery_count: int,
    attempts: list[dict[str, object]],
) -> dict[str, object]:
    aggregate = _aggregate_attempts(attempts)
    prompt_visibility = model_audit.get("model_visible_prompt_audit")
    rollout_visibility = aggregate.get("model_visible_rollout_audit")
    model_visible_leakage_audit = merge_model_visibility_audits(
        prompt_visibility if isinstance(prompt_visibility, dict) else {},
        rollout_visibility if isinstance(rollout_visibility, dict) else {},
    )
    prompt_bytes = prompt.encode("utf-8")
    schema_bytes = json.dumps(
        output_schema,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    final_bytes = final.encode("utf-8")
    return {
        "profile": "aichiver-codex-turn-v3",
        **model_audit,
        "model_invoked": bool(final.strip())
        or _aggregate_shows_model_invocation(aggregate),
        "prompt_chars": len(prompt),
        "prompt_bytes": len(prompt_bytes),
        "output_schema_bytes": len(schema_bytes),
        "final_message_chars": len(final),
        "final_message_bytes": len(final_bytes),
        "launch_config": _launch_config_summary(
            model=effective_model,
            reasoning_effort=effective_reasoning_effort,
            profile=effective_profile,
            overrides=overrides,
            mcp_env=effective_mcp_env,
            mcp_runtime_sha256=(
                str(model_audit["mcp_runtime_source_sha256"])
                if model_audit.get("mcp_runtime_source_sha256") is not None
                else None
            ),
            sandbox=sandbox,
            capability_profile=str(
                model_audit.get("validation_revision_capability_profile") or ""
            ),
        ),
        "strict_config_enabled": True,
        "unified_exec_enabled": policy.SITE_AI_CODEX_UNIFIED_EXEC,
        "shell_snapshot_enabled": policy.SITE_AI_CODEX_SHELL_SNAPSHOT,
        "mcp_tool_transport": "unified_exec",
        "timeout_seconds": effective_timeout,
        "same_session_continuation_limit": same_session_continuation_limit,
        "same_session_continuation_stop_reason": same_session_continuation_stop_reason,
        "same_session_continuation_limit_reached": (
            same_session_continuation_stop_reason == "limit_reached"
        ),
        "protocol_recovery_count": protocol_recovery_count,
        "invalid_envelope_recovery_count": invalid_envelope_recovery_count,
        "model_visible_leakage_audit": model_visible_leakage_audit,
        **aggregate,
        "mcp_startup_retry_limit": model_audit.get("mcp_startup_retry_limit"),
        "attempts": attempts,
    }


def _attempt_metrics(
    kind: str,
    proc: Any,
    started: float,
    *,
    cwd: str | Path,
) -> dict[str, object]:
    stdout = _subprocess_text(proc.stdout)
    stderr = str(proc.stderr or "")
    return {
        "kind": kind,
        "returncode": int(proc.returncode),
        "elapsed_seconds": time.perf_counter() - started,
        "stdout_present": bool(stdout),
        "stdout_bytes": len(stdout.encode("utf-8")),
        **_stderr_telemetry(stderr),
        **parse_codex_jsonl_telemetry(stdout, reference_root=cwd),
    }


def _timeout_attempt_metrics(
    kind: str,
    exc: subprocess.TimeoutExpired,
    started: float,
    *,
    cwd: str | Path,
) -> dict[str, object]:
    stdout = _subprocess_text(exc.stdout if exc.stdout is not None else exc.output)
    stderr = _subprocess_text(exc.stderr)
    return {
        "kind": kind,
        "returncode": None,
        "timed_out": True,
        "elapsed_seconds": time.perf_counter() - started,
        **_stderr_telemetry(stderr),
        **parse_codex_jsonl_telemetry(stdout, reference_root=cwd),
    }


def _subprocess_text(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value or "")


def _codex_session_store_snapshot(
    codex_home: object,
) -> tuple[tuple[object, ...], ...] | None:
    """Capture value-free rollout file identities without reading their content."""

    raw_home = str(codex_home or "").strip()
    if not raw_home:
        return None
    home = Path(raw_home).expanduser()
    if not home.is_absolute() or home.is_symlink():
        return None
    sessions = home / "sessions"

    def directory_record(
        relative: str,
        identity: os.stat_result,
    ) -> tuple[object, ...]:
        return (
            relative,
            identity.st_dev,
            identity.st_ino,
            identity.st_mode,
            identity.st_mtime_ns,
            identity.st_ctime_ns,
        )

    records: list[tuple[object, ...]] = []
    try:
        root_stat = sessions.lstat()
    except FileNotFoundError:
        return None
    except OSError:
        return None
    if stat.S_ISLNK(root_stat.st_mode) or not stat.S_ISDIR(root_stat.st_mode):
        return None

    records.append(directory_record("sessions", root_stat))
    pending: list[tuple[Path, tuple[str, ...]]] = [(sessions, ())]
    entry_count = 0
    try:
        while pending:
            directory, prefix = pending.pop()
            with os.scandir(directory) as iterator:
                entries = sorted(iterator, key=lambda item: item.name)
            for entry in entries:
                entry_count += 1
                if entry_count > 20_000:
                    return None
                identity = entry.stat(follow_symlinks=False)
                parts = (*prefix, entry.name)
                if stat.S_ISLNK(identity.st_mode):
                    return None
                if stat.S_ISDIR(identity.st_mode):
                    records.append(
                        directory_record("sessions/" + "/".join(parts), identity)
                    )
                    pending.append((Path(entry.path), parts))
                    continue
                if not stat.S_ISREG(identity.st_mode):
                    return None
                relative = "sessions/" + "/".join(parts)
                records.append(
                    (
                        relative,
                        identity.st_dev,
                        identity.st_ino,
                        identity.st_mode,
                        identity.st_size,
                        identity.st_mtime_ns,
                        identity.st_ctime_ns,
                    )
                )
    except (OSError, ValueError):
        return None
    return tuple(sorted(records))


_CODEX_USAGE_COMPONENTS = (
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
)


def _cumulative_usage_delta(
    latest: Mapping[str, object],
    baseline: Mapping[str, object],
) -> dict[str, int] | None:
    delta: dict[str, int] = {}
    for key in _CODEX_USAGE_COMPONENTS:
        latest_value = latest.get(key, 0)
        baseline_value = baseline.get(key, 0)
        if (
            isinstance(latest_value, bool)
            or not isinstance(latest_value, int)
            or latest_value < 0
            or isinstance(baseline_value, bool)
            or not isinstance(baseline_value, int)
            or baseline_value < 0
            or latest_value < baseline_value
        ):
            return None
        delta[key] = latest_value - baseline_value
    delta["total_tokens"] = delta["input_tokens"] + delta["output_tokens"]
    return delta


def _stderr_telemetry(stderr: str) -> dict[str, object]:
    """Keep only bounded, category-level stderr diagnostics."""
    text = str(stderr or "")
    lowered = text.casefold()
    categories = (
        ("unknown_config", "unknown configuration field"),
        ("permission", "permission"),
        ("network", "network"),
        ("mcp", "mcp"),
        ("model", "model"),
        ("session", "session"),
        ("schema", "schema"),
        ("timeout", "timeout"),
    )
    return {
        "stderr_present": bool(text.strip()),
        "stderr_line_count": min(100, len(text.splitlines())),
        "stderr_category_counts": {
            name: 1 for name, marker in categories if marker in lowered
        },
        "stderr_diagnostic_codes": _stderr_diagnostic_codes(lowered),
    }


def _retryable_required_mcp_startup_failure(
    attempt: Mapping[str, object],
    *,
    session_id: str | None,
    final: str,
) -> bool:
    """Recognize only a value-free, pre-model required-MCP startup failure."""

    if session_id or str(final or "").strip():
        return False
    stdout_bytes = attempt.get("stdout_bytes")
    if (
        attempt.get("stdout_present") is not False
        or isinstance(stdout_bytes, bool)
        or not isinstance(stdout_bytes, int)
        or stdout_bytes != 0
    ):
        return False
    if (
        attempt.get("codex_session_store_scan_complete") is not True
        or attempt.get("codex_session_store_changed") is not False
    ):
        return False
    if attempt.get("returncode") in (None, 0) or attempt.get("timed_out") is True:
        return False
    if any(
        int(attempt.get(name) or 0) != 0
        for name in (
            "event_count",
            "tool_call_count",
            "completed_item_count",
            "filesystem_boundary_violation_count",
        )
    ):
        return False
    usage = attempt.get("usage")
    if isinstance(usage, Mapping) and any(
        isinstance(value, int) and not isinstance(value, bool) and value != 0
        for value in usage.values()
    ):
        return False
    raw_categories = attempt.get("stderr_category_counts")
    if (
        not isinstance(raw_categories, Mapping)
        or "mcp" not in raw_categories
        or not set(raw_categories).issubset({"mcp", "session"})
    ):
        return False
    if any(value != 1 for value in raw_categories.values()):
        return False
    raw_codes = attempt.get("stderr_diagnostic_codes")
    if not isinstance(raw_codes, list):
        return False
    codes = {str(code) for code in raw_codes if isinstance(code, str)}
    return bool(
        "required_mcp_unavailable" in codes
        and codes <= {"required_mcp_unavailable", "mcp_startup_failure"}
    )


def _stderr_diagnostic_codes(lowered_stderr: str) -> list[str]:
    """Classify startup failures without retaining provider stderr values."""

    signatures = (
        ("mcp_startup_failure", ("mcp", "failed to start")),
        ("required_mcp_unavailable", ("required mcp", "failed")),
        ("mcp_transport_closed", ("mcp", "transport closed")),
        ("permission_denied", ("permission denied",)),
        ("operation_not_permitted", ("operation not permitted",)),
        ("connection_refused", ("connection refused",)),
        ("endpoint_not_found", ("no such file or directory",)),
    )
    codes = [
        code
        for code, markers in signatures
        if all(marker in lowered_stderr for marker in markers)
    ]
    if "no module named" in lowered_stderr or "cannot import name" in lowered_stderr:
        codes.append("python_import_failure")
    return codes


def _aggregate_attempts(attempts: list[dict[str, object]]) -> dict[str, object]:
    usage: Counter[str] = Counter()
    event_types: Counter[str] = Counter()
    completed_item_types: Counter[str] = Counter()
    completed_error_categories: Counter[str] = Counter()
    tools: Counter[str] = Counter()
    tool_errors: Counter[str] = Counter()
    command_shapes: Counter[str] = Counter()
    command_error_kinds: Counter[str] = Counter()
    failure_event_kinds: Counter[str] = Counter()
    stderr_categories: Counter[str] = Counter()
    stderr_diagnostic_codes: Counter[str] = Counter()
    stderr_present_count = 0
    stderr_line_count = 0
    boundary_reasons: Counter[str] = Counter()
    session_identity_mismatch_count = 0
    codex_session_store_change_count = 0
    codex_session_store_scan_failure_count = 0
    simulated_tool_call_message_count = 0
    event_count = 0
    tool_call_count = 0
    boundary_violation_count = 0
    elapsed = 0.0
    incremental_usage_by_session: dict[int, Counter[str]] = {}
    cumulative_usage_by_session: dict[int, dict[str, int]] = {}
    visibility_audits: list[dict[str, object]] = []
    usage_accounting_complete = True
    for attempt in attempts:
        elapsed += float(attempt.get("elapsed_seconds") or 0.0)
        event_count += int(attempt.get("event_count") or 0)
        tool_call_count += int(attempt.get("tool_call_count") or 0)
        stderr_present_count += int(bool(attempt.get("stderr_present")))
        stderr_line_count += min(100, int(attempt.get("stderr_line_count") or 0))
        boundary_violation_count += int(
            attempt.get("filesystem_boundary_violation_count") or 0
        )
        session_identity_mismatch_count += int(
            bool(attempt.get("session_identity_mismatch"))
        )
        codex_session_store_change_count += int(
            attempt.get("codex_session_store_changed") is True
        )
        codex_session_store_scan_failure_count += int(
            attempt.get("codex_session_store_scan_complete") is not True
        )
        simulated_tool_call_message_count += int(
            attempt.get("simulated_tool_call_message_count") or 0
        )
        raw_visibility = attempt.get("model_visible_leakage_audit")
        if isinstance(raw_visibility, dict):
            visibility_audits.append(raw_visibility)
        if attempt.get("usage_accounting_complete") is False:
            usage_accounting_complete = False
        raw_usage = attempt.get("usage")
        if isinstance(raw_usage, dict):
            raw_group = attempt.get("_usage_session_group")
            usage_group = (
                raw_group
                if isinstance(raw_group, int)
                and not isinstance(raw_group, bool)
                and raw_group > 0
                else None
            )
            if attempt.get("usage_scope") == "session_cumulative" and usage_group:
                cumulative_usage_by_session[usage_group] = {
                    str(key): value
                    for key, value in raw_usage.items()
                    if key != "total_tokens" and isinstance(value, int)
                }
            else:
                target_usage = (
                    incremental_usage_by_session.setdefault(usage_group, Counter())
                    if usage_group is not None
                    else usage
                )
                for key, value in raw_usage.items():
                    if key != "total_tokens" and isinstance(value, int):
                        target_usage[key] += value
        raw_diagnostic_codes = attempt.get("stderr_diagnostic_codes")
        if isinstance(raw_diagnostic_codes, list):
            for code in raw_diagnostic_codes:
                if isinstance(code, str) and code:
                    stderr_diagnostic_codes[code] += 1
        for field, counter in (
            ("event_type_counts", event_types),
            ("completed_item_type_counts", completed_item_types),
            ("completed_error_category_counts", completed_error_categories),
            ("tool_name_counts", tools),
            ("tool_error_name_counts", tool_errors),
            ("command_shape_counts", command_shapes),
            ("command_error_kind_counts", command_error_kinds),
            ("failure_event_kind_counts", failure_event_kinds),
            ("stderr_category_counts", stderr_categories),
            ("filesystem_boundary_violation_reasons", boundary_reasons),
        ):
            raw_counts = attempt.get(field)
            if isinstance(raw_counts, dict):
                for key, value in raw_counts.items():
                    if isinstance(value, int):
                        counter[str(key)] += value
    for usage_group in (
        incremental_usage_by_session.keys() | cumulative_usage_by_session.keys()
    ):
        usage.update(
            cumulative_usage_by_session.get(usage_group)
            or incremental_usage_by_session[usage_group]
        )
    input_tokens = int(usage["input_tokens"])
    cached_tokens = int(usage["cached_input_tokens"])
    return {
        "attempt_count": len(attempts),
        "mcp_startup_retry_limit": policy.SITE_AI_CODEX_MCP_STARTUP_RETRY_LIMIT,
        "mcp_startup_retry_count": sum(
            item.get("kind") == "mcp_startup_retry" for item in attempts
        ),
        "resume_attempted": any(
            item.get("kind") in {"resume", "incomplete_resume"} for item in attempts
        ),
        "same_session_continuation_count": sum(
            item.get("kind") == "incomplete_resume" for item in attempts
        ),
        "elapsed_seconds": elapsed,
        "event_count": event_count,
        "event_type_counts": dict(sorted(event_types.items())),
        "completed_item_count": sum(completed_item_types.values()),
        "completed_item_type_counts": dict(sorted(completed_item_types.items())),
        "completed_error_category_counts": dict(
            sorted(completed_error_categories.items())
        ),
        "completed_agent_message_item_count": int(
            completed_item_types["agent_message"]
        ),
        "tool_call_count": tool_call_count,
        "tool_name_counts": dict(sorted(tools.items())),
        "tool_error_name_counts": dict(sorted(tool_errors.items())),
        "command_shape_counts": dict(sorted(command_shapes.items())),
        "command_error_kind_counts": dict(sorted(command_error_kinds.items())),
        "failure_event_kind_counts": dict(sorted(failure_event_kinds.items())),
        "stderr_present_attempt_count": stderr_present_count,
        "stderr_line_count": min(200, stderr_line_count),
        "stderr_category_counts": dict(sorted(stderr_categories.items())),
        "stderr_diagnostic_code_counts": dict(sorted(stderr_diagnostic_codes.items())),
        "filesystem_boundary_violation_count": boundary_violation_count,
        "filesystem_boundary_violation_reasons": dict(sorted(boundary_reasons.items())),
        "session_identity_mismatch_count": session_identity_mismatch_count,
        "codex_session_store_change_count": codex_session_store_change_count,
        "codex_session_store_scan_failure_count": (
            codex_session_store_scan_failure_count
        ),
        "simulated_tool_call_message_count": simulated_tool_call_message_count,
        "model_visible_rollout_audit": merge_model_visibility_audits(
            *visibility_audits
        ),
        "usage_accounting_complete": usage_accounting_complete,
        "usage": {
            **{key: int(usage[key]) for key in sorted(usage)},
            "uncached_input_tokens": max(0, input_tokens - cached_tokens),
            "total_tokens": input_tokens + int(usage["output_tokens"]),
        },
    }


def _aggregate_shows_model_invocation(aggregate: dict[str, object]) -> bool:
    if int(aggregate.get("codex_session_store_change_count") or 0) > 0:
        return True
    usage = aggregate.get("usage")
    if isinstance(usage, dict) and (
        int(usage.get("input_tokens") or 0) > 0
        or int(usage.get("output_tokens") or 0) > 0
    ):
        return True
    event_types = aggregate.get("event_type_counts")
    return isinstance(event_types, dict) and (
        int(event_types.get("turn.started") or 0) > 0
        or int(event_types.get("turn.completed") or 0) > 0
    )
