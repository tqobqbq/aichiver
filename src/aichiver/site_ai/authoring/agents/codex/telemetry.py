"""Bounded, value-free telemetry for the direct Codex transport."""

from __future__ import annotations

import json
import time
from collections import Counter
from collections.abc import Mapping
from typing import Any


_TOKEN_KEYS = (
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
)
_EVENT_TYPES = frozenset(
    {
        "error",
        "event_msg",
        "item.completed",
        "item.started",
        "item.updated",
        "thread.started",
        "turn.completed",
        "turn.failed",
        "turn.started",
    }
)
_TOOL_NAMES = frozenset(
    {
        "apply_patch",
        "command_execution",
        "exec_command",
        "file_change",
        "update_plan",
        "view_image",
        "web_search",
        "write_stdin",
    }
)


def codex_item_type_is_tool(item_type: str) -> bool:
    """Return whether one Codex output item represents a tool call."""

    return "tool" in item_type or item_type in {
        "command_execution",
        "file_change",
        "web_search",
    }


def parse_codex_jsonl_telemetry(stdout: str) -> dict[str, object]:
    """Count protocol shapes without retaining prompts, arguments, or output."""

    events: Counter[str] = Counter()
    tools: Counter[str] = Counter()
    tool_errors: Counter[str] = Counter()
    incremental_usage: Counter[str] = Counter()
    cumulative_usage: dict[str, int] | None = None
    completed_ids: set[str] = set()
    event_count = 0

    for line in str(stdout or "").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, Mapping):
            continue
        event_count += 1
        event_type = _closed_name(event.get("type"), _EVENT_TYPES)
        events[event_type] += 1
        _add_usage(incremental_usage, event.get("usage"))
        observed_cumulative = _cumulative_usage(event)
        if observed_cumulative is not None:
            cumulative_usage = observed_cumulative

        item = event.get("item")
        if event_type != "item.completed" or not isinstance(item, Mapping):
            continue
        item_id = item.get("id")
        if isinstance(item_id, str) and item_id:
            if item_id in completed_ids:
                continue
            completed_ids.add(item_id)
        item_type = str(item.get("type") or "")
        if not codex_item_type_is_tool(item_type):
            continue
        name = _closed_name(
            item.get("tool") or item.get("name") or item_type,
            _TOOL_NAMES,
        )
        tools[name] += 1
        if _tool_failed(item):
            tool_errors[name] += 1

    usage = cumulative_usage or dict(incremental_usage)
    usage_payload = {key: int(usage.get(key, 0)) for key in _TOKEN_KEYS}
    usage_payload["total_tokens"] = (
        usage_payload["input_tokens"] + usage_payload["output_tokens"]
    )
    return {
        "event_count": event_count,
        "event_type_counts": dict(sorted(events.items())),
        "tool_call_count": sum(tools.values()),
        "tool_name_counts": dict(sorted(tools.items())),
        "tool_error_name_counts": dict(sorted(tool_errors.items())),
        "usage": usage_payload,
        "usage_scope": (
            "session_cumulative" if cumulative_usage is not None else "stream_incremental"
        ),
    }


def session_id_from_events(stdout: str) -> str | None:
    """Return the first opaque session identity emitted by Codex."""

    for line in str(stdout or "").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, Mapping):
            continue
        for key in ("session_id", "thread_id", "conversation_id"):
            value = event.get(key)
            if isinstance(value, str) and value:
                return value
    return None


def _attempt_metrics(kind: str, proc: Any, started: float) -> dict[str, object]:
    stdout = _subprocess_text(proc.stdout)
    stderr = _subprocess_text(proc.stderr)
    return {
        "kind": kind,
        "returncode": int(proc.returncode),
        "elapsed_seconds": time.perf_counter() - started,
        "stdout_present": bool(stdout),
        "stdout_bytes": len(stdout.encode("utf-8")),
        **_stderr_telemetry(stderr),
        **parse_codex_jsonl_telemetry(stdout),
    }


def _stderr_telemetry(stderr: str) -> dict[str, object]:
    text = str(stderr or "")
    lowered = text.casefold()
    markers = {
        "permission": "permission",
        "network": "network",
        "model": "model",
        "session": "session",
        "schema": "schema",
        "timeout": "timeout",
    }
    return {
        "stderr_present": bool(text.strip()),
        "stderr_line_count": min(100, len(text.splitlines())),
        "stderr_category_counts": {
            name: 1 for name, marker in markers.items() if marker in lowered
        },
    }


def _closed_name(value: object, allowed: frozenset[str]) -> str:
    return value if type(value) is str and value in allowed else "unknown"


def _add_usage(target: Counter[str], value: object) -> None:
    if not isinstance(value, Mapping):
        return
    for key in _TOKEN_KEYS:
        count = value.get(key)
        if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
            target[key] += count


def _cumulative_usage(event: Mapping[str, object]) -> dict[str, int] | None:
    if event.get("type") != "event_msg":
        return None
    payload = event.get("payload")
    if not isinstance(payload, Mapping) or payload.get("type") != "token_count":
        return None
    info = payload.get("info")
    total = info.get("total_token_usage") if isinstance(info, Mapping) else None
    if not isinstance(total, Mapping):
        return None
    parsed = {
        key: count
        for key in _TOKEN_KEYS
        if isinstance((count := total.get(key)), int)
        and not isinstance(count, bool)
        and count >= 0
    }
    return parsed or None


def _tool_failed(item: Mapping[str, object]) -> bool:
    status = str(item.get("status") or "").casefold()
    return bool(item.get("error")) or status in {"error", "failed", "failure"}


def _subprocess_text(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value or "")


__all__ = [
    "codex_item_type_is_tool",
    "parse_codex_jsonl_telemetry",
    "session_id_from_events",
]
