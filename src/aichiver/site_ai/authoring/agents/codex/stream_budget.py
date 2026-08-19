"""Codex stream watchdog, usage accounting, and persisted budget state."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import time
from contextlib import suppress
from pathlib import Path
from threading import Lock
from uuid import UUID

import aichiver.site_ai.authoring.agents.codex.errors as errors
from aichiver.site_ai.authoring.agents.codex.private_storage import (
    atomic_private_write,
)
from aichiver.site_ai.authoring.agents.codex.telemetry import (
    codex_item_type_is_tool,
)
from aichiver.site_ai.authoring.tools.contracts import (
    AUTHORING_TOOL_AUDIT_MAX_EVENTS,
    DEFAULT_AUTHORING_TOOL_CALL_LIMIT,
    SITE_AI_GENERATION_BUDGET_PROFILE_TIME_ONLY,
    site_ai_generation_budget_profile,
)

SITE_AI_CODEX_STREAM_BUDGET_PROFILE = "aichiver-codex-stream-budget-v2"
SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS = DEFAULT_AUTHORING_TOOL_CALL_LIMIT
SITE_AI_CODEX_STREAM_MAX_EXEC_ATTEMPTS = 160
SITE_AI_CODEX_STREAM_MAX_TRACKED_EXEC_ATTEMPTS = 4096
SITE_AI_CODEX_STREAM_MAX_CUMULATIVE_TOTAL_TOKENS = 12_000_000
SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS = 1_000_000
SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS_ENV = "AICHIVER_SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS"
SITE_AI_CODEX_STREAM_MAX_EXEC_ATTEMPTS_ENV = (
    "AICHIVER_SITE_AI_CODEX_STREAM_MAX_EXEC_ATTEMPTS"
)
SITE_AI_CODEX_STREAM_MAX_CUMULATIVE_TOTAL_TOKENS_ENV = (
    "AICHIVER_SITE_AI_CODEX_STREAM_MAX_CUMULATIVE_TOTAL_TOKENS"
)
SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS_ENV = (
    "AICHIVER_SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS"
)
SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS = 300.0
SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS_ENV = (
    "AICHIVER_SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS"
)
SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS = 600.0
SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS_ENV = (
    "AICHIVER_SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS"
)
SITE_AI_CODEX_STREAM_BUDGET_STATE = ".aichiver-site-ai-stream-budget.json"
_STREAM_BUDGET_LIMIT_SPECS = (
    (
        "completed_tool_calls",
        SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS_ENV,
        SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS,
        AUTHORING_TOOL_AUDIT_MAX_EVENTS,
    ),
    (
        "exec_attempts",
        SITE_AI_CODEX_STREAM_MAX_EXEC_ATTEMPTS_ENV,
        SITE_AI_CODEX_STREAM_MAX_EXEC_ATTEMPTS,
        SITE_AI_CODEX_STREAM_MAX_TRACKED_EXEC_ATTEMPTS,
    ),
    (
        "cumulative_total_tokens",
        SITE_AI_CODEX_STREAM_MAX_CUMULATIVE_TOTAL_TOKENS_ENV,
        SITE_AI_CODEX_STREAM_MAX_CUMULATIVE_TOTAL_TOKENS,
        None,
    ),
    (
        "uncached_input_plus_output_tokens",
        SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS_ENV,
        SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS,
        None,
    ),
)


def site_ai_codex_stream_budget_status() -> dict[str, object]:
    """Return the bounded, non-secret streaming watchdog configuration."""

    try:
        generation_budget_profile = site_ai_generation_budget_profile()
    except ValueError:
        return {
            "profile": SITE_AI_CODEX_STREAM_BUDGET_PROFILE,
            "status": "not_ready",
            "configured": False,
            "generation_budget_profile": "invalid",
            "enforcement_mode": "unavailable",
            "limits": {},
            "substantive_progress_timeout_seconds": None,
            "idle_after_progress_timeout_seconds": None,
            "selection_sources": {},
            "substantive_progress_timeout_selection_source": "disabled",
            "idle_after_progress_timeout_selection_source": "disabled",
            "invalid_fields": ["generation_budget_profile"],
        }
    time_only = generation_budget_profile == SITE_AI_GENERATION_BUDGET_PROFILE_TIME_ONLY
    limits: dict[str, int] = {}
    sources: dict[str, str] = {}
    invalid_fields: list[str] = []
    for name, env_name, default, maximum in _STREAM_BUDGET_LIMIT_SPECS:
        # A time-only experiment deliberately ignores inherited stream-limit
        # knobs.  The defaults remain in the snapshot solely as telemetry
        # reference values and are never admission or termination gates.
        raw = "" if time_only else os.environ.get(env_name, "").strip()
        source = (
            "telemetry_default" if time_only else ("environment" if raw else "default")
        )
        try:
            value = int(raw) if raw else default
        except ValueError:
            invalid_fields.append(name)
            continue
        if value <= 0 or (maximum is not None and value > maximum):
            invalid_fields.append(name)
            continue
        limits[name] = value
        sources[name] = source
    progress_raw = (
        ""
        if time_only
        else os.environ.get(
            SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS_ENV,
            "",
        ).strip()
    )
    progress_source = (
        "disabled" if time_only else ("environment" if progress_raw else "default")
    )
    try:
        progress_timeout = float(
            progress_raw or SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS
        )
    except ValueError:
        progress_timeout = 0.0
    if not math.isfinite(progress_timeout) or progress_timeout <= 0:
        invalid_fields.append("substantive_progress_timeout_seconds")
        progress_timeout = 0.0
    idle_raw = (
        ""
        if time_only
        else os.environ.get(
            SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS_ENV,
            "",
        ).strip()
    )
    if time_only:
        idle_effective_raw = ""
        idle_source = "disabled"
    elif idle_raw:
        idle_effective_raw = idle_raw
        idle_source = "environment"
    elif progress_raw:
        idle_effective_raw = progress_raw
        idle_source = "generic_progress_environment"
    else:
        idle_effective_raw = ""
        idle_source = "default"
    try:
        idle_timeout = float(
            idle_effective_raw
            or SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS
        )
    except ValueError:
        idle_timeout = 0.0
    if not math.isfinite(idle_timeout) or idle_timeout <= 0:
        invalid_fields.append("idle_after_progress_timeout_seconds")
        idle_timeout = 0.0
    valid = not invalid_fields and len(limits) == len(_STREAM_BUDGET_LIMIT_SPECS)
    return {
        "profile": SITE_AI_CODEX_STREAM_BUDGET_PROFILE,
        "status": "configured" if valid else "not_ready",
        "configured": valid,
        "generation_budget_profile": generation_budget_profile,
        "enforcement_mode": "telemetry_only" if time_only else "bounded",
        "limits": limits,
        "substantive_progress_timeout_seconds": (
            None if time_only else progress_timeout
        ),
        "idle_after_progress_timeout_seconds": None if time_only else idle_timeout,
        "selection_sources": sources,
        "substantive_progress_timeout_selection_source": progress_source,
        "idle_after_progress_timeout_selection_source": idle_source,
        "invalid_fields": sorted(invalid_fields),
    }


def _validated_stream_budget() -> dict[str, object]:
    status = site_ai_codex_stream_budget_status()
    if status["configured"] is not True:
        reasons = list(status.get("invalid_fields") or ())
        raise errors.CodexAgentTurnError(
            "site-ai Codex stream budget is not ready: "
            + ", ".join(str(item) for item in reasons)
        )
    return status


class _CodexStreamBudgetWatchdog:
    """Consume only bounded counters from live Codex JSONL lines.

    Token counters are cumulative for a Codex session. A turn can contain a
    strict-config retry and same-session resumes, so usage is keyed internally
    by opaque session identity and summed once per distinct session. No session
    ID, prompt, argument, or tool result is retained in the report-facing
    snapshot.
    """

    _MAX_STATE_BYTES = 1_048_576
    # Rollout records can legitimately contain a sizeable prompt or tool
    # result.  Keep parsing bounded, but never silently skip a record that
    # could conceal a unified-exec attempt.
    _MAX_ROLLOUT_LINE_BYTES = 4 * 1024 * 1024
    _USAGE_COUNTER_KEYS = (
        "input_tokens",
        "cached_input_tokens",
        "output_tokens",
    )
    _OBSERVED_COUNTER_KEYS = (
        "completed_tool_calls",
        "exec_attempts",
        "cumulative_total_tokens",
        "uncached_input_plus_output_tokens",
    )
    _USAGE_ACCOUNTING_ERRORS = frozenset({"invalid", "non_monotonic"})

    def __init__(
        self,
        configuration: dict[str, object],
        *,
        codex_home: Path,
    ) -> None:
        raw_limits = configuration.get("limits")
        if not isinstance(raw_limits, dict):
            raise errors.CodexAgentTurnError(
                "site-ai Codex stream budget limits are unavailable"
            )
        self._configuration = dict(configuration)
        self._limits = {
            str(key): int(value)
            for key, value in raw_limits.items()
            if isinstance(value, int) and not isinstance(value, bool)
        }
        enforcement_mode = configuration.get("enforcement_mode")
        if enforcement_mode not in {"bounded", "telemetry_only"}:
            raise errors.CodexAgentTurnError(
                "site-ai Codex stream enforcement mode is unavailable"
            )
        self._enforcement_enabled = enforcement_mode == "bounded"
        raw_progress_timeout = configuration.get("substantive_progress_timeout_seconds")
        if not self._enforcement_enabled:
            self._progress_timeout_seconds = None
        elif (
            isinstance(raw_progress_timeout, bool)
            or not isinstance(raw_progress_timeout, (int, float))
            or not math.isfinite(float(raw_progress_timeout))
            or float(raw_progress_timeout) <= 0
        ):
            raise errors.CodexAgentTurnError(
                "site-ai Codex substantive-progress timeout is unavailable"
            )
        else:
            self._progress_timeout_seconds = float(raw_progress_timeout)
        raw_idle_timeout = configuration.get("idle_after_progress_timeout_seconds")
        if not self._enforcement_enabled:
            self._idle_after_progress_timeout_seconds = None
        elif (
            isinstance(raw_idle_timeout, bool)
            or not isinstance(raw_idle_timeout, (int, float))
            or not math.isfinite(float(raw_idle_timeout))
            or float(raw_idle_timeout) <= 0
        ):
            raise errors.CodexAgentTurnError(
                "site-ai Codex idle-after-progress timeout is unavailable"
            )
        else:
            self._idle_after_progress_timeout_seconds = float(raw_idle_timeout)
        progress_timeout_source = configuration.get(
            "substantive_progress_timeout_selection_source"
        )
        idle_timeout_source = configuration.get(
            "idle_after_progress_timeout_selection_source"
        )
        allowed_progress_sources = (
            {"disabled"}
            if not self._enforcement_enabled
            else {"default", "environment"}
        )
        if progress_timeout_source not in allowed_progress_sources:
            raise errors.CodexAgentTurnError(
                "site-ai Codex substantive-progress timeout source is unavailable"
            )
        allowed_idle_sources = (
            {"disabled"}
            if not self._enforcement_enabled
            else {
                "default",
                "environment",
                "generic_progress_environment",
            }
        )
        if idle_timeout_source not in allowed_idle_sources:
            raise errors.CodexAgentTurnError(
                "site-ai Codex idle-after-progress timeout source is unavailable"
            )
        self._progress_timeout_source = str(progress_timeout_source)
        self._idle_after_progress_timeout_source = str(idle_timeout_source)
        self._progress_started_at: float | None = None
        self._last_substantive_progress_at: float | None = None
        self._substantive_progress_seen = False
        self._progress_timeout_stage: str | None = None
        self._progress_generation = 0
        self._progress_lock = Lock()
        self._rollout_activity_items = 0
        self._attempt_count = 0
        self._observer_attempt_count = 0
        self._current_session_key = "attempt:0"
        self._current_raw_session: str | None = None
        self._usage_by_session: dict[str, dict[str, int]] = {}
        self._usage_accounting_complete = True
        self._usage_accounting_error: str | None = None
        # A watchdog is scoped to one outer ``codex_agent_turn`` invocation.
        # Time-only runs may resume a session whose rollout already contains
        # cumulative usage from an earlier validation revision.  Seal that
        # history exactly once, before this invocation launches its first
        # provider attempt; strict-config and incomplete-resume retries then
        # continue to report against the same baseline.
        self._invocation_baseline: dict[str, int] | None = None
        self._completed_tool_items: set[tuple[str, str]] = set()
        self._completed_tool_calls = 0
        self._exec_attempt_ids: set[str] = set()
        self._rollout_observer_attached = False
        self._rollout_scan_complete = True
        self._rollout_scan_error: str | None = None
        self._exhausted_limit: str | None = None
        self._codex_home = codex_home.expanduser().resolve(strict=False)
        self._state_path = self._codex_home / SITE_AI_CODEX_STREAM_BUDGET_STATE
        # Cross-turn state exists to enforce a cumulative stream budget.  A
        # time-only logical turn needs only this in-memory observer; disabling
        # persistence also prevents a telemetry file-size cap from becoming a
        # hidden termination condition for an independent validation call.
        self._state_enabled = bool(
            self._enforcement_enabled
            and self._codex_home.is_dir()
            and not self._codex_home.is_symlink()
        )
        self._rollout_paths: dict[str, Path] = {}
        self._rollout_identities: dict[str, tuple[int, int]] = {}
        self._rollout_offsets: dict[str, int] = {}
        self._rollout_drain_lock = Lock()
        if self._state_enabled:
            self._load_state()

    def begin_attempt(self, resume_session: str | None) -> None:
        first_attempt = self._attempt_count == 0
        self._attempt_count += 1
        self._current_raw_session = None
        self._current_session_key = f"attempt:{self._attempt_count}"
        started_at = time.monotonic()
        with self._progress_lock:
            self._progress_started_at = started_at
            self._last_substantive_progress_at = None
            self._substantive_progress_seen = False
            self._progress_timeout_stage = None
            self._progress_generation += 1
        if resume_session:
            self.prepare_session(resume_session)
        if first_attempt:
            self._seal_invocation_baseline(resumed=bool(resume_session))
        self._enforce()

    def _seal_invocation_baseline(self, *, resumed: bool) -> None:
        if self._invocation_baseline is not None:
            return
        baseline = (
            self._observed()
            if resumed and not self._enforcement_enabled
            else {name: 0 for name in self._OBSERVED_COUNTER_KEYS}
        )
        if any(
            type(baseline.get(name)) is not int or int(baseline[name]) < 0
            for name in self._OBSERVED_COUNTER_KEYS
        ):
            self._mark_usage_accounting_unavailable("invalid")
            baseline = {name: 0 for name in self._OBSERVED_COUNTER_KEYS}
        self._invocation_baseline = dict(baseline)

    def mark_observer_attached(self) -> None:
        self._observer_attempt_count += 1

    def observe(self, line: str) -> None:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            return
        if not isinstance(event, dict):
            return
        if self._is_substantive_progress(event):
            self._record_substantive_progress()
        event_type = str(event.get("type") or "")
        if event_type == "thread.started":
            raw_session = event.get("thread_id") or event.get("session_id")
            if isinstance(raw_session, str) and raw_session:
                self._select_session(raw_session)
        if self._current_raw_session is not None:
            # Real ``codex exec --json`` stdout omits event_msg/token_count.
            # Tail only this run's isolated rollout whenever stdout makes
            # progress; offsets make this O(new bytes) across continuations.
            self._drain_rollout(self._current_raw_session)
        if event_type == "event_msg":
            payload = event.get("payload")
            if isinstance(payload, dict) and payload.get("type") == "token_count":
                info = payload.get("info")
                raw_usage = (
                    info.get("total_token_usage") if isinstance(info, dict) else None
                )
                usage = self._normalized_usage(raw_usage)
                if usage is None:
                    self._mark_usage_accounting_unavailable("invalid")
                else:
                    self._record_usage(self._current_session_key, usage)
                self._enforce()
        if event_type != "item.completed":
            return
        item = event.get("item")
        if not isinstance(item, dict):
            return
        item_type = str(item.get("type") or "unknown")
        if not codex_item_type_is_tool(item_type):
            return
        item_id = str(item.get("id") or "")
        if item_id:
            identity = (self._current_session_key, item_id)
            if identity in self._completed_tool_items:
                return
            self._completed_tool_items.add(identity)
        self._completed_tool_calls += 1
        self._enforce()

    def poll(self) -> None:
        """Fail a provider turn that produces no useful model progress."""

        if not self._enforcement_enabled:
            if self._current_raw_session is not None:
                self._drain_rollout(
                    self._current_raw_session,
                    enforce=False,
                )
            return
        with self._progress_lock:
            if (
                self._progress_started_at is None
                or self._progress_timeout_stage is not None
            ):
                return
        if self._current_raw_session is not None:
            # Codex stdout can stay quiet while its verified session rollout
            # continues to append reasoning or message items. Tail only new
            # JSONL records so active model work cannot be misclassified as a
            # provider stall; wall and token ceilings remain authoritative.
            self._drain_rollout(self._current_raw_session)
        with self._progress_lock:
            started = self._progress_started_at
            if started is None or self._progress_timeout_stage is not None:
                return
            baseline = self._last_substantive_progress_at or started
            timeout_seconds = (
                self._idle_after_progress_timeout_seconds
                if self._substantive_progress_seen
                else self._progress_timeout_seconds
            )
            generation = self._progress_generation
        checked_at = time.monotonic()
        if checked_at - baseline < timeout_seconds:
            return
        if self._current_raw_session is not None:
            # Rollout-only reasoning can land after the first drain without a
            # matching stdout record. Drain once more at the decision boundary;
            # never hold the progress lock while reading the rollout.
            self._drain_rollout(self._current_raw_session)
        # ``observe`` runs on the stdout reader while ``poll`` runs on the
        # owner thread. Re-read every stage input under the shared lock so both
        # stdout activity and the decision-boundary rollout drain win the race.
        with self._progress_lock:
            started = self._progress_started_at
            if started is None or self._progress_timeout_stage is not None:
                return
            refreshed_baseline = self._last_substantive_progress_at or started
            refreshed_generation = self._progress_generation
            refreshed_progress_seen = self._substantive_progress_seen
            refreshed_timeout_seconds = (
                self._idle_after_progress_timeout_seconds
                if refreshed_progress_seen
                else self._progress_timeout_seconds
            )
            if (
                refreshed_generation != generation
                or checked_at - refreshed_baseline < refreshed_timeout_seconds
            ):
                return
            progress_timeout_stage = (
                "idle_after_progress" if refreshed_progress_seen else "first_progress"
            )
            self._progress_timeout_stage = progress_timeout_stage
        raise errors._CodexStreamProgressTimeout(
            progress_timeout_stage,
            refreshed_timeout_seconds,
        )

    @staticmethod
    def _is_substantive_progress(event: dict[str, object]) -> bool:
        event_type = str(event.get("type") or "")
        if event_type in {"error", "thread.started", "turn.failed", "turn.started"}:
            return False
        item = event.get("item")
        if event_type.startswith("item.") and isinstance(item, dict):
            return str(item.get("type") or "unknown") != "error"
        usage = event.get("usage")
        if isinstance(usage, dict) and any(
            isinstance(value, int) and not isinstance(value, bool) and value > 0
            for value in usage.values()
        ):
            return True
        if event_type == "event_msg":
            payload = event.get("payload")
            return isinstance(payload, dict) and payload.get("type") == "token_count"
        return event_type == "turn.completed"

    def _record_substantive_progress(self) -> None:
        observed_at = time.monotonic()
        with self._progress_lock:
            if self._progress_timeout_stage is not None:
                return
            self._substantive_progress_seen = True
            previous = self._last_substantive_progress_at
            self._last_substantive_progress_at = (
                observed_at if previous is None else max(previous, observed_at)
            )
            self._progress_generation += 1

    @staticmethod
    def _is_rollout_substantive_progress(event: dict[str, object]) -> bool:
        if event.get("type") != "response_item":
            return False
        payload = event.get("payload")
        if type(payload) is not dict:
            return False
        payload_type = payload.get("type")
        if payload_type == "message":
            return payload.get("role") == "assistant"
        return payload_type in {
            "custom_tool_call",
            "custom_tool_call_output",
            "reasoning",
        }

    def prepare_session(self, raw_session: str) -> None:
        self._select_session(raw_session)
        self._drain_rollout(raw_session)
        self._enforce()

    def refresh(self, *, final: bool = True) -> None:
        if self._current_raw_session is not None:
            self._drain_rollout(self._current_raw_session, final=final)
        self._enforce()

    def reconcile_terminated_attempt(self, raw_session: str | None) -> None:
        """Drain final rollout usage after the provider process has stopped.

        A progress/transport watchdog can fire between Codex stdout records.
        The isolated rollout may already contain a newer cumulative token_count
        than the last stdout-triggered drain.  Consume the complete committed
        tail before reporting the failed attempt.  Enforcement is deferred
        until the tail is drained so the ledger retains the latest cumulative
        value even when that value also crosses a configured limit.
        """

        if raw_session:
            self._select_session(raw_session)
        if self._current_raw_session is not None:
            self._drain_rollout(
                self._current_raw_session,
                enforce=False,
                final=True,
            )
        try:
            self._enforce()
        except errors._CodexStreamBudgetExceeded:
            # The caller is already classifying a terminated attempt.  Preserve
            # both the exhaustion flag and the complete counters in its metrics.
            pass

    @staticmethod
    def _session_key(raw_session: str) -> str:
        # A Codex session ID is a resume capability. The cumulative private
        # budget ledger must correlate it without persisting that capability.
        return hashlib.sha256(raw_session.encode("utf-8")).hexdigest()

    def _select_session(self, raw_session: str) -> None:
        previous_key = self._current_session_key
        session_key = self._session_key(raw_session)
        if (
            previous_key.startswith("attempt:")
            and previous_key in self._usage_by_session
        ):
            previous_usage = self._usage_by_session.pop(previous_key)
            self._record_usage(session_key, previous_usage)
        self._current_raw_session = raw_session
        self._current_session_key = session_key

    def _load_state(self) -> None:
        path = self._state_path
        if not path.exists():
            return
        if path.is_symlink() or not path.is_file():
            raise errors.CodexAgentTurnError(
                "site-ai Codex stream budget state is invalid"
            )
        try:
            if path.stat().st_size > self._MAX_STATE_BYTES:
                raise errors.CodexAgentTurnError(
                    "site-ai Codex stream budget state is oversized"
                )
            payload = json.loads(path.read_text(encoding="utf-8"))
        except errors.CodexAgentTurnError:
            raise
        except (OSError, UnicodeError, ValueError) as exc:
            raise errors.CodexAgentTurnError(
                "site-ai Codex stream budget state is unreadable"
            ) from exc
        if (
            not isinstance(payload, dict)
            or payload.get("profile") != SITE_AI_CODEX_STREAM_BUDGET_PROFILE
        ):
            raise errors.CodexAgentTurnError(
                "site-ai Codex stream budget state is invalid"
            )
        completed = payload.get("completed_tool_calls")
        if (
            not isinstance(completed, int)
            or isinstance(completed, bool)
            or completed < 0
        ):
            raise errors.CodexAgentTurnError(
                "site-ai Codex stream budget state is invalid"
            )
        self._completed_tool_calls = completed
        raw_usage = payload.get("usage_by_session")
        raw_offsets = payload.get("rollout_offsets")
        raw_identities = payload.get("rollout_identities")
        raw_exec_attempt_ids = payload.get("exec_attempt_ids")
        rollout_scan_complete = payload.get("rollout_scan_complete")
        rollout_scan_error = payload.get("rollout_scan_error")
        usage_accounting_complete = payload.get("usage_accounting_complete")
        usage_accounting_error = payload.get("usage_accounting_error")
        if (
            not isinstance(raw_usage, dict)
            or not isinstance(raw_offsets, dict)
            or not isinstance(raw_identities, dict)
            or type(raw_exec_attempt_ids) is not list
            or len(raw_exec_attempt_ids)
            > SITE_AI_CODEX_STREAM_MAX_TRACKED_EXEC_ATTEMPTS
            or type(rollout_scan_complete) is not bool
            or type(usage_accounting_complete) is not bool
            or (
                rollout_scan_error is not None
                and (
                    type(rollout_scan_error) is not str
                    or rollout_scan_error
                    not in ("malformed", "missing", "oversized", "truncated")
                )
            )
            or (
                usage_accounting_error is not None
                and (
                    type(usage_accounting_error) is not str
                    or usage_accounting_error not in self._USAGE_ACCOUNTING_ERRORS
                )
            )
            or (usage_accounting_complete and usage_accounting_error is not None)
            or (not usage_accounting_complete and usage_accounting_error is None)
        ):
            raise errors.CodexAgentTurnError(
                "site-ai Codex stream budget state is invalid"
            )
        if any(type(value) is not str for value in raw_exec_attempt_ids):
            raise errors.CodexAgentTurnError(
                "site-ai Codex stream budget state is invalid"
            )
        exec_attempt_ids = set(raw_exec_attempt_ids)
        if len(exec_attempt_ids) != len(raw_exec_attempt_ids) or any(
            not self._valid_session_key(value) for value in exec_attempt_ids
        ):
            raise errors.CodexAgentTurnError(
                "site-ai Codex stream budget state is invalid"
            )
        self._exec_attempt_ids = {str(value) for value in exec_attempt_ids}
        self._rollout_scan_complete = rollout_scan_complete
        self._rollout_scan_error = (
            str(rollout_scan_error) if rollout_scan_error is not None else None
        )
        self._usage_accounting_complete = usage_accounting_complete
        self._usage_accounting_error = (
            str(usage_accounting_error) if usage_accounting_error is not None else None
        )
        for key, value in raw_usage.items():
            usage = self._normalized_usage(value)
            if not self._valid_session_key(key) or usage is None:
                raise errors.CodexAgentTurnError(
                    "site-ai Codex stream budget state is invalid"
                )
            self._usage_by_session[str(key)] = usage
        for key, value in raw_offsets.items():
            if (
                not self._valid_session_key(key)
                or not isinstance(value, int)
                or isinstance(value, bool)
                or value < 0
            ):
                raise errors.CodexAgentTurnError(
                    "site-ai Codex stream budget state is invalid"
                )
            self._rollout_offsets[str(key)] = value
        for key, value in raw_identities.items():
            if (
                not self._valid_session_key(key)
                or type(value) is not list
                or len(value) != 2
                or any(
                    type(component) is not int or component < 0 for component in value
                )
            ):
                raise errors.CodexAgentTurnError(
                    "site-ai Codex stream budget state is invalid"
                )
            self._rollout_identities[str(key)] = (value[0], value[1])
        if not set(self._rollout_offsets).issubset(self._rollout_identities):
            raise errors.CodexAgentTurnError(
                "site-ai Codex stream budget state is invalid"
            )
        self._rollout_observer_attached = bool(self._rollout_identities)

    @staticmethod
    def _valid_session_key(value: object) -> bool:
        return (
            isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None
        )

    def checkpoint(self) -> None:
        if not self._state_enabled:
            return
        payload = {
            "profile": SITE_AI_CODEX_STREAM_BUDGET_PROFILE,
            "completed_tool_calls": self._completed_tool_calls,
            "exec_attempt_ids": sorted(self._exec_attempt_ids),
            "rollout_scan_complete": self._rollout_scan_complete,
            "rollout_scan_error": self._rollout_scan_error,
            "usage_accounting_complete": self._usage_accounting_complete,
            "usage_accounting_error": self._usage_accounting_error,
            "rollout_identities": {
                key: list(value)
                for key, value in self._rollout_identities.items()
                if self._valid_session_key(key)
            },
            "usage_by_session": {
                key: value
                for key, value in self._usage_by_session.items()
                if self._valid_session_key(key)
            },
            "rollout_offsets": self._rollout_offsets,
        }
        atomic_private_write(
            self._state_path,
            json.dumps(
                payload,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8"),
        )

    @staticmethod
    def _canonical_rollout_session(raw_session: object) -> bool:
        try:
            normalized = str(UUID(str(raw_session).strip().casefold()))
        except (ValueError, AttributeError):
            return False
        return (
            isinstance(raw_session, str)
            and raw_session.strip().casefold() == normalized
        )

    def _rollout_path(self, raw_session: str) -> Path | None:
        session_key = self._session_key(raw_session)
        cached = self._rollout_paths.get(session_key)
        if cached is not None:
            return cached
        if not self._canonical_rollout_session(raw_session):
            return None
        normalized = raw_session.strip().casefold()
        sessions_entry = self._codex_home / "sessions"
        if sessions_entry.is_symlink() or not sessions_entry.is_dir():
            return None
        try:
            sessions_root = sessions_entry.resolve(strict=True)
            sessions_root.relative_to(self._codex_home)
        except (OSError, ValueError):
            return None
        candidates: list[tuple[Path, tuple[int, int]]] = []
        for candidate in sessions_root.rglob(f"*-{normalized}.jsonl"):
            if candidate.is_symlink():
                continue
            try:
                resolved = candidate.resolve(strict=True)
                resolved.relative_to(sessions_root)
                info = resolved.stat(follow_symlinks=False)
            except (OSError, ValueError):
                continue
            if stat.S_ISREG(info.st_mode):
                candidates.append((resolved, (int(info.st_dev), int(info.st_ino))))
                if len(candidates) > 1:
                    raise errors.CodexAgentTurnError(
                        "site-ai Codex session rollout identity is ambiguous"
                    )
        if len(candidates) != 1:
            return None
        path, identity = candidates[0]
        self._rollout_paths[session_key] = path
        self._rollout_identities.setdefault(session_key, identity)
        return path

    def _drain_rollout(
        self,
        raw_session: str,
        *,
        enforce: bool = True,
        final: bool = False,
    ) -> None:
        with self._rollout_drain_lock:
            self._drain_rollout_locked(
                raw_session,
                enforce=enforce,
                final=final,
            )

    def _drain_rollout_locked(
        self,
        raw_session: str,
        *,
        enforce: bool,
        final: bool,
    ) -> None:
        path = self._rollout_path(raw_session)
        if path is None:
            if final and self._canonical_rollout_session(raw_session):
                self._mark_rollout_scan_unavailable(
                    "missing",
                    enforce=enforce,
                )
            return
        self._rollout_observer_attached = True
        session_key = self._session_key(raw_session)
        offset = int(self._rollout_offsets.get(session_key, 0))
        descriptor: int | None = None
        try:
            flags = (
                os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
            )
            descriptor = os.open(os.fspath(path), flags)
            opened = os.fstat(descriptor)
            expected_identity = self._rollout_identities.get(session_key)
            opened_identity = (int(opened.st_dev), int(opened.st_ino))
            if (
                not stat.S_ISREG(opened.st_mode)
                or expected_identity is None
                or opened_identity != expected_identity
            ):
                self._mark_rollout_scan_unavailable(
                    "truncated",
                    enforce=enforce,
                )
                return
            size = int(opened.st_size)
            if size < offset:
                self._mark_rollout_scan_unavailable(
                    "truncated",
                    enforce=enforce,
                )
                return
            if size == offset:
                return
            with os.fdopen(descriptor, "rb", closefd=True) as stream:
                descriptor = None
                stream.seek(offset)
                while True:
                    line_start = stream.tell()
                    raw_line = stream.readline(self._MAX_ROLLOUT_LINE_BYTES + 1)
                    if not raw_line:
                        break
                    if not raw_line.endswith(b"\n"):
                        if len(raw_line) <= self._MAX_ROLLOUT_LINE_BYTES:
                            # The writer has not committed this JSONL record yet.
                            stream.seek(line_start)
                            if final:
                                self._mark_rollout_scan_unavailable(
                                    "truncated",
                                    enforce=enforce,
                                )
                            break
                        # Drain the physical record so later calls do not parse
                        # its tail as a fresh JSON object, but mark accounting
                        # unavailable: an oversized line could conceal exec.
                        while raw_line and not raw_line.endswith(b"\n"):
                            raw_line = stream.readline(self._MAX_ROLLOUT_LINE_BYTES + 1)
                        self._rollout_offsets[session_key] = stream.tell()
                        self._mark_rollout_scan_unavailable(
                            "oversized",
                            enforce=enforce,
                        )
                        break
                    self._rollout_offsets[session_key] = stream.tell()
                    try:
                        event = json.loads(raw_line)
                    except (UnicodeError, json.JSONDecodeError):
                        self._mark_rollout_scan_unavailable(
                            "malformed",
                            enforce=enforce,
                        )
                        break
                    if not isinstance(event, dict):
                        self._mark_rollout_scan_unavailable(
                            "malformed",
                            enforce=enforce,
                        )
                        break
                    if self._is_rollout_substantive_progress(event):
                        self._rollout_activity_items += 1
                        self._record_substantive_progress()
                    payload = event.get("payload")
                    if (
                        event.get("type") == "response_item"
                        and isinstance(payload, dict)
                        and payload.get("type") == "custom_tool_call"
                        and payload.get("name") == "exec"
                    ):
                        self._record_exec_attempt(
                            session_key,
                            payload,
                            enforce=enforce,
                        )
                        if enforce:
                            self._enforce()
                    if (
                        isinstance(payload, dict)
                        and payload.get("type") == "token_count"
                    ):
                        info = payload.get("info")
                        usage = self._normalized_usage(
                            info.get("total_token_usage")
                            if isinstance(info, dict)
                            else None
                        )
                        if usage is None:
                            self._mark_usage_accounting_unavailable("invalid")
                        else:
                            self._record_usage(session_key, usage)
                        if enforce:
                            self._enforce()
        except errors._CodexStreamBudgetExceeded:
            raise
        except OSError:
            # The rollout may be created or atomically moved while a fresh
            # thread starts. A later stdout event retries from the last offset.
            self._rollout_paths.pop(session_key, None)
            if final:
                self._mark_rollout_scan_unavailable(
                    "missing",
                    enforce=enforce,
                )
        finally:
            if descriptor is not None:
                with suppress(OSError):
                    os.close(descriptor)

    def _record_exec_attempt(
        self,
        session_key: str,
        payload: dict[str, object],
        *,
        enforce: bool,
    ) -> None:
        raw_call_id = payload.get("call_id") or payload.get("id")
        if not isinstance(raw_call_id, str) or not raw_call_id:
            self._mark_rollout_scan_unavailable("malformed", enforce=enforce)
            return
        # Tool call IDs can also carry provider/session correlation material.
        # Persist only a pseudonym while retaining exact duplicate detection.
        identity = hashlib.sha256(
            f"{session_key}\0{raw_call_id}".encode("utf-8")
        ).hexdigest()
        if identity in self._exec_attempt_ids:
            return
        if (
            len(self._exec_attempt_ids)
            >= SITE_AI_CODEX_STREAM_MAX_TRACKED_EXEC_ATTEMPTS
        ):
            self._mark_rollout_scan_unavailable("oversized", enforce=enforce)
            return
        self._exec_attempt_ids.add(identity)

    def _mark_rollout_scan_unavailable(
        self,
        reason: str,
        *,
        enforce: bool,
    ) -> None:
        self._rollout_scan_complete = False
        self._rollout_scan_error = reason
        if enforce and self._enforcement_enabled:
            self._exhausted_limit = "exec_attempt_observation"
            raise errors._CodexStreamBudgetExceeded("exec_attempt_observation")

    def _mark_usage_accounting_unavailable(self, reason: str) -> None:
        if reason not in self._USAGE_ACCOUNTING_ERRORS:
            reason = "invalid"
        self._usage_accounting_complete = False
        if self._usage_accounting_error is None:
            self._usage_accounting_error = reason

    @classmethod
    def _usage_observed_counters(
        cls,
        usage: dict[str, int],
    ) -> tuple[int, int]:
        total = int(usage["input_tokens"] + usage["output_tokens"])
        uncached_plus_output = int(
            usage["input_tokens"]
            - usage["cached_input_tokens"]
            + usage["output_tokens"]
        )
        return total, uncached_plus_output

    def _record_usage(self, session_key: str, usage: dict[str, int]) -> None:
        previous = self._usage_by_session.get(session_key)
        if previous is not None:
            previous_observed = self._usage_observed_counters(previous)
            current_observed = self._usage_observed_counters(usage)
            if any(
                usage[name] < previous[name] for name in self._USAGE_COUNTER_KEYS
            ) or any(
                current < prior
                for current, prior in zip(
                    current_observed,
                    previous_observed,
                    strict=True,
                )
            ):
                self._mark_usage_accounting_unavailable("non_monotonic")
                return
        self._usage_by_session[session_key] = usage

    @classmethod
    def _normalized_usage(cls, value: object) -> dict[str, int] | None:
        if not isinstance(value, dict):
            return None
        if any(
            type(value.get(key)) is not int or int(value[key]) < 0
            for key in cls._USAGE_COUNTER_KEYS
        ):
            return None
        usage = {key: int(value[key]) for key in cls._USAGE_COUNTER_KEYS}
        if usage["cached_input_tokens"] > usage["input_tokens"]:
            return None
        reasoning = value.get("reasoning_output_tokens")
        if reasoning is not None:
            if type(reasoning) is not int or reasoning < 0:
                return None
            usage["reasoning_output_tokens"] = reasoning
        claimed_total = value.get("total_tokens")
        if claimed_total is not None and (
            type(claimed_total) is not int
            or claimed_total < 0
            or claimed_total != usage["input_tokens"] + usage["output_tokens"]
        ):
            return None
        return usage

    @staticmethod
    def _usage_total(usage: dict[str, int] | None) -> int:
        if usage is None:
            return 0
        return int(usage.get("input_tokens", 0) + usage.get("output_tokens", 0))

    def _observed(self) -> dict[str, int]:
        total_tokens = sum(
            self._usage_total(usage) for usage in self._usage_by_session.values()
        )
        uncached_plus_output = sum(
            max(
                0,
                int(usage.get("input_tokens", 0))
                - int(usage.get("cached_input_tokens", 0)),
            )
            + int(usage.get("output_tokens", 0))
            for usage in self._usage_by_session.values()
        )
        return {
            "completed_tool_calls": self._completed_tool_calls,
            "exec_attempts": len(self._exec_attempt_ids),
            "cumulative_total_tokens": total_tokens,
            "uncached_input_plus_output_tokens": uncached_plus_output,
        }

    def _reported_observed(self) -> dict[str, int]:
        cumulative = self._observed()
        if self._enforcement_enabled:
            return cumulative
        baseline = self._invocation_baseline or {
            name: 0 for name in self._OBSERVED_COUNTER_KEYS
        }
        reported: dict[str, int] = {}
        for name in self._OBSERVED_COUNTER_KEYS:
            current = cumulative.get(name)
            previous = baseline.get(name)
            if (
                type(current) is not int
                or current < 0
                or type(previous) is not int
                or previous < 0
                or current < previous
            ):
                self._mark_usage_accounting_unavailable("non_monotonic")
                reported[name] = 0
                continue
            reported[name] = current - previous
        return reported

    def _enforce(self) -> None:
        if not self._enforcement_enabled:
            return
        if not self._rollout_scan_complete:
            self._exhausted_limit = "exec_attempt_observation"
            raise errors._CodexStreamBudgetExceeded("exec_attempt_observation")
        if not self._usage_accounting_complete:
            self._exhausted_limit = "token_usage_observation"
            raise errors._CodexStreamBudgetExceeded("token_usage_observation")
        observed = self._observed()
        for name in (
            "completed_tool_calls",
            "exec_attempts",
            "cumulative_total_tokens",
            "uncached_input_plus_output_tokens",
        ):
            if observed[name] >= self._limits[name]:
                self._exhausted_limit = name
                raise errors._CodexStreamBudgetExceeded(name)

    def snapshot(self) -> dict[str, object]:
        observed = self._reported_observed()
        exec_attempts = observed["exec_attempts"]
        with self._progress_lock:
            substantive_progress_seen = self._substantive_progress_seen
            progress_timeout_stage = self._progress_timeout_stage
        return {
            "profile": SITE_AI_CODEX_STREAM_BUDGET_PROFILE,
            "configured": True,
            "enforcement_mode": (
                "bounded" if self._enforcement_enabled else "telemetry_only"
            ),
            "observer_attached": (
                self._attempt_count > 0
                and self._observer_attempt_count == self._attempt_count
            ),
            "limits": dict(self._limits),
            "substantive_progress_timeout_seconds": self._progress_timeout_seconds,
            "idle_after_progress_timeout_seconds": (
                self._idle_after_progress_timeout_seconds
            ),
            "substantive_progress_timeout_selection_source": (
                self._progress_timeout_source
            ),
            "idle_after_progress_timeout_selection_source": (
                self._idle_after_progress_timeout_source
            ),
            "substantive_progress_seen": substantive_progress_seen,
            "rollout_activity_items": self._rollout_activity_items,
            "progress_timed_out": progress_timeout_stage is not None,
            "progress_timeout_stage": progress_timeout_stage,
            "usage_accounting_complete": self._usage_accounting_complete,
            "usage_accounting_error": self._usage_accounting_error,
            "observed": observed,
            "exec_attempt_budget": {
                "profile": "aichiver-codex-exec-attempt-budget-v1",
                "observer_attached": self._rollout_observer_attached,
                "scan_complete": self._rollout_scan_complete,
                "scan_error": self._rollout_scan_error,
                "limit": (
                    self._limits["exec_attempts"] if self._enforcement_enabled else None
                ),
                "observed": exec_attempts,
                "exhausted": self._exhausted_limit == "exec_attempts",
                **(
                    {"telemetry_truncated": (not self._rollout_scan_complete)}
                    if not self._enforcement_enabled
                    else {}
                ),
            },
            "exhausted": self._exhausted_limit is not None,
            "exhausted_limit": self._exhausted_limit,
            "stop_reason": (
                "provider_stall"
                if progress_timeout_stage is not None
                else (
                    (
                        "usage_unavailable"
                        if self._enforcement_enabled
                        else "telemetry_incomplete"
                    )
                    if (
                        not self._rollout_scan_complete
                        or not self._usage_accounting_complete
                    )
                    else (
                        "budget_exhausted"
                        if self._exhausted_limit is not None
                        else "within_budget"
                    )
                )
            ),
            "evaluation_classification": (
                "inconclusive"
                if self._enforcement_enabled
                and (
                    self._exhausted_limit is not None
                    or progress_timeout_stage is not None
                )
                else "not_applicable"
            ),
        }
