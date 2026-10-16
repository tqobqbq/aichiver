"""Codex command construction, session recovery and usage interpretation."""

from __future__ import annotations

import json
import os
import tempfile
import time
from collections import Counter
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

from aichiver.authoring.adapters.cli import json_events, run_cli
from aichiver.authoring.llm import AdapterContext, LLMError, LLMRequest, LLMResult, TurnMetrics
from aichiver.infra.process.tree import AuthoringProcessCancelled
from aichiver.strict_json import strict_json_loads

# Codex loads its provider proxy from ~/.codex/.env and passes it to the model
# shell; shell commands start direct and pick authoring proxy routes explicitly.
_DIRECT_SHELL = 'shell_environment_policy.exclude=["*_PROXY"]'
_FAILURE_MARKERS = (
    ("invalid_encrypted_content", ("invalid_encrypted_content",)),
    ("usage_limit", ("usage limit", "purchase more credits", "quota exceeded", "insufficient quota")),
    ("rate_limit", ("rate limit", "too many requests", "rate_limit_exceeded")),
    ("authentication", ("authentication failed", "invalid api key", "unauthorized", "login required")),
    ("provider_unavailable", ("service unavailable", "temporarily unavailable", "provider unavailable", "overloaded")),
)
_FRESH_SESSION_RECOVERY = """The provider interrupted this same turn because it could not
verify encrypted session content. This is a fresh CLI session in the same workspace,
with the original task and remaining time. Inspect the existing candidate and current
GLOBAL_NOTES.md, preserve completed work, check what remains, and finish the task.
Do not restart exploration or discard working code merely because conversation history
is unavailable. All existing workspace files belong to this same authoring attempt."""


class CodexCLIAdapter:
    """Run ``codex exec`` with the local CLI's own auth and settings."""

    def __init__(self, context: AdapterContext) -> None:
        self.context = context

    def run(self, request: LLMRequest) -> LLMResult:
        started = time.monotonic()
        attempts: list[TurnMetrics] = []
        current = request
        # Encrypted-history recovery belongs to Codex, within this same turn.
        for attempt in (1, 2):
            try:
                result = self._attempt(current)
            except (LLMError, AuthoringProcessCancelled) as exc:
                metrics = getattr(exc, "metrics", None)
                if metrics is None:
                    raise
                attempts.append(metrics)
                self._record_attempt(attempt, metrics, succeeded=False)
                if (
                    attempt == 1 and metrics.failure_category == "invalid_encrypted_content"
                    and time.monotonic() < request.deadline and not self.context.cancel_event.is_set()
                ):
                    current = replace(
                        request, prompt=request.prompt + "\n\n" + _FRESH_SESSION_RECOVERY,
                        continuation=None,
                    )
                    if self.context.on_session is not None:
                        self.context.on_session(None)
                    continue
                exc.metrics = _combined_metrics(attempts, started)
                raise
            attempts.append(result.metrics)
            self._record_attempt(attempt, result.metrics, succeeded=True)
            return replace(result, metrics=_combined_metrics(attempts, started))
        raise AssertionError("Codex attempt did not return or fail")

    def _record_attempt(self, attempt: int, metrics: TurnMetrics, *, succeeded: bool) -> None:
        if self.context.on_event is not None:
            self.context.on_event({
                "event": "codex_attempt_completed", "attempt": attempt,
                "status": "completed" if succeeded else "failed",
                "fresh_session_recovery": attempt > 1, "metrics": metrics.as_dict(),
            })

    def _attempt(self, request: LLMRequest) -> LLMResult:
        started = time.monotonic()
        environment = {**os.environ, **self.context.environment}
        usage_before = _rollout_usage(environment, request.continuation) if request.continuation else {}

        def measure(stdout: object, timed_out: bool, failure: str | None) -> TurnMetrics:
            session = _thread_id(stdout) or request.continuation
            usage_after = _rollout_usage(environment, session)
            partial_usage = None
            if usage_before is not None and usage_after is not None:
                partial_usage = {
                    key: max(0, value - usage_before.get(key, 0))
                    for key, value in usage_after.items()
                }
            return _metrics(
                stdout, request.config.model, request.config.effort, started,
                timed_out=timed_out, failure=failure, partial_usage=partial_usage,
            )

        with tempfile.TemporaryDirectory(prefix="aichiver-codex-") as raw:
            schema, final = Path(raw) / "schema.json", Path(raw) / "final.json"
            schema.write_text(json.dumps(dict(request.schema)), encoding="utf-8")
            return run_cli(
                request, self.context,
                codex_argv(
                    model=request.config.model, effort=request.config.effort,
                    schema=schema, final=final, session=request.continuation,
                ),
                read_value=lambda _stdout: strict_json_loads(final.read_text(encoding="utf-8")),
                measure=measure,
                session_id=_session_id,
            )

    def close(self) -> None:
        """Every invocation has already reaped its process tree."""


def _session_id(event: Mapping[str, object]) -> str | None:
    identity = event.get("thread_id")
    return identity if event.get("type") == "thread.started" and isinstance(identity, str) and identity else None


def codex_argv(
    *, model: str, effort: str, schema: Path, final: Path, session: str | None
) -> list[str]:
    """Build the one command line a turn runs."""

    return [
        "codex",
        "exec",
        *(("resume",) if session else ()),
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


def _thread_id(stdout: object) -> str | None:
    for event in json_events(stdout):
        if event.get("type") == "thread.started" and isinstance(event.get("thread_id"), str):
            return event["thread_id"]
    return None


def _metrics(
    stdout: object,
    model: str,
    effort: str,
    started: float,
    *,
    timed_out: bool = False,
    failure: str | None = None,
    partial_usage: Mapping[str, int] | None = None,
) -> TurnMetrics:
    """Measure one turn from its JSONL events; nothing here limits the turn."""

    usage: Counter[str] = Counter()
    tools: Counter[str] = Counter()
    messages = [failure] if failure else []
    invoked = False
    completed_usage = False
    for event in json_events(stdout):
        kind = event.get("type")
        invoked = invoked or kind in {"turn.started", "turn.completed", "turn.failed"}
        if kind == "turn.completed" and isinstance(event.get("usage"), dict):
            completed_usage = True
            usage = Counter({
                key: value
                for key, value in event["usage"].items()
                if type(value) is int and value >= 0
            })
        item = event.get("item")
        if kind == "item.completed" and isinstance(item, dict):
            item_type = str(item.get("type") or "")
            if "tool" in item_type or item_type in {"command_execution", "file_change", "web_search"}:
                tools[item_type] += 1
        if failure is not None and kind in {"error", "turn.failed"}:
            messages.append(json.dumps(event, ensure_ascii=False))
    text = "\n".join(messages).casefold()
    # CLI completion reports cumulative session usage on resume. The rollout
    # delta is this invocation's usage, including compaction, and takes
    # precedence over the terminal counter whenever both endpoints exist.
    if partial_usage is not None:
        usage = Counter(partial_usage)
    return TurnMetrics(
        adapter="codex",
        model=model,
        effort=effort,
        elapsed_seconds=time.monotonic() - started,
        input_tokens=usage["input_tokens"],
        cached_input_tokens=usage["cached_input_tokens"],
        output_tokens=usage["output_tokens"],
        reasoning_output_tokens=usage["reasoning_output_tokens"],
        tool_call_count=sum(tools.values()),
        tool_name_counts=dict(tools),
        model_invoked=invoked,
        timed_out=timed_out,
        failure_category=next(
            (name for name, markers in _FAILURE_MARKERS if any(marker in text for marker in markers)),
            None,
        ),
        usage_status="complete" if completed_usage else "partial" if partial_usage is not None else "unavailable",
    )


def _rollout_usage(environment: Mapping[str, str], session: str | None) -> dict[str, int] | None:
    """Read only this CLI session's last cumulative counter, never its messages.

    Failed CLI turns omit turn.completed from stdout. The corresponding local
    rollout still contains token_count events; these are last-known usage rather
    than an assertion about the provider's eventual bill.
    """
    if not session or any(character not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for character in session):
        return None
    home = Path(environment.get("CODEX_HOME") or (Path.home() / ".codex"))
    latest: dict[str, int] | None = None
    try:
        for path in sorted((home / "sessions").glob(f"**/rollout-*-{session}.jsonl")):
            with path.open(encoding="utf-8") as stream:
                for line in stream:
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    payload = event.get("payload", {})
                    if event.get("type") != "event_msg" or payload.get("type") != "token_count":
                        continue
                    info = payload.get("info")
                    usage = info.get("total_token_usage") if isinstance(info, dict) else None
                    if isinstance(usage, dict):
                        latest = {key: value for key, value in usage.items() if type(value) is int and value >= 0}
    except (OSError, UnicodeError):
        return None
    return latest


def _combined_metrics(attempts: list[TurnMetrics], started: float) -> TurnMetrics:
    if len(attempts) == 1:
        return attempts[0]
    tools: Counter[str] = Counter()
    for attempt in attempts:
        tools.update(attempt.tool_name_counts)
    statuses = {attempt.usage_status for attempt in attempts}
    return replace(
        attempts[-1],
        elapsed_seconds=time.monotonic() - started,
        input_tokens=sum(attempt.input_tokens for attempt in attempts),
        cached_input_tokens=sum(attempt.cached_input_tokens for attempt in attempts),
        output_tokens=sum(attempt.output_tokens for attempt in attempts),
        reasoning_output_tokens=sum(attempt.reasoning_output_tokens for attempt in attempts),
        tool_call_count=sum(attempt.tool_call_count for attempt in attempts),
        tool_name_counts=dict(tools), model_invoked=any(attempt.model_invoked for attempt in attempts),
        usage_status="complete" if statuses == {"complete"} else "unavailable" if statuses == {"unavailable"} else "partial",
        attempt_count=len(attempts),
    )


__all__ = ["CodexCLIAdapter", "codex_argv"]
