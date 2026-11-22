"""Codex command construction, session recovery and usage interpretation."""

from __future__ import annotations

import json
import os
import tempfile
import time
from collections import Counter
from collections.abc import Iterator, Mapping
from pathlib import Path

from aichiver.authoring.adapters.cli import run_cli
from aichiver.authoring.llm import (
    AdapterContext,
    LLMRequest,
    LLMResult,
    TurnMetrics,
)
from aichiver.strict_json import strict_json_loads

# Codex loads its provider proxy from ~/.codex/.env and passes it to the model
# shell; shell commands start direct and pick authoring proxy routes explicitly.
_DIRECT_SHELL = 'shell_environment_policy.exclude=["*_PROXY"]'
_FAILURE_MARKERS = (
    ("invalid_schema", ("invalid_json_schema", "invalid schema for response_format")),
    ("invalid_encrypted_content", ("invalid_encrypted_content",)),
    ("authentication", ("authentication failed", "invalid api key", "unauthorized", "login required")),
    ("model_unavailable", ("model_not_found", "model not found", "model does not exist", "model is not available", "unsupported model")),
    ("usage_limit", ("usage limit", "purchase more credits", "quota exceeded", "insufficient quota")),
    ("rate_limit", ("rate limit", "too many requests", "rate_limit_exceeded")),
    ("provider_unavailable", ("service unavailable", "temporarily unavailable", "provider unavailable",
                              "overloaded", "model is at capacity", "connection error", "connection reset",
                              "error sending request", "upstream request timeout")),
)


class CodexCLIAdapter:
    """Use the installed Codex ``exec`` for every turn."""

    def __init__(self, context: AdapterContext) -> None:
        self.context = context

    def run(self, request: LLMRequest) -> LLMResult:
        return self._attempt(request)

    def _attempt(self, request: LLMRequest) -> LLMResult:
        started = time.monotonic()
        environment = {**os.environ, **self.context.environment}
        source_session = request.continuation
        rollouts = _rollout_paths(environment, source_session)
        usage_before = _rollout_usage(rollouts) if source_session else {}
        events = _CodexEvents(request, started)

        def measure(timed_out: bool, failure: str | None) -> TurnMetrics:
            session = events.session or request.continuation
            paths = rollouts if rollouts and session == request.continuation else _rollout_paths(environment, session)
            usage_after = _rollout_usage(paths)
            partial_usage = None
            if usage_before is not None and usage_after is not None:
                partial_usage = {
                    key: max(0, value - usage_before.get(key, 0))
                    for key, value in usage_after.items()
                }
            metrics = events.metrics(timed_out, failure, partial_usage)
            if self.context.on_event is not None:
                self.context.on_event({
                    "event": "llm_usage", "session_id": session,
                    "raw_completion_usage": dict(events.usage) if events.completed_usage else None,
                    "rollout_usage": usage_after, "baseline_usage": usage_before,
                    "normalization": "turn_delta",
                    "metrics": metrics.as_dict(),
                })
            return metrics

        with tempfile.TemporaryDirectory(prefix="aichiver-codex-") as raw:
            schema, final = Path(raw) / "schema.json", Path(raw) / "final.json"
            schema.write_text(json.dumps(dict(request.schema)), encoding="utf-8")
            return run_cli(
                request, self.context,
                codex_argv(
                    model=request.config.model, effort=request.config.effort,
                    schema=schema, final=final, session=request.continuation,
                    command=request.config.executable, extra_args=request.config.extra_args,
                ),
                consume=events.consume,
                read_value=lambda: strict_json_loads(final.read_text(encoding="utf-8")),
                read_raw=lambda: final.read_text(encoding="utf-8"),
                measure=measure,
                session_id=_session_id,
            )


def _session_id(event: Mapping[str, object]) -> str | None:
    identity = event.get("thread_id")
    return identity if event.get("type") == "thread.started" and isinstance(identity, str) and identity else None


def codex_argv(
    *, model: str, effort: str, schema: Path, final: Path, session: str | None,
    command: str = "codex", extra_args: tuple[str, ...] = (),
) -> list[str]:
    """Build the one command line a turn runs."""

    return [
        command,
        "exec",
        *(("resume",) if session else ()),
        *extra_args,
        "--json",
        "--skip-git-repo-check",
        "--output-schema",
        str(schema),
        "--output-last-message",
        str(final),
        "--model",
        model,
        "--config",
        f'model_reasoning_effort="{effort}"',
        "--config",
        _DIRECT_SHELL,
        *((session,) if session else ()),
        "-",
    ]


class _CodexEvents:
    """Retain counters and failure categories, never command or message output."""

    def __init__(self, request: LLMRequest, started: float) -> None:
        self.request = request
        self.started = started
        self.session: str | None = None
        self.usage: Counter[str] = Counter()
        self.tools: Counter[str] = Counter()
        self.failures: set[str] = set()
        self.invoked = False
        self.completed_usage = False

    def consume(self, event: Mapping[str, object]) -> None:
        if self.session is None:
            self.session = _session_id(event)
        kind = event.get("type")
        self.invoked = self.invoked or kind in {"turn.started", "turn.completed", "turn.failed"}
        if kind == "turn.completed" and isinstance(event.get("usage"), dict):
            self.completed_usage = True
            self.usage = Counter({
                key: value
                for key, value in event["usage"].items()
                if type(value) is int and value >= 0
            })
        item = event.get("item")
        if kind == "item.completed" and isinstance(item, dict):
            item_type = str(item.get("type") or "")
            if "tool" in item_type or item_type in {"command_execution", "file_change", "web_search"}:
                self.tools[item_type] += 1
        if kind in {"error", "turn.failed"}:
            text = json.dumps(event, ensure_ascii=False).casefold()
            self.failures.update(
                name for name, markers in _FAILURE_MARKERS if any(marker in text for marker in markers)
            )

    def metrics(
        self, timed_out: bool, failure: str | None, partial_usage: Mapping[str, int] | None,
    ) -> TurnMetrics:
        usage = self.usage if partial_usage is None else Counter(partial_usage)
        usage_status = "complete" if self.completed_usage else "partial" if partial_usage is not None else "unavailable"
        text = (failure or "").casefold()
        return TurnMetrics(
            adapter="codex", model=self.request.config.model, effort=self.request.config.effort,
            elapsed_seconds=time.monotonic() - self.started,
            input_tokens=usage["input_tokens"], cached_input_tokens=usage["cached_input_tokens"],
            output_tokens=usage["output_tokens"], reasoning_output_tokens=usage["reasoning_output_tokens"],
            tool_call_count=sum(self.tools.values()), tool_name_counts=dict(self.tools),
            model_invoked=self.invoked, timed_out=timed_out,
            failure_category=next((
                name for name, markers in _FAILURE_MARKERS
                if failure is not None and (name in self.failures or any(marker in text for marker in markers))
            ), None),
            usage_status=usage_status,
        )


def _rollout_paths(environment: Mapping[str, str], session: str | None) -> tuple[Path, ...]:
    """Locate a session once per attempt; provider recovery may choose a new ID."""
    if not session or any(character not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for character in session):
        return ()
    home = Path(environment.get("CODEX_HOME") or (Path.home() / ".codex"))
    try:
        return tuple(sorted((home / "sessions").glob(f"**/rollout-*-{session}.jsonl"), reverse=True))
    except OSError:
        return ()


def _rollout_usage(paths: tuple[Path, ...]) -> dict[str, int] | None:
    """Read the latest complete cumulative counter, including interrupted turns."""
    try:
        for path in paths:
            for line in _reverse_lines(path):
                # Most trailing records are messages and need no JSON decoding.
                if b'"token_count"' not in line:
                    continue
                try:
                    event = json.loads(line)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
                payload = event.get("payload", {})
                if event.get("type") != "event_msg" or payload.get("type") != "token_count":
                    continue
                info = payload.get("info")
                usage = info.get("total_token_usage") if isinstance(info, dict) else None
                if isinstance(usage, dict):
                    return {key: value for key, value in usage.items() if type(value) is int and value >= 0}
    except (OSError, UnicodeError):
        return None
    return None


def _reverse_lines(path: Path) -> Iterator[bytes]:
    """Read JSONL backwards in chunks; a long line has no imposed size limit."""
    with path.open("rb") as stream:
        end = stream.seek(0, os.SEEK_END)
        fragments: list[bytes] = []
        while end:
            start = max(0, end - 8192)
            stream.seek(start)
            lines = stream.read(end - start).split(b"\n")
            for line in reversed(lines[1:]):
                yield line + b"".join(reversed(fragments))
                fragments.clear()
            fragments.append(lines[0])
            end = start
        if fragments:
            yield b"".join(reversed(fragments))



__all__ = ["CodexCLIAdapter", "codex_argv"]
