"""Claude Code command construction and JSONL protocol interpretation."""

from __future__ import annotations

import json
import time
from collections import Counter
from collections.abc import Mapping

from aichiver.authoring.adapters.cli import run_cli
from aichiver.authoring.llm import AdapterContext, LLMRequest, LLMResult, TurnMetrics


_FAILURE_MARKERS = (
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
        events = _ClaudeEvents(request)
        return run_cli(
            request,
            self.context,
            claude_argv(request),
            consume=events.consume,
            read_value=events.value,
            measure=events.metrics,
            session_id=_session_id,
        )


def claude_argv(request: LLMRequest) -> list[str]:
    # The prompt is stdin data, never part of a shell command or argv.
    return [
        request.config.executable,
        *request.config.extra_args,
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
        *(("--resume", request.fork_from, "--fork-session") if request.fork_from else
          ("--resume", request.continuation) if request.continuation else ()),
    ]


def _session_id(event: Mapping[str, object]) -> str | None:
    if event.get("type") != "system" or event.get("subtype") != "init":
        return None
    identity = event.get("session_id")
    return identity if isinstance(identity, str) and identity else None


def _usage(value: object) -> Counter[str]:
    if not isinstance(value, dict):
        return Counter()
    return Counter({key: item for key, item in value.items() if type(item) is int and item >= 0})


class _ClaudeEvents:
    """Keep usage by message/tool ID and the final structured result."""

    def __init__(self, request: LLMRequest) -> None:
        self.request = request
        self.started = time.monotonic()
        self.messages: dict[str, Counter[str]] = {}
        self.tools: dict[str, str] = {}
        self.failures: set[str] = set()
        self.result_failures: set[str] = set()
        self.result: dict[str, object] | None = None
        self.subagents = False

    def consume(self, event: Mapping[str, object]) -> None:
        kind = event.get("type")
        if kind == "result":
            self.result = {name: event.get(name) for name in (
                "subtype", "is_error", "duration_api_ms", "structured_output", "usage",
            )}
            self.result_failures = _failure_categories(json.dumps(event.get("errors", []), ensure_ascii=False))
        if kind == "system" and event.get("subtype") == "api_retry":
            self.failures.update(_failure_categories(str(event.get("error", ""))))
        if kind != "assistant":
            return
        if event.get("error"):
            self.failures.update(_failure_categories(str(event["error"])))
        message = event.get("message")
        if not isinstance(message, dict):
            return
        identity = message.get("id")
        child = event.get("parent_tool_use_id") is not None
        self.subagents = self.subagents or child
        if (
            isinstance(identity, str) and not child
            and not event.get("isApiErrorMessage") and not event.get("is_api_error_message")
            and message.get("model") != "<synthetic>"
        ):
            # Parallel tool blocks can repeat the same API message's usage.
            self.messages[identity] = _usage(message.get("usage"))
        for block in message.get("content", ()):
            if isinstance(block, dict) and block.get("type") == "tool_use":
                tool_id, name = block.get("id"), block.get("name")
                if isinstance(tool_id, str) and isinstance(name, str):
                    self.tools[tool_id] = name
                    self.subagents = self.subagents or name in {"Agent", "Task"}

    def value(self) -> object:
        result = self.result
        if result is None or result["subtype"] != "success" or result["is_error"] is not False:
            raise ValueError("Claude did not complete the turn successfully")
        return result["structured_output"]

    def metrics(self, timed_out: bool, failure: str | None) -> TurnMetrics:
        result = self.result
        usage: Counter[str] = Counter()
        for measured in self.messages.values():
            usage.update(measured)
        # Assistant output counts are message_start placeholders. Only the
        # per-turn terminal usage owns completed output, never session totals.
        usage["output_tokens"] = 0
        terminal_usage = _usage(result["usage"]) if result is not None else Counter()
        complete = any(terminal_usage.values()) and not timed_out
        if complete:
            usage = terminal_usage
        categories = _failure_categories(failure or "")
        if result is not None and (result["is_error"] is not False or result["subtype"] != "success"):
            categories.update(self.failures)
            if result["is_error"] or result["subtype"] != "success":
                categories.update(self.result_failures)
        elif result is None and failure is not None:
            categories.update(self.failures)
        # A successful terminal clears recovered provider retries.
        counts = Counter(self.tools.values())
        return TurnMetrics(
            adapter="claude", model=self.request.config.model, effort=self.request.config.effort,
            elapsed_seconds=time.monotonic() - self.started,
            input_tokens=usage["input_tokens"] + usage["cache_creation_input_tokens"] + usage["cache_read_input_tokens"],
            cached_input_tokens=usage["cache_read_input_tokens"], output_tokens=usage["output_tokens"],
            reasoning_output_tokens=(
                _usage(result["usage"].get("output_tokens_details"))["thinking_tokens"]
                if result is not None and isinstance(result["usage"], dict) else 0
            ),
            tool_call_count=sum(counts.values()), tool_name_counts=dict(counts),
            model_invoked=bool(self.messages) or bool(result and result["duration_api_ms"]),
            timed_out=timed_out,
            failure_category=next((name for name, _ in _FAILURE_MARKERS if name in categories), None),
            usage_status="complete" if complete and not self.subagents
            else "partial" if self.messages or any(terminal_usage.values()) else "unavailable",
        )


def _failure_categories(text: str) -> set[str]:
    lowered = text.casefold()
    return {name for name, markers in _FAILURE_MARKERS if any(marker in lowered for marker in markers)}
