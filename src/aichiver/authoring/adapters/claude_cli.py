"""Claude Code command construction and JSONL protocol interpretation."""

from __future__ import annotations

import json
import time
from collections import Counter
from collections.abc import Mapping

from aichiver.authoring.adapters.cli import json_events, run_cli
from aichiver.authoring.llm import AdapterContext, LLMRequest, LLMResult, TurnMetrics


_FAILURE_MARKERS = (
    ("model_unavailable", ("model_not_found", "issue with the selected model")),
    (
        "usage_limit",
        (
            "usage limit",
            "credit balance",
            "billing_error",
            "quota exceeded",
            "insufficient quota",
            "hit your limit",
        ),
    ),
    ("rate_limit", ("rate limit", "rate_limit", "too many requests")),
    (
        "authentication",
        (
            "authentication",
            "invalid api key",
            "unauthorized",
            "not logged in",
            "oauth_org_not_allowed",
            "login required",
        ),
    ),
    (
        "provider_unavailable",
        (
            "overloaded",
            "server_error",
            "service unavailable",
            "temporarily unavailable",
            "api_error",
            "connection error",
        ),
    ),
)


class ClaudeCLIAdapter:
    """Run ``claude1 -p`` with native auth/tools and explicit authoring inputs."""

    def __init__(self, context: AdapterContext) -> None:
        self.context = context

    def run(self, request: LLMRequest) -> LLMResult:
        started = time.monotonic()
        return run_cli(
            request,
            self.context,
            claude_argv(request),
            read_value=_value,
            measure=lambda stdout, timed_out, failure: _metrics(
                stdout,
                request,
                started,
                timed_out=timed_out,
                failure=failure,
            ),
            session_id=_session_id,
        )

    def close(self) -> None:
        """Every invocation has already reaped its process tree."""


def claude_argv(request: LLMRequest) -> list[str]:
    # The prompt is stdin data, never part of a shell command or argv.
    return [
        "claude1",
        "--print",
        "--verbose",
        "--output-format",
        "stream-json",
        "--safe-mode",
        "--settings",
        '{"ultracode":false}',
        "--model",
        request.config.model,
        "--effort",
        request.config.effort,
        "--json-schema",
        json.dumps(dict(request.schema), ensure_ascii=False, allow_nan=False),
        *(("--resume", request.continuation) if request.continuation else ()),
    ]


def _session_id(event: Mapping[str, object]) -> str | None:
    if event.get("type") != "system" or event.get("subtype") != "init":
        return None
    identity = event.get("session_id")
    return identity if isinstance(identity, str) and identity else None


def _value(stdout: str) -> object:
    result = next((event for event in reversed(json_events(stdout)) if event.get("type") == "result"), None)
    if result is None or result.get("subtype") != "success" or result.get("is_error") is not False:
        raise ValueError("Claude did not complete the turn successfully")
    # `result` is display text; only structured_output satisfies our contract.
    return result.get("structured_output")


def _usage(value: object) -> Counter[str]:
    if not isinstance(value, dict):
        return Counter()
    return Counter({key: item for key, item in value.items() if type(item) is int and item >= 0})


def _metrics(
    stdout: object,
    request: LLMRequest,
    started: float,
    *,
    timed_out: bool,
    failure: str | None,
) -> TurnMetrics:
    # Result.usage is per-turn main-loop usage. modelUsage/total_cost_usd are
    # session totals on resume and must not be counted again for this turn.
    messages: dict[str, Counter[str]] = {}
    tools: dict[str, str] = {}
    errors = [failure] if failure else []
    result = None
    subagents = False
    for event in json_events(stdout):
        kind = event.get("type")
        if kind == "result":
            result = event
        if kind == "system" and event.get("subtype") == "api_retry":
            errors.append(str(event.get("error", "")))
        if kind != "assistant":
            continue
        if event.get("error"):
            errors.append(str(event["error"]))
        message = event.get("message")
        if not isinstance(message, dict):
            continue
        identity = message.get("id")
        child = event.get("parent_tool_use_id") is not None
        subagents = subagents or child
        if (
            isinstance(identity, str) and not child
            and not event.get("isApiErrorMessage") and not event.get("is_api_error_message")
            and message.get("model") != "<synthetic>"
        ):
            # Parallel tool blocks can repeat the same API message's usage.
            messages[identity] = _usage(message.get("usage"))
        for block in message.get("content", ()):
            if isinstance(block, dict) and block.get("type") == "tool_use":
                tool_id, name = block.get("id"), block.get("name")
                if isinstance(tool_id, str) and isinstance(name, str):
                    tools[tool_id] = name
                    subagents = subagents or name in {"Agent", "Task"}

    usage: Counter[str] = Counter()
    for measured in messages.values():
        usage.update(measured)
    # Assistant output counts are placeholders from message_start, not the
    # final response length. Without a terminal counter report input only.
    usage["output_tokens"] = 0
    terminal_usage = _usage(result.get("usage")) if result is not None else Counter()
    complete = bool(terminal_usage) and any(terminal_usage.values()) and not timed_out
    # A crash can emit zeroed counters despite earlier successful API calls.
    if complete and any(terminal_usage.values()):
        usage = terminal_usage
    elif messages:
        complete = False
    if result is not None and (result.get("is_error") or result.get("subtype") != "success"):
        errors.append(json.dumps(result.get("errors", []), ensure_ascii=False))
    elif result is not None and result.get("subtype") == "success" and result.get("is_error") is False:
        # Recovered API retries are not a failed turn.
        errors = [failure] if failure else []
    failed = (
        failure is not None
        or result is not None
        and (result.get("is_error") is not False or result.get("subtype") != "success")
    )
    text = "\n".join(errors).casefold() if failed else ""
    counts = Counter(tools.values())
    return TurnMetrics(
        adapter="claude",
        model=request.config.model,
        effort=request.config.effort,
        elapsed_seconds=time.monotonic() - started,
        input_tokens=usage["input_tokens"]
        + usage["cache_creation_input_tokens"]
        + usage["cache_read_input_tokens"],
        cached_input_tokens=usage["cache_read_input_tokens"],
        output_tokens=usage["output_tokens"],
        reasoning_output_tokens=(
            _usage(result.get("usage", {}).get("output_tokens_details"))["thinking_tokens"]
            if result is not None and isinstance(result.get("usage"), dict) else 0
        ),
        tool_call_count=sum(counts.values()),
        tool_name_counts=dict(counts),
        model_invoked=bool(messages) or bool(result and result.get("duration_api_ms", 0)),
        timed_out=timed_out,
        failure_category=next(
            (name for name, markers in _FAILURE_MARKERS if any(marker in text for marker in markers)), None
        ),
        usage_status="complete"
        if complete and not subagents
        else "partial"
        if messages or any(terminal_usage.values())
        else "unavailable",
    )
