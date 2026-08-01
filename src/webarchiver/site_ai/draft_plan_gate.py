"""Rollback-only live gate for authored active crawl plans.

Draft packages do not yet have registered scripts, a package directory, or
``crawl_plans`` rows.  The gate creates those rows inside a gate-owned outer
transaction, then invokes the real :class:`PlanRunner`.  The only runtime
substitution is a draft-local route resolver; exception handling, slice
budgets, transaction settlement, and compare-and-swap scheduling all remain
the production implementation.

SQLite reuses the caller connection behind an owner SAVEPOINT and a separate
Session.  Other dialects use an independent Connection/root transaction.
PostgreSQL also creates a unique trial schema.  The owner transaction is
always rolled back, and the matching artifact namespace is always removed.

Reports contain fixed issue codes and counts only.  Authored URLs, database
values, filesystem paths, and exception messages never leave this module.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import signal
import threading
import time
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any, Callable

from sqlalchemy import event, func, inspect as sqlalchemy_inspect, text
from sqlalchemy.orm import Session

from webarchiver.application.crawl_plans import PlanRunner, parse_entrypoint
from webarchiver.db.enums import CaptureStatus, ScriptStatus
from webarchiver.db.identifiers import safe_sql_identifier
from webarchiver.db.models import (
    Artifact,
    CrawlerScript,
    CrawlPlan,
    GetCapture,
    GetUrl,
    PostCapture,
    PostUrl,
)
from webarchiver.db.session import (
    bind_trial_schema,
    configure_trial_session,
    ensure_savepoint_parent_transaction,
    reset_trial_schema,
)
from webarchiver.script_runtime.binding import ScriptRuntime
from webarchiver.script_runtime.loader import load_script_module
from webarchiver.script_runtime.plan_progress import bind_plan_progress
from webarchiver.script_runtime.routing import RoutedScript
from webarchiver.settings import get_settings
from webarchiver.site_ai.agent_lease import FinishArtifacts
from webarchiver.storage.factory import (
    build_artifact_storage,
    remove_trial_artifact_storage,
)


PROFILE = "webarchiver-draft-plan-gate-v1"
MAX_PLANS_ENV = "WEBARCHIVER_SITE_AI_DRAFT_PLAN_MAX_PLANS"
MAX_FETCHES_PER_PLAN_ENV = "WEBARCHIVER_SITE_AI_DRAFT_PLAN_MAX_FETCHES_PER_PLAN"
PLAN_TIMEOUT_SECONDS_ENV = "WEBARCHIVER_SITE_AI_DRAFT_PLAN_TIMEOUT_SECONDS"
TOTAL_TIMEOUT_SECONDS_ENV = "WEBARCHIVER_SITE_AI_DRAFT_PLAN_TOTAL_TIMEOUT_SECONDS"
DEFAULT_MAX_PLANS = 8
DEFAULT_MAX_FETCHES_PER_PLAN = 16
DEFAULT_PLAN_TIMEOUT_SECONDS = 120.0
DEFAULT_TOTAL_TIMEOUT_SECONDS = 300.0
MAX_CONTINUATION_SLICES = 2
MAX_PERIODIC_CYCLES = 2
MAX_SLICES_PER_PLAN = MAX_CONTINUATION_SLICES * MAX_PERIODIC_CYCLES
MAX_PROGRESS_ROWS_PER_TABLE = 8192
MEDIA_PREFIX_BYTES = 4096
MAX_MEDIA_JSON_CHARS = 1_048_576

GATE_ISSUE_CODES = frozenset(
    {
        "capability_policy_failed",
        "cursor_only_progress",
        "durable_cursor_not_read",
        "entrypoint_invalid",
        "entrypoint_missing",
        "execution_failed",
        "media_artifact_empty_or_unreadable",
        "media_artifact_is_html",
        "media_artifact_missing",
        "media_content_type_invalid",
        "nested_record_capture_unsupported",
        "no_effective_progress",
        "plan_count_exceeds_budget",
        "periodic_restart_failed",
        "rate_limited_without_progress",
        "sandbox_failed",
        "timed_out",
        "total_timeout",
        "unknown_entry",
        "url_only_progress",
    }
)
_PLAN_SUCCESS = frozenset({"completed", "rescheduled", "continued", "rate_limited"})
_CURSOR_FIELDS = frozenset(
    {
        "after",
        "before",
        "checkpoint",
        "continuation",
        "cursor",
        "etag",
        "has_more",
        "last_id",
        "last_page",
        "last_seen",
        "next",
        "next_page",
        "offset",
        "page",
        "page_no",
        "position",
        "retry",
        "since",
        "state",
        "token",
        "watermark",
    }
)
_IDENTITY_FIELDS = frozenset(
    {
        "canonical_url",
        "entity_id",
        "external_id",
        "record_key",
        "source_id",
        "source_url",
        "url",
    }
)
_TIME_FIELDS = frozenset(
    {
        "archived_at",
        "captured_at",
        "crawl_time",
        "fetched_at",
    }
)
_ARTIFACT_FIELDS = frozenset({"artifact_id", "artifact_ref", "artifact_refs"})
_MEDIA_APPLICATION_CONTENT_TYPES = frozenset(
    {
        "application/font-sfnt",
        "application/font-woff",
        "application/font-woff2",
        "application/ogg",
        "application/pdf",
        "application/vnd.ms-fontobject",
        "application/x-font-opentype",
        "application/x-font-truetype",
        "application/x-font-ttf",
        "application/x-font-woff",
    }
)
_VOLATILE_PROGRESS_TIME_FIELDS = frozenset(
    {
        *_TIME_FIELDS,
        "checked_at",
        "heartbeat_at",
        "last_checked_at",
        "last_fetched_at",
        "last_seen_at",
        "next_run_at",
        "retry_at",
        "run_at",
    }
)


class _DraftPlanWallTimeout(BaseException):
    pass


class _DraftPlanWatchdogUnavailable(BaseException):
    pass


class _DraftPlanSnapshotError(BaseException):
    pass


@dataclass(slots=True)
class DraftPlanResult:
    entry: str
    status: str = "failed"
    passed: bool = False
    fetches: int = 0
    capture_count: int = 0
    record_count: int = 0
    custom_write_rows: int = 0
    custom_mutation_rows: int = 0
    url_count: int = 0
    issues: list[str] = field(default_factory=list)
    budget_exhausted: bool = False
    slice_count: int = 0
    periodic_restart_required: bool = False
    periodic_restart_checked: bool = False
    periodic_restart_passed: bool | None = None
    periodic_restart_fetches: int = 0
    media_reference_count: int = 0
    media_valid_count: int = 0
    media_invalid_count: int = 0
    execution_error_kind: str | None = None
    failure_phase: str | None = None

    def to_json(self) -> dict[str, object]:
        return {
            "entry": self.entry,
            "status": self.status,
            "passed": self.passed,
            "fetches": self.fetches,
            "capture_count": self.capture_count,
            "record_count": self.record_count,
            "custom_write_rows": self.custom_write_rows,
            "custom_mutation_rows": self.custom_mutation_rows,
            "url_count": self.url_count,
            "issues": list(self.issues),
            "budget_exhausted": self.budget_exhausted,
            "slice_count": self.slice_count,
            "periodic_restart_required": self.periodic_restart_required,
            "periodic_restart_checked": self.periodic_restart_checked,
            "periodic_restart_passed": self.periodic_restart_passed,
            "periodic_restart_fetches": self.periodic_restart_fetches,
            "media_reference_count": self.media_reference_count,
            "media_valid_count": self.media_valid_count,
            "media_invalid_count": self.media_invalid_count,
            "execution_error_kind": self.execution_error_kind,
            "failure_phase": self.failure_phase,
        }


@dataclass(slots=True)
class _EntityEvidence:
    entity_rows: int = 0
    cursor_rows: int = 0
    capture_count: int = 0
    record_count: int = 0
    custom_write_rows: int = 0
    custom_mutation_rows: int = 0
    cursor_tables: set[str] = field(default_factory=set)

    @property
    def meaningful(self) -> bool:
        return bool(self.capture_count or self.record_count or self.entity_rows)


@dataclass(frozen=True, slots=True)
class _DurableProgressSnapshot:
    cursor_states: frozenset[tuple[str, str]] = frozenset()
    entity_states: frozenset[tuple[str, str, str]] = frozenset()
    media_states: frozenset[tuple[str, int]] = frozenset()


@dataclass(frozen=True, slots=True)
class _MediaEvidenceSummary:
    reference_count: int = 0
    valid_count: int = 0
    invalid_count: int = 0
    issues: frozenset[str] = frozenset()


class _DraftRouteResolver:
    """Resolve router.py against draft files and sandbox script identities."""

    def __init__(
        self,
        root: Path,
        *,
        script_ids: Mapping[str, int],
        route_script_id: int,
        module_loader: Callable[[str], ModuleType] = load_script_module,
    ) -> None:
        self.root = root
        self.script_ids = dict(script_ids)
        self.route_script_id = int(route_script_id)
        self.module_loader = module_loader
        self.router_path = (root / "router.py").resolve(strict=False)
        self._validated_scripts: set[Path] = set()

    def resolve(
        self,
        db: Session,
        url: str,
        *,
        route_script_id: int | None = None,
    ) -> RoutedScript:
        _ = db, route_script_id
        router = self.module_loader(str(self.router_path))
        route_url = getattr(router, "route_url", None)
        if not callable(route_url):
            raise RuntimeError("draft router has no route_url")
        selected = route_url(url)
        if not isinstance(selected, str) or selected not in self.script_ids:
            raise RuntimeError("draft router selected an undeclared crawler")
        script_path = (self.root / selected).resolve(strict=False)
        try:
            script_path.relative_to(self.root)
        except ValueError as exc:
            raise RuntimeError("draft router escaped the package") from exc
        if not script_path.is_file():
            raise RuntimeError("draft router selected a missing crawler")
        if script_path not in self._validated_scripts:
            if _capability_issues(script_path, role="crawler"):
                raise RuntimeError("crawler capability policy failed")
            self._validated_scripts.add(script_path)
        return RoutedScript(
            route_script_id=self.route_script_id,
            script_id=int(self.script_ids[selected]),
            script_path=script_path,
            module=self.module_loader(str(script_path)),
        )


class _DraftPlanRunner(PlanRunner):
    """PlanRunner with draft routing plus pre-commit evidence observation."""

    def __init__(
        self,
        *,
        root: Path,
        resolver: _DraftRouteResolver,
        settings: object,
        evidence: _EntityEvidence,
        plan_script_id: int,
    ) -> None:
        self._gate_settings = settings
        super().__init__(
            settings_provider=lambda: self._gate_settings,
            package_dir_for=lambda _script_id: root,
            script_root_provider=lambda: root,
        )
        self._draft_resolver = resolver
        self._evidence = evidence
        self._plan_script_id = int(plan_script_id)
        self._observed_tables: dict[tuple[str, int], bool] = {}
        self._artifact_ids: set[int] = set()

    def set_slice_fetch_limit(self, value: int) -> None:
        self._gate_settings = self._gate_settings.model_copy(
            update={"plan_max_fetches": max(1, int(value))}
        )

    @property
    def artifact_ids(self) -> frozenset[int]:
        return frozenset(self._artifact_ids)

    def _resolve_entrypoint(
        self,
        db: Session,
        plan: CrawlPlan,
        *,
        require_active: bool = True,
    ):
        function, runtime = super()._resolve_entrypoint(
            db,
            plan,
            require_active=require_active,
        )
        # This is the sole execution substitution. Do not inject a record
        # writer and do not change transaction_depth: record-producing routed
        # children must fail exactly as they currently do in production.
        runtime.route_resolver = self._draft_resolver
        return function, runtime

    def _commit(
        self,
        db: Session,
        *,
        runtime: ScriptRuntime | None = None,
    ) -> None:
        if runtime is not None:
            db.flush()
            artifact_ids = {
                *self._artifact_ids,
                *runtime.stored_artifacts.returned_ids,
            }
            pending = _EntityEvidence(
                capture_count=_successful_capture_count(
                    db,
                    runtime.persistence_uow.pending_platform_stores,
                ),
                record_count=len(runtime.record_uow.pending_records),
                custom_write_rows=runtime.custom_table_uow.write_rows,
                custom_mutation_rows=runtime.custom_table_uow.mutation_rows,
            )
            observed = dict(self._observed_tables)
            _observe_entity_tables(
                db,
                script_id=self._plan_script_id,
                evidence=pending,
                observed=observed,
                artifact_ids=frozenset(artifact_ids),
            )
        # Actual runtime proof + Session.commit/CAS settlement remain in the
        # production runner. The sandbox Session commit can release only its
        # join SAVEPOINT, never the gate-owned outer transaction.
        super()._commit(db, runtime=runtime)
        if runtime is not None:
            self._artifact_ids = artifact_ids
            self._observed_tables = observed
            self._evidence.entity_rows += pending.entity_rows
            self._evidence.cursor_rows += pending.cursor_rows
            self._evidence.capture_count += pending.capture_count
            self._evidence.record_count += pending.record_count
            self._evidence.custom_write_rows += pending.custom_write_rows
            self._evidence.custom_mutation_rows += pending.custom_mutation_rows
            self._evidence.cursor_tables.update(pending.cursor_tables)


@dataclass(slots=True)
class _Sandbox:
    db: Session
    schema_name: str
    connection: Any


def run_draft_plan_gate(
    db: Session,
    *,
    draft_root: str | Path,
    artifacts: FinishArtifacts | None = None,
    plans: Mapping[str, object] | None = None,
    apex_hostname: str,
    entries: Sequence[str] | None = None,
    total_timeout_seconds: float | None = None,
) -> dict[str, object]:
    """Execute every selected declaration through real PlanRunner semantics."""

    _ = apex_hostname
    root = Path(draft_root).expanduser().resolve(strict=False)
    declarations = dict(
        plans if plans is not None else (artifacts.plans if artifacts else {})
    )
    budget = _budget_summary(total_timeout_seconds=total_timeout_seconds)
    if not declarations:
        return {
            "profile": PROFILE,
            "status": "skipped",
            "passed": True,
            "issues": [],
            "plans": [],
            "budget": budget,
        }
    selected = list(declarations)
    if entries is not None:
        wanted = [str(item).strip() for item in entries if str(item).strip()]
        if not wanted or any(entry not in declarations for entry in wanted):
            return _terminal_report("unknown_entry", budget=budget)
        wanted_set = set(wanted)
        selected = [entry for entry in declarations if entry in wanted_set]
    if len(selected) > int(budget["max_plans"]):
        return _terminal_report("plan_count_exceeds_budget", budget=budget)

    scripts = tuple(
        artifacts.scripts if artifacts is not None else _numbered_scripts(root)
    )
    results: list[DraftPlanResult] = []
    sandbox_failed = False
    started = time.monotonic()
    deadline = started + float(budget["total_timeout_seconds"])
    try:
        # ProxyEndpoint is host-owned and not present in the PostgreSQL trial
        # schema. Resolve it read-only before entering the isolated search path.
        from webarchiver.site_ai.draft_live_gate import resolve_pool_proxy_url

        proxy_url = resolve_pool_proxy_url(db)
        with _isolated_sandbox(db) as sandbox:
            if _capability_issues(root / "router.py", role="router"):
                results = [
                    _failed_result(entry, "capability_policy_failed")
                    for entry in selected
                ]
            else:
                plan_script_id, crawler_ids = _register_draft_scripts(
                    sandbox.db,
                    root=root,
                    scripts=scripts,
                )
                resolver = _DraftRouteResolver(
                    root,
                    script_ids=crawler_ids,
                    route_script_id=plan_script_id,
                )
                for entry in selected:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        timed_out = _failed_result(entry, "total_timeout")
                        timed_out.status = "timed_out"
                        results.append(timed_out)
                        continue
                    with _isolated_plan_frame(
                        sandbox.db,
                        sandbox.connection,
                    ):
                        results.append(
                            _run_registered_plan(
                                sandbox.db,
                                root=root,
                                entry=entry,
                                declaration=declarations[entry],
                                resolver=resolver,
                                plan_script_id=plan_script_id,
                                proxy_url=proxy_url,
                                max_fetches=int(budget["max_fetches_per_plan"]),
                                max_total_fetches=int(
                                    budget["max_total_fetches_per_plan"]
                                ),
                                max_seconds=min(
                                    float(budget["max_seconds_per_plan"]),
                                    remaining,
                                ),
                            )
                        )
    except BaseException:
        sandbox_failed = True
        if not results:
            results = [_failed_result(entry, "sandbox_failed") for entry in selected]

    for item in results:
        bounded_issues = {
            issue if issue in GATE_ISSUE_CODES else "sandbox_failed"
            for issue in item.issues
        }
        if "sandbox_failed" in bounded_issues:
            item.passed = False
            item.status = "failed"
        item.issues = sorted(bounded_issues)
    passed = (
        not sandbox_failed
        and len(results) == len(selected)
        and all(item.passed for item in results)
    )
    issues = {issue for item in results for issue in item.issues}
    if sandbox_failed or len(results) != len(selected):
        issues.add("sandbox_failed")
    return {
        "profile": PROFILE,
        "status": "ok" if passed else "failed",
        "passed": passed,
        "issues": sorted(issues),
        "plans": [item.to_json() for item in results],
        "budget": {
            **budget,
            "elapsed_seconds": round(max(0.0, time.monotonic() - started), 6),
            "executed_plan_count": len(results),
        },
    }


def _run_registered_plan(
    db: Session,
    *,
    root: Path,
    entry: str,
    declaration: object,
    resolver: _DraftRouteResolver,
    plan_script_id: int,
    proxy_url: str | None,
    max_fetches: int,
    max_total_fetches: int,
    max_seconds: float,
) -> DraftPlanResult:
    result = DraftPlanResult(entry=entry)
    try:
        module_file, _function_name = parse_entrypoint(entry)
    except Exception:
        result.issues.append("entrypoint_invalid")
        return result
    if module_file != "plans.py":
        result.issues.append("entrypoint_invalid")
        return result
    plan_path = (root / module_file).resolve(strict=False)
    if not plan_path.is_file():
        result.issues.append("entrypoint_missing")
        return result
    if _capability_issues(plan_path, role="plans"):
        result.issues.append("capability_policy_failed")
        return result

    try:
        settings, run_seconds, no_progress_seconds = _gate_settings(
            declaration,
            max_fetches=max_fetches,
            max_seconds=max_seconds,
        )
        interval = _interval_seconds(declaration)
    except (TypeError, ValueError):
        result.issues.append("entrypoint_invalid")
        return result
    plan_id = _unique_sandbox_id(db, CrawlPlan)
    db.add(
        CrawlPlan(
            id=plan_id,
            route_script_id=plan_script_id,
            entrypoint=entry,
            interval_seconds=interval,
            status="active",
            next_run_at=datetime.now(UTC),
            consecutive_failures=0,
        )
    )
    db.flush()
    # Place platform setup outside PlanRunner's next joined transaction. Its
    # failure rollback must not erase the row needed by _settle_failure.
    db.commit()

    result.periodic_restart_required = interval is not None
    url_before = _url_row_count(db)
    evidence = _EntityEvidence()
    runner = _DraftPlanRunner(
        root=root,
        resolver=resolver,
        settings=settings,
        evidence=evidence,
        plan_script_id=plan_script_id,
    )
    outcomes: list[Any] = []
    stalled_continuation = False
    periodic_restart_failed = False
    execution_phase = "initial"
    media_summary = _MediaEvidenceSummary()
    timed_out = False
    from webarchiver.capture.proxy_context import use_capture_proxy
    from webarchiver.script_runtime.custom_tables import (
        bind_custom_table_read_observer,
    )

    read_tables: set[str] = set()

    def run_slice(
        *,
        require_due: bool = False,
        now: datetime | None = None,
    ) -> Any | None:
        nonlocal execution_phase
        consumed = sum(int(item.fetches or 0) for item in outcomes)
        remaining = max(0, int(max_total_fetches) - consumed)
        if remaining <= 0 or len(outcomes) >= MAX_SLICES_PER_PLAN:
            return None
        runner.set_slice_fetch_limit(min(int(max_fetches), remaining))
        outcome = runner.run_plan_id(
            db,
            plan_id,
            require_due=require_due,
            now=now,
        )
        outcomes.append(outcome)
        if outcome.status not in _PLAN_SUCCESS:
            result.execution_error_kind = _execution_error_kind(outcome.error)
            result.failure_phase = execution_phase
        return outcome

    def run_cycle(
        *,
        require_due: bool = False,
        now: datetime | None = None,
    ) -> tuple[Any | None, bool]:
        first = run_slice(require_due=require_due, now=now)
        if first is None or first.status != "continued":
            return first, False
        before = _durable_progress_snapshot(
            db,
            script_id=plan_script_id,
            artifact_ids=runner.artifact_ids,
        )
        second = run_slice()
        if second is None:
            return first, True
        after = _durable_progress_snapshot(
            db,
            script_id=plan_script_id,
            artifact_ids=runner.artifact_ids,
        )
        stalled = (
            second.status == "continued"
            and not _has_durable_continuation_progress(before, after)
        )
        return second, stalled

    try:
        with use_capture_proxy(proxy_url), bind_custom_table_read_observer(
            read_tables.add
        ), _hard_wall_watchdog(
            run_seconds,
            no_progress_seconds=no_progress_seconds,
        ) as watchdog, bind_plan_progress(
            (lambda _kind: watchdog()) if watchdog is not None else None
        ):
            first_cycle, first_cycle_stalled = run_cycle()
            stalled_continuation = first_cycle_stalled
            if (
                interval is not None
                and first_cycle is not None
                and first_cycle.status in {"completed", "rescheduled"}
            ):
                scheduled_plan = (
                    db.query(CrawlPlan)
                    .populate_existing()
                    .filter(CrawlPlan.id == plan_id)
                    .one_or_none()
                )
                due_at = (
                    scheduled_plan.next_run_at
                    if scheduled_plan is not None
                    and scheduled_plan.status == "active"
                    else None
                )
                periodic_start = len(outcomes)
                capture_before = evidence.capture_count
                if due_at is None:
                    periodic_restart_failed = True
                    result.periodic_restart_passed = False
                else:
                    # Advance scheduler time to the production-set due instant;
                    # do not force, re-arm, or rewrite authored terminal state.
                    execution_phase = "periodic_restart"
                    periodic_cycle, periodic_cycle_stalled = run_cycle(
                        require_due=True,
                        now=due_at,
                    )
                    result.periodic_restart_checked = periodic_cycle is not None
                    result.periodic_restart_fetches = sum(
                        int(item.fetches or 0) for item in outcomes[periodic_start:]
                    )
                    periodic_activity = bool(
                        result.periodic_restart_fetches > 0
                        or evidence.capture_count > capture_before
                    )
                    result.periodic_restart_passed = bool(
                        periodic_cycle is not None
                        and periodic_cycle.status in _PLAN_SUCCESS
                        and periodic_activity
                        and not periodic_cycle_stalled
                    )
                    periodic_restart_failed = (
                        result.periodic_restart_passed is not True
                    )
                    stalled_continuation = bool(
                        stalled_continuation or periodic_cycle_stalled
                    )
            media_summary = _media_evidence_summary(
                db,
                script_id=plan_script_id,
                artifact_ids=runner.artifact_ids,
            )
    except _DraftPlanWallTimeout:
        timed_out = True
    except _DraftPlanWatchdogUnavailable:
        result.issues.append("sandbox_failed")
    except _DraftPlanSnapshotError:
        result.issues.append("sandbox_failed")
    except BaseException as exc:
        result.execution_error_kind = _execution_error_kind_from_exception(exc)
        result.failure_phase = execution_phase
        result.issues.append("execution_failed")

    try:
        url_after = _url_row_count(db)
    except Exception:
        url_after = url_before
    result.url_count = max(0, url_after - url_before)
    result.capture_count = evidence.capture_count
    result.record_count = evidence.record_count
    result.custom_write_rows = evidence.custom_write_rows
    result.custom_mutation_rows = evidence.custom_mutation_rows
    result.slice_count = len(outcomes)
    result.fetches = sum(int(item.fetches or 0) for item in outcomes)
    result.budget_exhausted = any(item.status == "continued" for item in outcomes)
    result.media_reference_count = media_summary.reference_count
    result.media_valid_count = media_summary.valid_count
    result.media_invalid_count = media_summary.invalid_count

    if timed_out:
        result.status = "timed_out"
        result.issues = ["timed_out"]
        return result
    if not outcomes:
        if not result.issues:
            result.issues.append("execution_failed")
        return result
    if result.issues:
        result.status = "failed"
        return result

    outcome = outcomes[-1]
    result.status = (
        "completed" if outcome.status in {"completed", "rescheduled"} else outcome.status
    )
    if outcome.status not in _PLAN_SUCCESS:
        result.status = "failed"
        result.issues.append(_outcome_issue(outcome.error))
        return result
    if stalled_continuation:
        result.status = "no_effective_progress"
        result.issues.append("no_effective_progress")
        return result
    if periodic_restart_failed:
        result.status = "no_effective_progress"
        result.issues.append("periodic_restart_failed")
        return result
    if media_summary.issues:
        result.status = "no_effective_progress"
        result.issues.extend(sorted(media_summary.issues))
        return result
    if (
        interval is not None
        and evidence.cursor_tables
        and evidence.cursor_tables.isdisjoint(read_tables)
    ):
        result.status = "no_effective_progress"
        result.issues.append("durable_cursor_not_read")
    if not evidence.meaningful:
        result.status = "no_effective_progress"
        if result.url_count > 0:
            result.issues.append("url_only_progress")
        elif evidence.cursor_rows > 0 or evidence.custom_write_rows > 0:
            result.issues.append("cursor_only_progress")
        if outcome.status == "rate_limited":
            result.issues.append("rate_limited_without_progress")
        elif not result.issues:
            result.issues.append("no_effective_progress")
        return result
    if result.issues:
        return result
    result.passed = True
    return result


def _register_draft_scripts(
    db: Session,
    *,
    root: Path,
    scripts: Sequence[str],
) -> tuple[int, dict[str, int]]:
    plan_path = (root / "plans.py").resolve(strict=False)
    plan_id = _unique_sandbox_id(db, CrawlerScript)
    rows = [
        CrawlerScript(
            id=plan_id,
            script_path=str(plan_path),
            status=ScriptStatus.ACTIVE,
            is_active=True,
        )
    ]
    crawler_ids: dict[str, int] = {}
    for script in scripts:
        path = (root / script).resolve(strict=False)
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise ValueError("draft crawler escaped package") from exc
        if not path.is_file():
            raise ValueError("draft crawler is missing")
        script_id = _unique_sandbox_id(db, CrawlerScript, reserved={row.id for row in rows})
        crawler_ids[str(script)] = script_id
        rows.append(
            CrawlerScript(
                id=script_id,
                script_path=str(path),
                status=ScriptStatus.ACTIVE,
                is_active=True,
            )
        )
    db.add_all(rows)
    db.flush()
    db.commit()
    return plan_id, crawler_ids


@contextmanager
def _isolated_sandbox(caller_db: Session) -> Iterator[_Sandbox]:
    """Yield a Session whose commits cannot cross the owner transaction."""

    bind = caller_db.get_bind()
    if bind is None:
        raise RuntimeError("draft plan gate requires a bound Session")
    dialect = bind.dialect.name
    schema_name = safe_sql_identifier(
        f"trial_draft_plan_{uuid.uuid4().hex[:20]}"
    )
    sandbox_db: Session | None = None
    connection = None
    owner = None
    token = None
    owns_connection = False
    settlement_error: BaseException | None = None
    try:
        if dialect == "sqlite":
            ensure_savepoint_parent_transaction(caller_db)
            connection = caller_db.connection()
            owner = connection.begin_nested()
            # TrialAwareSession would issue PostgreSQL-only SET LOCAL on every
            # SQLite transaction begin, so use a plain Session here.
            sandbox_db = Session(
                bind=connection,
                autoflush=False,
                expire_on_commit=False,
                join_transaction_mode="create_savepoint",
            )
        else:
            engine = getattr(bind, "engine", bind)
            connection = engine.connect()
            owns_connection = True
            owner = connection.begin()
            sandbox_db = Session(
                bind=connection,
                autoflush=False,
                expire_on_commit=False,
                join_transaction_mode="create_savepoint",
            )
            if dialect == "postgresql":
                configure_trial_session(sandbox_db, schema_name)
                # The shared TrialAwareSession hook intentionally pins normal
                # trials to the trial schema only.  This gate also needs its
                # rollback-only CrawlerScript/CrawlPlan sentinels from public,
                # so install a narrower per-Session hook that restores the
                # exact fallback after every internal PlanRunner commit.
                event.listen(
                    sandbox_db,
                    "after_begin",
                    _draft_plan_search_path_listener(schema_name),
                )
        token = bind_trial_schema(schema_name)
        if dialect == "postgresql":
            from webarchiver.route_packages.trial_staging import (
                RoutePackageTrialStaging,
            )

            RoutePackageTrialStaging().create_trial_schema(sandbox_db, schema_name)
            # Core mutable rows resolve into the trial schema; host-owned
            # CrawlerScript/CrawlPlan setup resolves to public but is still
            # protected by the independent outer transaction.
            sandbox_db.execute(
                text(f"SET LOCAL search_path TO {schema_name}, public")
            )
        yield _Sandbox(
            db=sandbox_db,
            schema_name=schema_name,
            connection=connection,
        )
    finally:
        if sandbox_db is not None:
            try:
                sandbox_db.close()
            except BaseException as exc:
                settlement_error = exc
        if owner is not None:
            if not owner.is_active:
                settlement_error = settlement_error or RuntimeError(
                    "draft plan sandbox owner transaction ended unexpectedly"
                )
            else:
                try:
                    owner.rollback()
                except BaseException as exc:
                    settlement_error = settlement_error or exc
        if token is not None:
            reset_trial_schema(token)
        try:
            remove_trial_artifact_storage(schema_name)
        except BaseException as exc:
            settlement_error = settlement_error or exc
        if owns_connection and connection is not None:
            try:
                connection.close()
            except BaseException as exc:
                settlement_error = settlement_error or exc
        if settlement_error is not None:
            raise settlement_error


def _draft_plan_search_path_listener(
    schema_name: str,
) -> Callable[[Session, Any, Any], None]:
    schema = safe_sql_identifier(schema_name)
    statement = text(f"SET LOCAL search_path TO {schema}, public")

    def pin_search_path(
        _session: Session,
        _transaction: Any,
        connection: Any,
    ) -> None:
        connection.execute(statement)

    return pin_search_path


@contextmanager
def _isolated_plan_frame(db: Session, connection: Any) -> Iterator[None]:
    """Give each entry a clean frame beneath the gate-owned transaction."""

    frame = connection.begin_nested()
    settlement_error: BaseException | None = None
    try:
        yield
    finally:
        try:
            db.rollback()
        except BaseException as exc:
            settlement_error = exc
        if not frame.is_active:
            settlement_error = settlement_error or RuntimeError(
                "draft plan frame transaction ended unexpectedly"
            )
        else:
            try:
                frame.rollback()
            except BaseException as exc:
                settlement_error = settlement_error or exc
        if settlement_error is not None:
            raise settlement_error


def _observe_entity_tables(
    db: Session,
    *,
    script_id: int,
    evidence: _EntityEvidence,
    observed: dict[tuple[str, int], bool],
    artifact_ids: frozenset[int],
) -> None:
    for table_name, row in _custom_table_rows(
        db,
        script_id=script_id,
        row_limit=MAX_PROGRESS_ROWS_PER_TABLE,
        strict=True,
    ):
        row_id = row.get("id")
        identity = (table_name, int(row_id)) if isinstance(row_id, int) else None
        is_entity = _is_entity_row(row, artifact_ids=artifact_ids)
        if identity is not None:
            previous = observed.get(identity)
            if previous is not None:
                if previous is False and is_entity:
                    observed[identity] = True
                    evidence.entity_rows += 1
                continue
            observed[identity] = is_entity
        if is_entity:
            evidence.entity_rows += 1
        else:
            evidence.cursor_rows += 1
            if _is_cursor_state_row(table_name, row):
                evidence.cursor_tables.add(table_name)


def _custom_table_rows(
    db: Session,
    *,
    script_id: int,
    row_limit: int,
    strict: bool = False,
) -> Iterator[tuple[str, Mapping[str, Any]]]:
    """Yield bounded rows from tables owned by one draft plan script."""

    try:
        bind = db.get_bind()
        if bind is None:
            raise _DraftPlanSnapshotError(
                "draft plan progress snapshot has no database bind"
            )
        inspector = sqlalchemy_inspect(db.connection())
    except _DraftPlanSnapshotError:
        if strict:
            raise
        return
    except Exception as exc:
        if strict:
            raise _DraftPlanSnapshotError(
                "draft plan progress snapshot could not inspect the database"
            ) from exc
        return
    dialect = bind.dialect.name
    schema = (
        str(db.info.get("webarchiver_trial_schema"))
        if dialect == "postgresql"
        else None
    )
    prefix = f"wa_custom_{int(script_id)}_"
    try:
        tables = inspector.get_table_names(schema=schema)
    except Exception as exc:
        if strict:
            raise _DraftPlanSnapshotError(
                "draft plan progress snapshot could not enumerate tables"
            ) from exc
        return
    owned_tables = sorted(name for name in tables if name.startswith(prefix))
    if strict and len(owned_tables) > 64:
        raise _DraftPlanSnapshotError(
            "draft plan progress snapshot table limit exceeded"
        )
    preparer = bind.dialect.identifier_preparer
    bounded_limit = max(1, min(int(row_limit), MAX_PROGRESS_ROWS_PER_TABLE))
    for table_name in owned_tables[:64]:
        quoted_table = preparer.quote(table_name)
        target = (
            f"{preparer.quote_schema(schema)}.{quoted_table}"
            if schema
            else quoted_table
        )
        try:
            rows = list(
                db.execute(
                    text(
                        f"SELECT * FROM {target} ORDER BY id "
                        f"LIMIT {bounded_limit + int(strict)}"
                    )
                ).mappings()
            )
        except Exception as exc:
            if strict:
                raise _DraftPlanSnapshotError(
                    "draft plan progress snapshot could not read a custom table"
                ) from exc
            continue
        if strict and len(rows) > bounded_limit:
            raise _DraftPlanSnapshotError(
                "draft plan progress snapshot row limit exceeded"
            )
        for row in rows:
            yield table_name, row


def _media_evidence_summary(
    db: Session,
    *,
    script_id: int,
    artifact_ids: frozenset[int],
) -> _MediaEvidenceSummary:
    """Cross-check entity media claims against current-run physical Artifacts.

    Artifact rows intentionally have no MIME column, so the authored entity
    reference is the only durable type claim.  The gate accepts that claim only
    when the current run returned the id and bounded storage bytes prove a
    readable, non-HTML payload.
    """

    claims: dict[int, set[str]] = {}
    for _table_name, row in _custom_table_rows(
        db,
        script_id=script_id,
        row_limit=MAX_PROGRESS_ROWS_PER_TABLE,
        strict=True,
    ):
        if not _has_entity_identity_and_crawl_time(row):
            continue
        for artifact_id, content_types in _referenced_media_claims(row).items():
            claims.setdefault(artifact_id, set()).update(content_types)
    if not claims:
        return _MediaEvidenceSummary()

    try:
        rows = (
            db.query(Artifact)
            .filter(Artifact.id.in_(sorted(claims)))
            .all()
        )
    except Exception as exc:
        raise _DraftPlanSnapshotError(
            "draft plan media snapshot could not read Artifact rows"
        ) from exc
    artifacts = {int(row.id): row for row in rows}
    try:
        storage = build_artifact_storage()
    except Exception:
        storage = None

    valid_count = 0
    issues: set[str] = set()
    for artifact_id, content_types in claims.items():
        artifact = artifacts.get(artifact_id)
        if (
            artifact_id not in artifact_ids
            or artifact is None
            or bool(getattr(artifact, "is_deleted", False))
        ):
            issues.add("media_artifact_missing")
            continue
        if not content_types or any(
            not _is_media_content_type(item) for item in content_types
        ):
            issues.add("media_content_type_invalid")
            continue
        size_bytes = getattr(artifact, "size_bytes", None)
        if (
            isinstance(size_bytes, bool)
            or not isinstance(size_bytes, int)
            or size_bytes <= 0
        ):
            issues.add("media_artifact_empty_or_unreadable")
            continue
        reader = getattr(storage, "get_bytes_prefix", None)
        try:
            prefix = (
                reader(artifact.storage_path, MEDIA_PREFIX_BYTES)
                if callable(reader)
                else b""
            )
        except Exception:
            prefix = b""
        payload = (
            bytes(prefix)[:MEDIA_PREFIX_BYTES]
            if isinstance(prefix, (bytes, bytearray, memoryview))
            else b""
        )
        if not payload:
            issues.add("media_artifact_empty_or_unreadable")
            continue
        if _looks_like_html(payload):
            issues.add("media_artifact_is_html")
            continue
        valid_count += 1
    return _MediaEvidenceSummary(
        reference_count=len(claims),
        valid_count=valid_count,
        invalid_count=len(claims) - valid_count,
        issues=frozenset(issues),
    )


def _referenced_media_claims(value: object) -> dict[int, frozenset[str]]:
    claims: dict[int, set[str]] = {}

    def collect(
        item: object,
        *,
        reference_context: bool = False,
        inherited_types: frozenset[str] = frozenset(),
    ) -> None:
        if isinstance(item, int) and not isinstance(item, bool):
            if reference_context and item > 0:
                claims.setdefault(item, set()).update(inherited_types)
            return
        if isinstance(item, str):
            encoded = item.strip()
            if (
                1 < len(encoded) <= MAX_MEDIA_JSON_CHARS
                and encoded[0] in "[{"
                and encoded[-1] in "]}"
            ):
                try:
                    decoded = json.loads(encoded)
                except (TypeError, ValueError):
                    return
                if isinstance(decoded, (Mapping, Sequence)) and not isinstance(
                    decoded,
                    (str, bytes, bytearray, memoryview),
                ):
                    collect(
                        decoded,
                        reference_context=reference_context,
                        inherited_types=inherited_types,
                    )
            return
        if isinstance(item, Mapping):
            local_types = {
                str(child).strip()
                for raw_name, child in list(item.items())[:128]
                if _is_content_type_field(_field_leaf(raw_name))
                and isinstance(child, str)
                and child.strip()
            }
            effective_types = frozenset(local_types) or inherited_types
            for raw_name, child in list(item.items())[:128]:
                name = _field_leaf(raw_name)
                collect(
                    child,
                    reference_context=(
                        reference_context
                        or name in _ARTIFACT_FIELDS
                        or name.endswith("_artifact_id")
                    ),
                    inherited_types=effective_types,
                )
            return
        if isinstance(item, Sequence) and not isinstance(
            item,
            (str, bytes, bytearray, memoryview),
        ):
            for child in list(item)[:512]:
                collect(
                    child,
                    reference_context=reference_context,
                    inherited_types=inherited_types,
                )

    collect(value)
    return {
        artifact_id: frozenset(content_types)
        for artifact_id, content_types in claims.items()
    }


def _is_content_type_field(name: str) -> bool:
    return name in {"content_type", "media_type", "mime_type"} or name.endswith(
        ("_content_type", "_media_type", "_mime_type")
    )


def _is_media_content_type(value: object) -> bool:
    essence = str(value or "").split(";", 1)[0].strip().casefold()
    return essence.startswith(("image/", "audio/", "video/", "font/")) or (
        essence in _MEDIA_APPLICATION_CONTENT_TYPES
    )


def _looks_like_html(value: bytes) -> bool:
    sample = value[:MEDIA_PREFIX_BYTES].lstrip().lower()
    return any(
        marker in sample
        for marker in (b"<!doctype html", b"<html", b"<head", b"<body", b"<script")
    )


def _durable_progress_snapshot(
    db: Session,
    *,
    script_id: int,
    artifact_ids: frozenset[int],
) -> _DurableProgressSnapshot:
    """Fingerprint authored state while ignoring volatile persistence identities."""

    cursor_states: set[tuple[str, str]] = set()
    entity_states: set[tuple[str, str, str]] = set()
    referenced_artifact_ids: set[int] = set()
    for table_name, row in _custom_table_rows(
        db,
        script_id=script_id,
        row_limit=MAX_PROGRESS_ROWS_PER_TABLE,
        strict=True,
    ):
        if _is_entity_row(row, artifact_ids=artifact_ids):
            identity = _entity_progress_identity(row)
            entity_states.add(
                (
                    table_name,
                    identity,
                    _progress_fingerprint(row),
                )
            )
            referenced_artifact_ids.update(
                _referenced_artifact_ids(row, allowed=artifact_ids)
            )
        elif _is_cursor_state_row(table_name, row):
            cursor_states.add((table_name, _progress_fingerprint(row)))

    try:
        artifacts = (
            db.query(Artifact.content_hash, Artifact.size_bytes)
            .filter(Artifact.id.in_(sorted(referenced_artifact_ids)))
            .all()
            if referenced_artifact_ids
            else ()
        )
    except Exception as exc:
        raise _DraftPlanSnapshotError(
            "draft plan progress snapshot could not read Artifact identities"
        ) from exc
    media_states = frozenset(
        (str(content_hash), int(size_bytes))
        for content_hash, size_bytes in artifacts
    )
    return _DurableProgressSnapshot(
        cursor_states=frozenset(cursor_states),
        entity_states=frozenset(entity_states),
        media_states=media_states,
    )


def _has_durable_continuation_progress(
    before: _DurableProgressSnapshot,
    after: _DurableProgressSnapshot,
) -> bool:
    return bool(
        after.cursor_states != before.cursor_states
        or after.entity_states - before.entity_states
        or after.media_states - before.media_states
    )


def _entity_progress_identity(row: Mapping[str, Any]) -> str:
    values = {
        _field_leaf(name): value
        for name, value in row.items()
        if _value_present(value)
        and (
            _field_leaf(name) in _IDENTITY_FIELDS
            or (_field_leaf(name) != "id" and _field_leaf(name).endswith("_id"))
        )
    }
    return _progress_fingerprint(values)


def _is_cursor_state_row(table_name: str, row: Mapping[str, Any]) -> bool:
    fields = {_field_leaf(name) for name in row if _field_leaf(name) != "id"}
    cursor_suffixes = (
        "_checkpoint",
        "_cursor",
        "_index",
        "_offset",
        "_page",
        "_page_no",
        "_page_number",
        "_position",
        "_token",
        "_watermark",
    )
    if any(
        name in _CURSOR_FIELDS or name.endswith(cursor_suffixes) for name in fields
    ):
        return True
    logical_name = str(table_name).casefold()
    return logical_name.endswith(("_checkpoint", "_cursor", "_progress", "_state"))


def _progress_fingerprint(value: object) -> str:
    normalized = _progress_value(value, root=True)
    encoded = json.dumps(
        normalized,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _progress_value(value: object, *, root: bool = False) -> object:
    """Remove fields whose churn cannot prove authored continuation progress."""

    if isinstance(value, Mapping):
        normalized: dict[str, object] = {}
        for raw_name, item in value.items():
            name = _field_leaf(raw_name)
            if (
                (root and name == "id")
                or name in _VOLATILE_PROGRESS_TIME_FIELDS
                or name in _ARTIFACT_FIELDS
            ):
                continue
            normalized[str(raw_name)] = _progress_value(item)
        return normalized
    if isinstance(value, Sequence) and not isinstance(
        value,
        (str, bytes, bytearray, memoryview),
    ):
        return [_progress_value(item) for item in value]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        payload = bytes(value)
        return {
            "bytes": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
        }
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return {"type": type(value).__name__, "value": str(value)}


def _referenced_artifact_ids(
    value: object,
    *,
    allowed: frozenset[int],
) -> frozenset[int]:
    found: set[int] = set()

    def collect(item: object, *, reference_context: bool = False) -> None:
        if isinstance(item, int) and not isinstance(item, bool):
            if reference_context and item in allowed:
                found.add(item)
            return
        if isinstance(item, Mapping):
            for raw_name, child in list(item.items())[:128]:
                name = _field_leaf(raw_name)
                collect(
                    child,
                    reference_context=reference_context or name in _ARTIFACT_FIELDS,
                )
            return
        if isinstance(item, Sequence) and not isinstance(
            item,
            (str, bytes, bytearray, memoryview),
        ):
            for child in list(item)[:512]:
                collect(child, reference_context=reference_context)

    collect(value)
    return frozenset(found)


def _is_entity_row(
    row: Mapping[str, Any],
    *,
    artifact_ids: frozenset[int] = frozenset(),
) -> bool:
    """Require identity + capture time + semantic content/artifact payload."""

    if not isinstance(row, Mapping) or not row:
        return False
    populated = {
        _field_leaf(name): value
        for name, value in row.items()
        if _value_present(value)
    }
    if not _has_entity_identity_and_crawl_time(row, populated=populated):
        return False
    artifact = any(
        name in _ARTIFACT_FIELDS
        and _contains_artifact_id(value, artifact_ids)
        for name, value in populated.items()
    )
    content = any(_is_content_field(name) for name in populated)
    return content or artifact


def _has_entity_identity_and_crawl_time(
    row: Mapping[str, Any],
    *,
    populated: Mapping[str, object] | None = None,
) -> bool:
    if not isinstance(row, Mapping) or not row:
        return False
    values = dict(populated) if populated is not None else {
        _field_leaf(name): value
        for name, value in row.items()
        if _value_present(value)
    }
    identity = any(
        name in _IDENTITY_FIELDS or (name != "id" and name.endswith("_id"))
        for name in values
    )
    timestamp = any(
        name in _TIME_FIELDS and _is_crawl_time(value)
        for name, value in values.items()
    )
    return identity and timestamp


def _is_crawl_time(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _contains_artifact_id(value: object, artifact_ids: frozenset[int]) -> bool:
    if not artifact_ids:
        return False
    if isinstance(value, int) and not isinstance(value, bool):
        return value in artifact_ids
    if isinstance(value, Mapping):
        for raw_name, item in list(value.items())[:64]:
            if _field_leaf(raw_name) == "artifact_id":
                if (
                    isinstance(item, int)
                    and not isinstance(item, bool)
                    and item in artifact_ids
                ):
                    return True
                continue
            if isinstance(item, (Mapping, Sequence)) and not isinstance(
                item,
                (str, bytes, bytearray, memoryview),
            ) and _contains_artifact_id(item, artifact_ids):
                return True
        return False
    if isinstance(value, Sequence) and not isinstance(
        value,
        (str, bytes, bytearray, memoryview),
    ):
        return any(
            _contains_artifact_id(item, artifact_ids) for item in list(value)[:64]
        )
    return False


def _is_content_field(name: str) -> bool:
    if (
        name in _CURSOR_FIELDS
        or name == "id"
        or name in _IDENTITY_FIELDS
        or name in _TIME_FIELDS
        or name in _ARTIFACT_FIELDS
        or name.endswith("_at")
        or name.endswith("_id")
        or name.endswith("_url")
        or name.endswith("_cursor")
        or name.endswith("_token")
    ):
        return False
    return True


def _field_leaf(value: object) -> str:
    return str(value or "").strip().casefold().rsplit(".", 1)[-1]


def _value_present(value: object) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (bytes, bytearray, memoryview, Sequence, Mapping)):
        return bool(value)
    return True


def _gate_settings(
    declaration: object,
    *,
    max_fetches: int,
    max_seconds: float,
) -> tuple[object, float, float | None]:
    settings = get_settings()
    maximum = min(float(settings.plan_max_seconds), float(max_seconds))
    max_run = declaration.get("max_run_seconds") if isinstance(declaration, Mapping) else None
    no_progress = (
        declaration.get("no_progress_seconds")
        if isinstance(declaration, Mapping)
        else None
    )
    from webarchiver.application.plan_process import limits_from_settings

    limits = limits_from_settings(
        settings,
        timeout_seconds=None if max_run is None else float(max_run),
        no_progress_timeout_seconds=(
            None if no_progress is None else float(no_progress)
        ),
    )
    run_seconds = min(maximum, float(limits.timeout_seconds))
    no_progress_seconds = limits.no_progress_timeout_seconds
    if no_progress_seconds is not None:
        no_progress_seconds = min(float(no_progress_seconds), run_seconds)
    gate_settings = settings.model_copy(
        update={
            "plan_max_fetches": min(int(settings.plan_max_fetches), int(max_fetches)),
            "plan_max_seconds": max(0.001, run_seconds),
        }
    )
    return gate_settings, max(0.001, run_seconds), no_progress_seconds


@contextmanager
def _hard_wall_watchdog(
    max_seconds: float,
    *,
    no_progress_seconds: float | None,
):
    supported = bool(
        threading.current_thread() is threading.main_thread()
        and hasattr(signal, "SIGALRM")
        and hasattr(signal, "setitimer")
        and hasattr(signal, "ITIMER_REAL")
    )
    if not supported or signal.getitimer(signal.ITIMER_REAL)[0] > 0:
        # Running generated code without a hard wall would turn a configured
        # budget into a best-effort hint.  Fail closed when this process cannot
        # own the watchdog instead of risking an unbounded validation turn.
        raise _DraftPlanWatchdogUnavailable()
    previous_handler = signal.getsignal(signal.SIGALRM)
    deadline = time.monotonic() + float(max_seconds)

    def expired(_signum, _frame) -> None:
        raise _DraftPlanWallTimeout()

    def arm() -> None:
        delay = max(0.001, deadline - time.monotonic())
        if no_progress_seconds is not None:
            delay = min(delay, float(no_progress_seconds))
        signal.setitimer(signal.ITIMER_REAL, delay)

    signal.signal(signal.SIGALRM, expired)
    arm()
    try:
        yield arm
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0.0)
        signal.signal(signal.SIGALRM, previous_handler)


def _outcome_issue(error: str | None) -> str:
    bounded = str(error or "")
    error_type = bounded.partition(":")[0]
    if error_type == "NestedCaptureRecordError":
        return "nested_record_capture_unsupported"
    if (
        error_type == "RuntimeError"
        and "record-producing capture has no platform record writer" in bounded
    ):
        return "nested_record_capture_unsupported"
    if error_type == "PlanEntrypointError":
        return "entrypoint_invalid"
    return "execution_failed"


_EXECUTION_ERROR_KINDS = {
    "AttributeError": "attribute_error",
    "IndexError": "sequence_index_missing",
    "JSONDecodeError": "decode_error",
    "KeyError": "mapping_key_missing",
    "PlanEntrypointError": "entrypoint_error",
    "RuntimeError": "runtime_error",
    "TypeError": "type_error",
    "UnicodeDecodeError": "decode_error",
    "ValueError": "value_error",
}


def _execution_error_kind(error: str | None) -> str | None:
    """Return only an allowlisted exception category, never its message."""

    error_type = str(error or "").partition(":")[0].strip()
    if not error_type:
        return None
    return _EXECUTION_ERROR_KINDS.get(error_type, "other_error")


def _execution_error_kind_from_exception(exc: BaseException) -> str:
    return _EXECUTION_ERROR_KINDS.get(type(exc).__name__, "other_error")


def _interval_seconds(declaration: object) -> int | None:
    value = (
        declaration.get("interval_seconds")
        if isinstance(declaration, Mapping)
        else declaration
    )
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("interval_seconds must be positive or None")
    interval = int(value)
    if interval <= 0:
        raise ValueError("interval_seconds must be positive or None")
    return interval


def _unique_sandbox_id(
    db: Session,
    model: type[Any],
    *,
    reserved: frozenset[int] | set[int] = frozenset(),
) -> int:
    for _attempt in range(16):
        candidate = (1 << 61) + (uuid.uuid4().int % (1 << 60))
        if candidate in reserved or db.get(model, candidate) is not None:
            continue
        return candidate
    raise RuntimeError("could not allocate a sandbox identity")


def _successful_capture_count(db: Session, receipts: Sequence[Any]) -> int:
    """Count only fresh, completed 2xx captures with a stored response."""

    successful = 0
    for receipt in receipts:
        identity = getattr(receipt, "capture", None)
        kind = str(getattr(identity, "capture_kind", "")).casefold()
        capture_id = getattr(identity, "capture_id", None)
        if (
            kind not in {"get", "post"}
            or isinstance(capture_id, bool)
            or not isinstance(capture_id, int)
            or capture_id <= 0
        ):
            continue
        model = GetCapture if kind == "get" else PostCapture
        capture = db.get(model, capture_id)
        if capture is None:
            continue
        artifact_field = "artifact_id" if kind == "get" else "response_artifact_id"
        artifact_id = getattr(capture, artifact_field, None)
        http_status = getattr(capture, "http_status", None)
        if (
            capture.status == CaptureStatus.COMPLETED
            and isinstance(http_status, int)
            and not isinstance(http_status, bool)
            and 200 <= http_status < 300
            and isinstance(artifact_id, int)
            and not isinstance(artifact_id, bool)
            and artifact_id > 0
        ):
            successful += 1
    return successful


def _url_row_count(db: Session) -> int:
    return int(db.scalar(func.count(GetUrl.id)) or 0) + int(
        db.scalar(func.count(PostUrl.id)) or 0
    )


def _capability_issues(path: Path, *, role: str) -> list[str]:
    if not path.is_file():
        return ["missing"]
    from webarchiver.site_ai.agent_draft_validation import (
        validate_generated_code_capabilities,
    )

    return list(validate_generated_code_capabilities(path, role=role))


def _numbered_scripts(root: Path) -> list[str]:
    return sorted(
        path.name
        for path in root.glob("*.py")
        if path.stem.isdigit() and path.is_file()
    )


def _failed_result(entry: str, issue: str) -> DraftPlanResult:
    result = DraftPlanResult(entry=entry)
    result.issues.append(
        issue if issue in GATE_ISSUE_CODES else "sandbox_failed"
    )
    return result


def _terminal_report(issue: str, *, budget: dict[str, object]) -> dict[str, object]:
    bounded_issue = issue if issue in GATE_ISSUE_CODES else "sandbox_failed"
    return {
        "profile": PROFILE,
        "status": "failed",
        "passed": False,
        "issues": [bounded_issue],
        "plans": [],
        "budget": budget,
    }


def _positive_int_env(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        value = int(raw) if raw else default
    except ValueError:
        return default
    return value if value > 0 else default


def _positive_float_env(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    try:
        value = float(raw) if raw else default
    except ValueError:
        return default
    return value if math.isfinite(value) and value > 0 else default


def _budget_summary(*, total_timeout_seconds: float | None) -> dict[str, object]:
    settings = get_settings()
    total = _positive_float_env(
        TOTAL_TIMEOUT_SECONDS_ENV,
        DEFAULT_TOTAL_TIMEOUT_SECONDS,
    )
    if total_timeout_seconds is not None:
        if (
            isinstance(total_timeout_seconds, bool)
            or not math.isfinite(float(total_timeout_seconds))
            or float(total_timeout_seconds) <= 0
        ):
            raise ValueError("draft plan total timeout must be positive")
        total = min(total, float(total_timeout_seconds))
    max_fetches_per_slice = min(
        int(settings.plan_max_fetches),
        _positive_int_env(
            MAX_FETCHES_PER_PLAN_ENV,
            DEFAULT_MAX_FETCHES_PER_PLAN,
        ),
    )
    return {
        "max_plans": _positive_int_env(MAX_PLANS_ENV, DEFAULT_MAX_PLANS),
        # Retain the original key for report compatibility. PlanRunner applies
        # this bound independently to each continuation slice.
        "max_fetches_per_plan": max_fetches_per_slice,
        "max_fetches_per_slice": max_fetches_per_slice,
        "max_continuation_slices": MAX_CONTINUATION_SLICES,
        "max_periodic_cycles": MAX_PERIODIC_CYCLES,
        "max_slices_per_plan": MAX_SLICES_PER_PLAN,
        "max_total_fetches_per_plan": (
            max_fetches_per_slice * MAX_SLICES_PER_PLAN
        ),
        "max_seconds_per_plan": min(
            float(settings.plan_max_seconds),
            _positive_float_env(
                PLAN_TIMEOUT_SECONDS_ENV,
                DEFAULT_PLAN_TIMEOUT_SECONDS,
            ),
        ),
        "total_timeout_seconds": total,
    }


__all__ = ["DraftPlanResult", "GATE_ISSUE_CODES", "run_draft_plan_gate"]
