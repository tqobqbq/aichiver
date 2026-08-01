"""Draft-stage live runtime gate (§18.20 items 1-2).

Static draft validation proves reconstruction on historical evidence; it cannot
prove that the authored crawler produces non-empty records, trusted capture
timestamps, correct capture provenance, or stored media bytes on the real
site. A package can pass every static gate while failing those live checks.

This gate closes that gap before staging: for each declared live check it
executes the routed draft crawler once through the real capture channel and
validates the returned record views in memory against the full codec contract
(including runtime enrichment — nothing is deferred).  Failures are returned
as structured issues so the driving autonomous session can repair and finish
again; nothing is persisted to record storage and no package rows exist yet.

Resource discipline: one execution per declared live check URL, bounded media
byte verification (existing artifacts only — the crawler must have stored the
bytes itself), and a hard wall-clock budget per execution.
"""

from __future__ import annotations

import math
import os
import re
import signal
import threading
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any, Callable
from urllib.parse import parse_qsl, urlsplit

from sqlalchemy.orm import Session
from pydantic import ValidationError

from webarchiver.capture.network_policy import (
    NetworkTargetBlocked,
    require_public_http_url,
)
from webarchiver.capture.persistence import (
    CaptureIdentityMismatchError,
    capture_is_persisted,
)
from webarchiver.capture.politeness import RateLimitDeferred
from webarchiver.script_runtime.binding import (
    CaptureRecordWriteReceipt,
    PLATFORM_STORE_RECEIPT,
    normalize_capture_id,
)
from webarchiver.script_runtime.routing import RoutedScript
from webarchiver.script_runtime.url_pool import UrlOperationPool
from webarchiver.site_ai.agent_lease import FinishArtifacts
from webarchiver.site_ai.codec_loader import load_template_contract
from webarchiver.site_ai.errors import SitePackageError
from webarchiver.site_ai.runtime_assertions import SiteAiAssertionError
from webarchiver.storage.shared import persisted_url_identity
from webarchiver.time import unix_seconds
from webarchiver.url_identity import canonical_wire_url

# One optional tool call can run several live checks back-to-back; apex
# politeness can legitimately defer a later check. Treat that as a scheduler
# wait, not a draft defect — sleep for the advertised retry_after and re-run
# the same check.
RATE_LIMIT_MAX_RETRIES_PER_CHECK = 4
RATE_LIMIT_MAX_SLEEP_SECONDS = 30.0
MAX_CHECKS_ENV = "WEBARCHIVER_SITE_AI_DRAFT_LIVE_MAX_CHECKS"
MAX_FETCHES_PER_CHECK_ENV = "WEBARCHIVER_SITE_AI_DRAFT_LIVE_MAX_FETCHES_PER_CHECK"
CHECK_TIMEOUT_SECONDS_ENV = "WEBARCHIVER_SITE_AI_DRAFT_LIVE_CHECK_TIMEOUT_SECONDS"
TOTAL_TIMEOUT_SECONDS_ENV = "WEBARCHIVER_SITE_AI_DRAFT_LIVE_TOTAL_TIMEOUT_SECONDS"
DEFAULT_MAX_CHECKS = 12
DEFAULT_MAX_FETCHES_PER_CHECK = 12
DEFAULT_CHECK_TIMEOUT_SECONDS = 120.0
DEFAULT_TOTAL_TIMEOUT_SECONDS = 360.0
MAX_FLOW_VALUES_PER_FIELD = 512
MAX_FOLLOW_FAILURES = 4
MAX_FOLLOW_ISSUES_PER_FAILURE = 6
_NUMBERED_CRAWLER = re.compile(r"^[0-9]+\.py$")
_INLINE_ID_KEYS = frozenset({"id", "record_key", "url", "href"})
_SAFE_FLOW_PAGE_TYPE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,79}$")
_SAFE_FLOW_FIELD = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*){0,7}$"
)
_SAFE_FOLLOW_ISSUE_CODES = frozenset(
    {
        "draft_route_resolution_failed",
        "draft_route_mismatch",
        "draft_router_invalid",
        "flow_follow_rate_limit_exhausted",
        "flow_follow_execution_failed",
        "media_integrity_failed",
        "media_integrity_execution_failed",
        "media_artifact_empty_or_unreadable",
        "media_artifact_is_html",
        "media_artifact_missing",
        "media_artifact_not_from_current_run",
        "media_artifact_ref_missing_or_ambiguous",
        "media_content_type_is_html",
        "media_field_limit_exceeded",
        "media_field_missing",
        "media_item_limit_exceeded",
        "record_limit_exceeded",
        "total_media_item_limit_exceeded",
        "artifact_reused_for_distinct_media_urls",
    }
)
_SAFE_ASSERTION_FAILURE_KINDS = frozenset(
    {
        "challenge_blocked",
        "record_assert_fail",
        "render_assert_fail",
        "structure_assert_fail",
        "unknown_route",
    }
)
_SAFE_ASSERTION_FIELD_KEYS = frozenset(
    {
        "artifact_field",
        "fields",
        "key_field",
        "missing_fields",
        "missing_render_value_fields",
        "undeclared_fields",
    }
)
_SAFE_ASSERTION_COUNT_KEYS = frozenset(
    {
        "actual_chars",
        "actual_size_bytes",
        "artifact_count",
        "artifact_count_limit",
        "codec_record_count",
        "content_type_variant_limit",
        "decoded_html_bytes_limit",
        "drift_total",
        "expected_size_bytes",
        "invalid_artifact_ref_count",
        "min_chars",
        "missing_artifact_count",
        "missing_artifact_ref_count",
        "record_count_limit",
        "script_record_count",
        "size_bytes",
        "size_bytes_limit",
        "total_size_bytes",
        "total_size_bytes_limit",
        "unproved_artifact_ref_count",
    }
)
_SAFE_ASSERTION_TYPES = frozenset({"get", "post"})
_SAFE_ASSERTION_STATUSES = frozenset(
    {
        "codec_artifact_missing",
        "codec_decode_failed",
        "codec_record_cardinality_mismatch",
        "drift",
        "extract_incomplete",
        "route_mismatch",
        "runtime_enrichment_codec_collision",
        "unrouted",
    }
)
_SAFE_ASSERTION_DRIFT_KINDS = frozenset(
    {
        "anchor",
        "derive",
        "equal",
        "iterator",
        "json",
        "oneof",
        "route",
        "slot",
        "volatile",
    }
)
_SAFE_ASSERTION_DRIFT_REASONS = frozenset(
    {
        "anchor_missing",
        "assert_field_missing",
        "derive_mismatch",
        "json_alignment_missing",
        "json_carrier_unparseable",
        "json_path_changed",
        "json_string_boundary_mismatch",
        "no_form_anchor",
        "no_form_matched",
        "repeated_field_values_differ",
        "root_anchor_absent",
        "separator_missing",
        "separator_without_following_item",
        "slot_absent",
        "structure_skeleton_mismatch",
        "too_few_items",
        "too_many_items",
        "unexpected_content_before_next_anchor",
        "values_differ",
        "volatile_absent",
    }
)
_SAFE_ASSERTION_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\[\]-]{0,95}$")


class _DraftLiveWallTimeout(BaseException):
    pass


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


@contextmanager
def _hard_wall_timeout(seconds: float):
    """Interrupt non-cooperative generated Python on supported POSIX threads."""
    supported = bool(
        threading.current_thread() is threading.main_thread()
        and hasattr(signal, "SIGALRM")
        and hasattr(signal, "setitimer")
        and hasattr(signal, "ITIMER_REAL")
    )
    if not supported:
        yield False
        return
    previous_delay, _previous_interval = signal.getitimer(signal.ITIMER_REAL)
    # Do not replace an unrelated process timer. SliceBudget and the
    # post-execution wall check remain active in this uncommon case.
    if previous_delay > 0:
        yield False
        return
    previous_handler = signal.getsignal(signal.SIGALRM)

    def expired(_signum, _frame) -> None:
        raise _DraftLiveWallTimeout()

    signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, float(seconds))
    try:
        yield True
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0.0)
        signal.signal(signal.SIGALRM, previous_handler)


@dataclass
class DraftLiveCheckResult:
    url: str
    crawler: str
    passed: bool = False
    capture_id: int | None = None
    capture_finished_at: int | None = None
    record_count: int = 0
    issues: list[str] = field(default_factory=list)
    media: dict[str, object] = field(default_factory=dict)
    flow: dict[str, object] = field(default_factory=dict)
    budget: dict[str, object] = field(default_factory=dict)

    def to_json(self) -> dict[str, object]:
        return {
            "url": self.url[:300],
            "crawler": self.crawler,
            "passed": self.passed,
            "capture_id": self.capture_id,
            "capture_finished_at": self.capture_finished_at,
            "record_count": self.record_count,
            "issues": list(self.issues),
            **({"media": dict(self.media)} if self.media else {}),
            **({"flow": dict(self.flow)} if self.flow else {}),
            **({"budget": dict(self.budget)} if self.budget else {}),
        }


class _DraftRouteResolver:
    """Resolve only numbered crawlers declared by this draft batch."""

    def __init__(
        self,
        root: Path,
        *,
        crawlers: Sequence[str],
        module_loader: Callable[[str], ModuleType] | None = None,
    ) -> None:
        from webarchiver.script_runtime.loader import load_script_module

        self.root = root.resolve(strict=False)
        self.crawlers = frozenset(
            str(item).strip()
            for item in crawlers
            if _NUMBERED_CRAWLER.fullmatch(str(item).strip())
        )
        self.module_loader = module_loader or load_script_module
        self.router_path = (self.root / "router.py").resolve(strict=False)
        self._router: ModuleType | None = None
        self._modules: dict[str, ModuleType] = {}
        self._validated: set[Path] = set()

    def route_url(self, url: str) -> str:
        selected = self.authored_route_url(url)
        if not isinstance(selected, str) or selected not in self.crawlers:
            raise RuntimeError("draft router selected an undeclared crawler")
        return selected

    def authored_route_url(self, url: str) -> object:
        router = self._load_router()
        route_url = getattr(router, "route_url", None)
        if not callable(route_url):
            raise RuntimeError("draft router has no route_url")
        return route_url(url)

    def resolve(
        self,
        db: Session,
        url: str,
        *,
        route_script_id: int | None = None,
    ) -> RoutedScript:
        _ = db, route_script_id
        selected = self.route_url(url)
        script_path = (self.root / selected).resolve(strict=False)
        try:
            script_path.relative_to(self.root)
        except ValueError as exc:
            raise RuntimeError("draft router escaped the package") from exc
        if not script_path.is_file():
            raise RuntimeError("draft router selected a missing crawler")
        self._validate_capabilities(script_path)
        module = self._modules.get(selected)
        if module is None:
            module = self.module_loader(str(script_path))
            self._modules[selected] = module
        # Drafts have no CrawlerScript rows yet. ID 0 is deliberately synthetic
        # here; path ownership and the allow-list, not production registration,
        # establish the routed identity during this pre-staging gate.
        return RoutedScript(
            route_script_id=0,
            script_id=0,
            script_path=script_path,
            module=module,
        )

    def _load_router(self) -> ModuleType:
        if self._router is None:
            if not self.router_path.is_file():
                raise RuntimeError("draft router is missing")
            self._validate_capabilities(self.router_path)
            self._router = self.module_loader(str(self.router_path))
        return self._router

    def _validate_capabilities(self, path: Path) -> None:
        if path in self._validated:
            return
        from webarchiver.site_ai.agent_draft_validation import (
            validate_generated_code_capabilities,
        )

        if validate_generated_code_capabilities(path):
            raise RuntimeError("draft capability policy failed")
        self._validated.add(path)


class _TracingUrlOperationPool(UrlOperationPool):
    """Keep a rollback-aware private trace of accepted canonical submissions."""

    def __init__(self) -> None:
        super().__init__()
        self.accepted_canonical_urls: list[str] = []

    def stage(self, url: str, **kwargs: object):
        key = super().stage(url, **kwargs)
        self.accepted_canonical_urls.append(str(url))
        return key

    def checkpoint(self):
        return super().checkpoint(), len(self.accepted_canonical_urls)

    def restore(self, checkpoint) -> None:
        pool_checkpoint, trace_length = checkpoint
        super().restore(pool_checkpoint)
        del self.accepted_canonical_urls[int(trace_length) :]

    def clear(self) -> None:
        super().clear()
        self.accepted_canonical_urls.clear()


@dataclass(slots=True)
class _PrivateCaptureEvidence:
    records: list[dict[str, object]]
    accepted_canonical_urls: tuple[str, ...]
    result: DraftLiveCheckResult


@dataclass(slots=True)
class _DraftBatchContext:
    root: Path
    checks: tuple[Any, ...]
    resolver: _DraftRouteResolver
    apex_hostname: str
    capture_cache: dict[tuple[str, str, tuple[str, str, str]], _PrivateCaptureEvidence] = field(
        default_factory=dict
    )

    def detail_check(self, crawler: str, page_type: str) -> Any | None:
        return next(
            (
                check
                for check in self.checks
                if check.page_role == "detail"
                and check.crawler == crawler
                and check.page_type == page_type
            ),
            None,
        )

    @staticmethod
    def cache_key(check: Any, url: str) -> tuple[str, str, tuple[str, str, str]]:
        return str(check.crawler), str(check.page_type), persisted_url_identity(url)


def resolve_pool_proxy_url(db: Session) -> str | None:
    """Pick one enabled proxy endpoint for gate executions.

    The endpoint URL never reaches the model; the gate report only records
    whether a pooled route was used.
    """

    from webarchiver.db.models import ProxyEndpoint

    row = (
        db.query(ProxyEndpoint)
        .filter(
            ProxyEndpoint.enabled.is_(True),
            ProxyEndpoint.is_deleted.is_(False),
        )
        .order_by(ProxyEndpoint.id.asc())
        .first()
    )
    return str(row.proxy_url) if row is not None else None


def run_draft_live_gate(
    db: Session,
    *,
    draft_root: str | Path,
    artifacts: FinishArtifacts | None = None,
    checks: list[Any] | None = None,
    apex_hostname: str,
    urls: list[str] | None = None,
    execute_check: Callable[..., Any] | None = None,
    total_timeout_seconds: float | None = None,
) -> dict[str, object]:
    """Execute one requested set of live checks from the draft and audit records.

    Returns a report with per-check evidence; ``passed`` is the conjunction of
    every executed check. ``urls`` can restrict a programmatic call to a subset.
    Pass either full ``artifacts`` or bare ``checks``; the MCP tool passes the
    latter. Generation finish never invokes this function implicitly.
    """

    root = Path(draft_root).expanduser().resolve(strict=False)
    all_checks = list(checks if checks is not None else artifacts.live_checks)
    checks = list(all_checks)
    if urls is not None:
        wanted = {str(item).strip() for item in urls if str(item).strip()}
        checks = [check for check in checks if check.url in wanted]
        missing = sorted(wanted - {check.url for check in checks})
        if missing:
            return {
                "profile": "webarchiver-draft-live-gate-v1",
                "status": "failed",
                "passed": False,
                "issues": [
                    "live gate: requested URL is not a declared live check"
                    for _item in missing
                ],
                "checks": [],
            }
    max_checks = _positive_int_env(MAX_CHECKS_ENV, DEFAULT_MAX_CHECKS)
    max_fetches_per_check = _positive_int_env(
        MAX_FETCHES_PER_CHECK_ENV,
        DEFAULT_MAX_FETCHES_PER_CHECK,
    )
    check_timeout_seconds = _positive_float_env(
        CHECK_TIMEOUT_SECONDS_ENV,
        DEFAULT_CHECK_TIMEOUT_SECONDS,
    )
    total_timeout = _positive_float_env(
        TOTAL_TIMEOUT_SECONDS_ENV,
        DEFAULT_TOTAL_TIMEOUT_SECONDS,
    )
    if total_timeout_seconds is not None:
        if (
            isinstance(total_timeout_seconds, bool)
            or not math.isfinite(float(total_timeout_seconds))
            or float(total_timeout_seconds) <= 0
        ):
            raise ValueError(
                "draft live total_timeout_seconds must be finite and positive"
            )
        total_timeout = min(total_timeout, float(total_timeout_seconds))
    budget_summary = {
        "profile": "webarchiver-draft-live-budget-v1",
        "max_checks": max_checks,
        "max_fetches_per_check": max_fetches_per_check,
        "check_timeout_seconds": check_timeout_seconds,
        "total_timeout_seconds": total_timeout,
    }
    if len(checks) > max_checks:
        return {
            "profile": "webarchiver-draft-live-gate-v1",
            "status": "failed",
            "passed": False,
            "issues": [
                "live gate: declared check count exceeds budget "
                f"({len(checks)} > {max_checks})"
            ],
            "checks": [],
            "budget": budget_summary,
        }

    from webarchiver.capture.budget import BudgetExhausted, slice_budget

    executor = execute_check or _execute_draft_check
    batch_context = None
    if execute_check is None:
        declared_crawlers = (
            tuple(artifacts.scripts)
            if artifacts is not None
            else tuple(dict.fromkeys(str(check.crawler) for check in all_checks))
        )
        batch_context = _DraftBatchContext(
            root=root,
            checks=tuple(all_checks),
            resolver=_DraftRouteResolver(root, crawlers=declared_crawlers),
            apex_hostname=apex_hostname,
        )
    rows: list[DraftLiveCheckResult] = []
    issues: list[str] = []
    gate_started = time.monotonic()
    gate_deadline = gate_started + total_timeout
    for check in checks:
        try:
            require_public_http_url(check.url)
        except NetworkTargetBlocked as exc:
            result = DraftLiveCheckResult(url="[blocked]", crawler=str(check.crawler))
            reason = str(exc)
            if reason not in {
                "dns_resolution_failed",
                "invalid_url",
                "non_public_target",
            }:
                reason = "non_public_target"
            result.issues.append(f"network target blocked: {reason}")
            rows.append(result)
            issues.extend(
                f"live check [blocked]: {item}" for item in result.issues
            )
            continue
        result = DraftLiveCheckResult(url=check.url, crawler=str(check.crawler))
        rate_limit_attempts = 0
        check_started = time.monotonic()
        remaining_total = gate_deadline - check_started
        if remaining_total <= 0:
            result.issues.append(
                "live gate execution budget exhausted: total_wall_clock_timeout"
            )
            result.budget = {
                "max_fetches": max_fetches_per_check,
                "timeout_seconds": 0.0,
                "elapsed_seconds": 0.0,
                "fetches": 0,
                "hard_wall_supported": False,
                "exhausted": True,
            }
        else:
            effective_timeout = min(check_timeout_seconds, remaining_total)
            fetch_budget = None
            hard_wall_supported = False
            try:
                with slice_budget(
                    max_fetches=max_fetches_per_check,
                    max_seconds=effective_timeout,
                ) as fetch_budget, _hard_wall_timeout(
                    effective_timeout
                ) as hard_wall_supported:
                    while True:
                        try:
                            execution_kwargs = {
                                "draft_root": root,
                                "check": check,
                                "apex_hostname": apex_hostname,
                                "result": result,
                            }
                            if batch_context is not None:
                                execution_kwargs["batch_context"] = batch_context
                            executor(db, **execution_kwargs)
                            break
                        except RateLimitDeferred as exc:
                            # Scheduler waits count against this check's wall.
                            rate_limit_attempts += 1
                            wait = min(
                                max(
                                    0.0,
                                    float(
                                        getattr(
                                            exc.decision,
                                            "retry_after_seconds",
                                            0.0,
                                        )
                                        or 0.0
                                    ),
                                ),
                                RATE_LIMIT_MAX_SLEEP_SECONDS,
                            )
                            if (
                                rate_limit_attempts
                                > RATE_LIMIT_MAX_RETRIES_PER_CHECK
                                or wait <= 0
                            ):
                                result.issues.append(
                                    "live gate execution error: "
                                    f"{type(exc).__name__}"
                                )
                                break
                            time.sleep(wait)
                        except BudgetExhausted:
                            raise
                        except Exception as exc:
                            result.issues.append(_execution_error_issue(exc))
                            break
            except _DraftLiveWallTimeout:
                rollback = getattr(db, "rollback", None)
                if callable(rollback):
                    try:
                        rollback()
                    except Exception:
                        pass
                result.issues.append(
                    "live gate execution budget exhausted: wall_clock_timeout "
                    f"({effective_timeout:g}s)"
                )
            except BudgetExhausted as exc:
                rollback = getattr(db, "rollback", None)
                if callable(rollback):
                    try:
                        rollback()
                    except Exception:
                        pass
                result.issues.append(
                    "live gate execution budget exhausted: " + str(exc)[:300]
                )
            elapsed = max(0.0, time.monotonic() - check_started)
            if elapsed > effective_timeout and not result.issues:
                result.issues.append(
                    "live gate execution budget exhausted: wall_clock_timeout "
                    f"({effective_timeout:g}s)"
                )
            result.budget = {
                "max_fetches": max_fetches_per_check,
                "timeout_seconds": round(effective_timeout, 6),
                "elapsed_seconds": round(elapsed, 6),
                "fetches": int(getattr(fetch_budget, "fetches", 0) or 0),
                "hard_wall_supported": bool(hard_wall_supported),
                "exhausted": any(
                    "budget exhausted" in item for item in result.issues
                ),
            }
        result.passed = not result.issues
        issues.extend(f"live check {result.url}: {item}" for item in result.issues)
        rows.append(result)
    passed = bool(rows) and all(row.passed for row in rows)
    if not rows:
        issues.append("live gate: no declared live checks were executed")
    return {
        "profile": "webarchiver-draft-live-gate-v1",
        "status": "ok" if passed else "failed",
        "passed": passed,
        "issues": issues,
        "checks": [row.to_json() for row in rows],
        "budget": {
            **budget_summary,
            "elapsed_seconds": round(
                max(0.0, time.monotonic() - gate_started),
                6,
            ),
            "executed_check_count": len(rows),
        },
    }


def _execution_error_issue(exc: Exception) -> str:
    """Expose bounded repair structure without echoing inputs or host details."""

    prefix = f"live gate execution error: {type(exc).__name__}"
    if isinstance(exc, SiteAiAssertionError):
        details = _safe_assertion_error_details(exc)
        return (prefix + (": " + "; ".join(details) if details else ""))[:600]
    if not isinstance(exc, ValidationError):
        return prefix
    details: list[str] = []
    for row in exc.errors(include_url=False, include_input=False)[:4]:
        location = ".".join(str(part) for part in row.get("loc", ())) or "$"
        message = " ".join(str(row.get("msg") or "validation failed").split())
        details.append(f"{location}: {message[:160]}")
    return (prefix + (": " + "; ".join(details) if details else ""))[:600]


def _safe_assertion_error_details(exc: SiteAiAssertionError) -> list[str]:
    """Project repair-safe assertion structure; assertion messages stay private."""

    details: list[str] = []
    if exc.failure_kind in _SAFE_ASSERTION_FAILURE_KINDS:
        details.append(f"failure_kind={exc.failure_kind}")
    evidence = exc.evidence
    if not isinstance(evidence, Mapping):
        return details

    status = evidence.get("status")
    if status in _SAFE_ASSERTION_STATUSES:
        details.append(f"status={status}")

    record_type = _safe_assertion_name(evidence.get("record_type"))
    if record_type:
        details.append(f"record_type={record_type}")
    capture_kind = evidence.get("capture_kind")
    if capture_kind in _SAFE_ASSERTION_TYPES:
        details.append(f"capture_kind={capture_kind}")

    for key in sorted(_SAFE_ASSERTION_FIELD_KEYS):
        names = _safe_assertion_names(evidence.get(key))
        if names:
            details.append(f"{key}={','.join(names)}")
    for key in sorted(_SAFE_ASSERTION_COUNT_KEYS):
        value = evidence.get(key)
        if (
            isinstance(value, int)
            and not isinstance(value, bool)
            and 0 <= value <= 10**15
        ):
            details.append(f"{key}={value}")

    drift = evidence.get("drift")
    if isinstance(drift, Sequence) and not isinstance(drift, (str, bytes, bytearray)):
        for index, raw in enumerate(drift[:4]):
            if not isinstance(raw, Mapping):
                continue
            field_name = _safe_assertion_name(raw.get("field"))
            kind = raw.get("kind")
            reason = raw.get("reason")
            if (
                field_name
                and kind in _SAFE_ASSERTION_DRIFT_KINDS
                and reason in _SAFE_ASSERTION_DRIFT_REASONS
            ):
                details.append(f"drift[{index}]={kind}/{reason}:{field_name}")
    return details


def _safe_assertion_names(value: object) -> list[str]:
    values = (
        value
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray))
        else (value,)
    )
    names: list[str] = []
    for item in values[:8]:
        name = _safe_assertion_name(item)
        if name and name not in names:
            names.append(name)
    return names


def _safe_assertion_name(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    name = value.strip()
    return name if _SAFE_ASSERTION_NAME.fullmatch(name) else None


def _execute_draft_check(
    db: Session,
    *,
    draft_root: Path,
    check: Any,
    apex_hostname: str,
    result: DraftLiveCheckResult,
    batch_context: _DraftBatchContext | None = None,
) -> None:
    context = batch_context or _DraftBatchContext(
        root=draft_root,
        checks=(check,),
        resolver=_DraftRouteResolver(draft_root, crawlers=(str(check.crawler),)),
        apex_hostname=apex_hostname,
    )
    cache_key = context.cache_key(check, check.url)
    evidence = context.capture_cache.get(cache_key)
    if evidence is None:
        evidence = _execute_draft_capture(
            db,
            draft_root=draft_root,
            check=check,
            apex_hostname=apex_hostname,
            result=result,
            resolver=context.resolver,
            audit_target_routing=True,
        )
        if evidence is not None:
            context.capture_cache[cache_key] = evidence
    else:
        if not _audit_code_owned_route(
            db,
            check=check,
            apex_hostname=apex_hostname,
            result=result,
            resolver=context.resolver,
        ):
            return
        _copy_private_result(evidence.result, result)
    if evidence is not None and check.page_role == "listing" and not result.issues:
        _audit_listing_flow(
            db,
            check=check,
            evidence=evidence,
            context=context,
            result=result,
        )


def _execute_draft_capture(
    db: Session,
    *,
    draft_root: Path,
    check: Any,
    apex_hostname: str,
    result: DraftLiveCheckResult,
    resolver: _DraftRouteResolver,
    audit_target_routing: bool,
) -> _PrivateCaptureEvidence | None:
    require_public_http_url(check.url)
    from webarchiver.capture.proxy_context import use_capture_proxy
    from webarchiver.script_runtime.binding import ScriptRuntime, bind_runtime

    from webarchiver.site_ai.agent_draft_validation import (
        validate_generated_code_capabilities,
    )

    router_issues = validate_generated_code_capabilities(draft_root / "router.py")
    if router_issues:
        result.issues.extend(router_issues)
        return None

    if audit_target_routing and not _audit_code_owned_route(
        db,
        check=check,
        apex_hostname=apex_hostname,
        result=result,
        resolver=resolver,
    ):
        return None
    try:
        routed = resolver.resolve(db, check.url)
    except Exception:
        result.issues.append("draft_route_resolution_failed")
        return None
    if routed.script_path.name != check.crawler:
        result.issues.append("draft_route_mismatch")
        return None
    script_path = routed.script_path
    try:
        contract = load_template_contract(draft_root, script_path=script_path)
    except SitePackageError as exc:
        result.issues.append(f"codec contract failed to load: {str(exc)[:200]}")
        return None
    module = routed.module
    captured_records: list[dict[str, object]] = []

    def collect_record(request: Any) -> CaptureRecordWriteReceipt:
        record_view = getattr(request, "record_view", None)
        if isinstance(record_view, dict):
            captured_records.append(dict(record_view))
        evidence = {
            str(key): value
            for key, value in dict(getattr(request, "evidence", {}) or {}).items()
            if str(key) not in {"record_view", "saved_records"}
        }
        return CaptureRecordWriteReceipt(
            evidence=evidence,
            record_count=1 if isinstance(record_view, dict) else 0,
            saved_record_count=None,
            record_identities=(),
        )

    url_pool = _TracingUrlOperationPool()
    runtime = ScriptRuntime(
        db=db,
        script_id=routed.script_id,
        script_path=str(script_path),
        scripts_root=draft_root,
        route_resolver=resolver,
        url_pool=url_pool,
        discovery_enabled=False,
        defer_commit=True,
        capture_record_writer=collect_record,
    )
    artifact_checkpoint = runtime.stored_artifact_checkpoint()
    proxy = resolve_pool_proxy_url(db)
    started_at = datetime.now(UTC)
    with use_capture_proxy(proxy):
        with bind_runtime(runtime):
            # The audit verifies a real fetch; force past capture-TTL reuse of
            # exploration captures so the crawler's live path actually runs.
            module.capture_url(script_id=routed.script_id, url=check.url, force=True)
            runtime.url_pool.flush(db)
    stored_artifact_ids = runtime.stored_artifact_ids_since(artifact_checkpoint)
    outcome = _verified_runtime_capture_outcome(
        db,
        runtime=runtime,
        expected_url=check.url,
        stored_artifact_ids=stored_artifact_ids,
        result=result,
    )
    if outcome is None:
        return None
    capture_kind, capture_id, payload = outcome
    _audit_capture_and_records(
        db,
        check=check,
        contract=contract,
        capture_kind=capture_kind,
        capture_id=capture_id,
        payload=payload,
        records=captured_records,
        started_at=started_at,
        stored_artifact_ids=stored_artifact_ids,
        result=result,
    )
    return _PrivateCaptureEvidence(
        records=[dict(record) for record in captured_records],
        accepted_canonical_urls=tuple(url_pool.accepted_canonical_urls),
        result=result,
    )


def _audit_code_owned_route(
    db: Session,
    *,
    check: Any,
    apex_hostname: str,
    result: DraftLiveCheckResult,
    resolver: _DraftRouteResolver,
) -> bool:
    from webarchiver.site_ai.target_routing import (
        audit_code_owned_target_routing,
        target_routing_issue_messages,
    )

    try:
        target_routing = audit_code_owned_target_routing(
            db,
            apex_hostname=apex_hostname,
            route_url=resolver.authored_route_url,
            live_check_urls=(check.url,),
            query_identity_urls=(
                (check.url,)
                if check.page_role == "detail" and urlsplit(check.url).query
                else ()
            ),
        )
    except Exception:
        result.issues.append("draft_router_invalid")
        return False
    if target_routing.get("passed") is True:
        return True
    # Target strings are code-owned inputs. Only the low-cardinality category
    # is returned; the subject-bearing URL is redacted.
    result.url = "[target-redacted]"
    result.issues.extend(target_routing_issue_messages(target_routing))
    return False


def _audit_listing_flow(
    db: Session,
    *,
    check: Any,
    evidence: _PrivateCaptureEvidence,
    context: _DraftBatchContext,
    result: DraftLiveCheckResult,
) -> None:
    """Prove authored listing flow from private records and submit receipts."""

    from webarchiver.site_ai.contracts import (
        CompleteCountPagination,
        NextUrlPagination,
        TerminalPagination,
    )

    records = evidence.records
    accepted = {
        key
        for value in evidence.accepted_canonical_urls
        if (key := _safe_public_url_identity(value)) is not None
    }
    discovery_groups: list[set[tuple[object, ...]]] = []
    inline_groups: list[set[tuple[object, ...]]] = []
    discovery_union: set[tuple[object, ...]] = set()
    inline_union: set[tuple[object, ...]] = set()
    detail_follows = 0
    next_follows = 0
    follow_failures: list[dict[str, object]] = []

    followed_targets: set[tuple[str, str]] = set()
    for declaration in check.discovery_links or ():
        field = str(declaration.field)
        urls, scan_limited = _discovery_urls(records, field)
        if scan_limited:
            _flow_issue(result, "flow_discovery_scan_limit_exceeded", field)
        public_rows: list[tuple[str, tuple[str, str, str]]] = []
        invalid_count = 0
        for url in urls:
            identity = _safe_public_url_identity(url)
            if identity is None:
                invalid_count += 1
            elif all(identity != row[1] for row in public_rows):
                public_rows.append((url, identity))
        if len(public_rows) < int(declaration.min_urls):
            _flow_issue(result, "flow_discovery_min_urls_not_met", field)
        if invalid_count:
            _flow_issue(result, "flow_discovery_url_invalid", field)
        not_submitted = [row for row in public_rows if row[1] not in accepted]
        if not_submitted:
            _flow_issue(result, "flow_discovery_url_not_submitted", field)
        routed_rows: list[tuple[str, tuple[str, str, str]]] = []
        route_mismatch = 0
        for url, identity in public_rows:
            try:
                routed = context.resolver.resolve(db, url)
            except Exception:
                route_mismatch += 1
                continue
            if routed.script_path.name != declaration.target_crawler:
                route_mismatch += 1
                continue
            routed_rows.append((url, identity))
        if route_mismatch:
            _flow_issue(result, "flow_discovery_route_mismatch", field)
        tokens = {("url", *identity) for _url, identity in public_rows}
        discovery_groups.append(tokens)
        discovery_union.update(tokens)

        target = (declaration.target_crawler, declaration.target_page_type)
        detail_check = context.detail_check(*target)
        if detail_check is None:
            _flow_issue(result, "flow_detail_contract_missing", field)
            continue
        candidates = [
            (url, identity)
            for url, identity in routed_rows
            if identity in accepted
        ]
        if target in followed_targets or not candidates:
            continue
        followed_targets.add(target)
        follow = _follow_capture(
            db,
            context=context,
            template=detail_check,
            url=candidates[0][0],
        )
        if follow.result.issues:
            _flow_issue(result, "flow_detail_follow_failed", field)
            _append_follow_failure(
                follow_failures,
                kind="detail",
                target_crawler=str(declaration.target_crawler),
                target_page_type=str(declaration.target_page_type),
                issues=follow.result.issues,
            )
        else:
            detail_follows += 1

    for field in check.inline_entity_fields or ():
        tokens, state = _inline_entity_tokens(records, str(field))
        if state == "missing":
            _flow_issue(result, "flow_inline_entities_missing", str(field))
        elif state == "unstructured":
            _flow_issue(result, "flow_inline_entities_unstructured", str(field))
        elif state == "identity_missing":
            _flow_issue(result, "flow_inline_entity_identity_missing", str(field))
        elif state == "limit":
            _flow_issue(result, "flow_inline_entity_limit_exceeded", str(field))
        inline_groups.append(tokens)
        inline_union.update(tokens)

    pagination = check.pagination
    if isinstance(pagination, NextUrlPagination):
        field = str(pagination.next_url_field)
        routed_rows = _audit_next_url_hop(
            db,
            current_url=str(check.url),
            evidence=evidence,
            field=field,
            target_crawler=str(pagination.target_crawler),
            context=context,
            result=result,
        )
        if routed_rows:
            next_template = check.model_copy(
                update={"crawler": pagination.target_crawler}
            )
            follow = _follow_capture(
                db,
                context=context,
                template=next_template,
                url=routed_rows[0][0],
            )
            if follow.result.issues:
                _flow_issue(result, "flow_next_follow_failed", field)
                _append_follow_failure(
                    follow_failures,
                    kind="next",
                    target_crawler=str(pagination.target_crawler),
                    target_page_type=str(next_template.page_type),
                    issues=follow.result.issues,
                )
            else:
                next_follows = 1
                _audit_next_url_hop(
                    db,
                    current_url=routed_rows[0][0],
                    evidence=follow,
                    field=field,
                    target_crawler=str(pagination.target_crawler),
                    context=context,
                    result=result,
                )
    elif isinstance(pagination, TerminalPagination):
        field = str(pagination.terminal_field)
        if not records or any(_lookup(record, field) is not True for record in records):
            _flow_issue(result, "flow_terminal_not_true", field)
    elif isinstance(pagination, CompleteCountPagination):
        _audit_complete_count(
            records,
            pagination=pagination,
            evidence_groups=[*discovery_groups, *inline_groups],
            result=result,
        )

    result.flow = {
        "discovery_url_count": len(discovery_union),
        "inline_entity_count": len(inline_union),
        "detail_follow_count": detail_follows,
        "next_follow_count": next_follows,
        **({"follow_failures": follow_failures} if follow_failures else {}),
    }


def _follow_capture(
    db: Session,
    *,
    context: _DraftBatchContext,
    template: Any,
    url: str,
) -> _PrivateCaptureEvidence:
    from webarchiver.capture.budget import BudgetExhausted

    identity = persisted_url_identity(url)
    key = (str(template.crawler), str(template.page_type), identity)
    cached = context.capture_cache.get(key)
    if cached is not None:
        return cached
    follow_check = template.model_copy(update={"url": url})
    attempts = 0
    while True:
        follow_result = DraftLiveCheckResult(
            url="[follow]",
            crawler=str(follow_check.crawler),
        )
        try:
            evidence = _execute_draft_capture(
                db,
                draft_root=context.root,
                check=follow_check,
                apex_hostname=context.apex_hostname,
                result=follow_result,
                resolver=context.resolver,
                audit_target_routing=False,
            )
            if evidence is None:
                evidence = _PrivateCaptureEvidence([], (), follow_result)
            context.capture_cache[key] = evidence
            return evidence
        except RateLimitDeferred as exc:
            attempts += 1
            wait = min(
                max(
                    0.0,
                    float(
                        getattr(exc.decision, "retry_after_seconds", 0.0) or 0.0
                    ),
                ),
                RATE_LIMIT_MAX_SLEEP_SECONDS,
            )
            if attempts > RATE_LIMIT_MAX_RETRIES_PER_CHECK or wait <= 0:
                follow_result.issues.append("flow_follow_rate_limit_exhausted")
                evidence = _PrivateCaptureEvidence([], (), follow_result)
                context.capture_cache[key] = evidence
                return evidence
            time.sleep(wait)
        except BudgetExhausted:
            raise
        except Exception:
            follow_result.issues.append("flow_follow_execution_failed")
            evidence = _PrivateCaptureEvidence([], (), follow_result)
            context.capture_cache[key] = evidence
            return evidence


def _copy_private_result(
    source: DraftLiveCheckResult,
    target: DraftLiveCheckResult,
) -> None:
    target.capture_id = source.capture_id
    target.capture_finished_at = source.capture_finished_at
    target.record_count = source.record_count
    target.issues.extend(source.issues)
    target.media = dict(source.media)


def _discovery_urls(
    records: Sequence[Mapping[str, object]],
    field: str,
) -> tuple[list[str], bool]:
    values: list[str] = []
    limited = False

    def add(value: object) -> None:
        nonlocal limited
        if len(values) >= MAX_FLOW_VALUES_PER_FIELD:
            limited = True
            return
        if isinstance(value, str):
            text = value.strip()
            if text:
                values.append(text)
            return
        if isinstance(value, Mapping):
            url_keys = [
                key
                for key in value
                if str(key).strip().casefold() in {"url", "href", "source_url"}
                or str(key).strip().casefold().endswith(("_url", "_urls", "_href"))
            ]
            children = (value[key] for key in url_keys) if url_keys else value.values()
            for child in children:
                add(child)
            return
        if isinstance(value, (list, tuple, set)):
            for child in value:
                add(child)

    for record in records:
        add(_lookup(dict(record), field))
    return list(dict.fromkeys(values)), limited


def _inline_entity_tokens(
    records: Sequence[Mapping[str, object]],
    field: str,
) -> tuple[set[tuple[object, ...]], str]:
    tokens: set[tuple[object, ...]] = set()
    saw_value = False
    saw_unstructured = False
    saw_identity_missing = False
    item_count = 0

    def add_entity(value: object, *, fallback: object | None = None) -> None:
        nonlocal item_count, saw_unstructured, saw_identity_missing
        item_count += 1
        if item_count > MAX_FLOW_VALUES_PER_FIELD:
            return
        if not isinstance(value, Mapping):
            saw_unstructured = True
            return
        token = _inline_identity_token(value)
        if token is None and fallback is not None and str(fallback).strip():
            token = ("map-key", str(fallback).strip())
        if token is None:
            saw_identity_missing = True
            return
        tokens.add(token)

    for record in records:
        value = _lookup(dict(record), field)
        if not _field_present(value):
            continue
        saw_value = True
        if isinstance(value, Mapping):
            if _inline_identity_token(value) is not None:
                add_entity(value)
            else:
                for key, item in value.items():
                    add_entity(item, fallback=key)
        elif isinstance(value, (list, tuple)):
            for item in value:
                add_entity(item)
        else:
            saw_unstructured = True
    if item_count > MAX_FLOW_VALUES_PER_FIELD:
        return tokens, "limit"
    if not saw_value or not tokens and not (saw_unstructured or saw_identity_missing):
        return tokens, "missing"
    if saw_unstructured:
        return tokens, "unstructured"
    if saw_identity_missing:
        return tokens, "identity_missing"
    return tokens, "ok"


def _inline_identity_token(value: Mapping[object, object]) -> tuple[object, ...] | None:
    normalized = {str(key).strip().casefold(): item for key, item in value.items()}
    url_keys = sorted(
        key
        for key in normalized
        if key in {"url", "href", "source_url"} or key.endswith("_url")
    )
    for key in url_keys:
        identity = _safe_public_url_identity(normalized[key])
        if identity is not None:
            return ("url", *identity)
    id_keys = sorted(
        key
        for key in normalized
        if key in _INLINE_ID_KEYS or key.endswith("_id")
    )
    for key in id_keys:
        item = normalized[key]
        if isinstance(item, (str, int)) and not isinstance(item, bool):
            text = str(item).strip()
            if text:
                return ("id", key, text)
    return None


def _audit_complete_count(
    records: Sequence[Mapping[str, object]],
    *,
    pagination: Any,
    evidence_groups: Sequence[set[tuple[object, ...]]],
    result: DraftLiveCheckResult,
) -> None:
    collected_field = str(pagination.collected_count_field)
    total_field = str(pagination.total_count_field)
    pairs: list[tuple[int, int]] = []
    invalid = False
    for record in records:
        collected = _lookup(dict(record), collected_field)
        total = _lookup(dict(record), total_field)
        if (
            isinstance(collected, bool)
            or not isinstance(collected, int)
            or isinstance(total, bool)
            or not isinstance(total, int)
        ):
            invalid = True
            continue
        pairs.append((int(collected), int(total)))
    if invalid or not pairs:
        _flow_issue(result, "flow_count_not_integer", collected_field)
        return
    if any(collected != total for collected, total in pairs):
        _flow_issue(result, "flow_count_mismatch", collected_field)
    nonempty = [group for group in evidence_groups if group]
    actual_count: int | None = None
    if len(nonempty) == 1:
        actual_count = len(nonempty[0])
    elif nonempty:
        sizes = {len(group) for group in nonempty}
        overlap = any(
            left.intersection(right)
            for index, left in enumerate(nonempty)
            for right in nonempty[index + 1 :]
        )
        if len(sizes) == 1:
            actual_count = next(iter(sizes))
        elif overlap:
            actual_count = len(set().union(*nonempty))
    if actual_count is None:
        _flow_issue(result, "flow_collected_count_unprovable", collected_field)
    elif any(collected != actual_count for collected, _total in pairs):
        _flow_issue(result, "flow_collected_count_mismatch", collected_field)


def _safe_public_url_identity(value: object) -> tuple[str, str, str] | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        require_public_http_url(value.strip())
        return persisted_url_identity(value.strip())
    except (NetworkTargetBlocked, TypeError, ValueError):
        return None


def _audit_next_url_hop(
    db: Session,
    *,
    current_url: str,
    evidence: _PrivateCaptureEvidence,
    field: str,
    target_crawler: str,
    context: _DraftBatchContext,
    result: DraftLiveCheckResult,
) -> list[tuple[str, tuple[str, str, str]]]:
    """Return submitted, advancing next URLs that route to the declared crawler."""

    urls, scan_limited = _discovery_urls(evidence.records, field)
    if scan_limited:
        _flow_issue(result, "flow_next_scan_limit_exceeded", field)
    public_rows = [
        (url, identity)
        for url in urls
        if (identity := _safe_public_url_identity(url)) is not None
    ]
    public_rows = list(
        {identity: (url, identity) for url, identity in public_rows}.values()
    )
    if len(public_rows) != len(urls) or not public_rows:
        _flow_issue(result, "flow_next_url_invalid", field)

    accepted = {
        identity
        for value in evidence.accepted_canonical_urls
        if (identity := _safe_public_url_identity(value)) is not None
    }
    accepted_rows = [row for row in public_rows if row[1] in accepted]
    if len(accepted_rows) != len(public_rows) or not accepted_rows:
        _flow_issue(result, "flow_next_url_not_submitted", field)

    advancing_rows: list[tuple[str, tuple[str, str, str]]] = []
    for row in accepted_rows:
        transition_issue = _pagination_transition_issue(current_url, row[0])
        if transition_issue is None:
            advancing_rows.append(row)
        else:
            _flow_issue(result, transition_issue, field)

    routed_rows: list[tuple[str, tuple[str, str, str]]] = []
    for url, identity in advancing_rows:
        try:
            routed = context.resolver.resolve(db, url)
        except Exception:
            continue
        if routed.script_path.name == target_crawler:
            routed_rows.append((url, identity))
    if advancing_rows and len(routed_rows) != len(advancing_rows):
        _flow_issue(result, "flow_next_route_mismatch", field)
    return routed_rows


def _pagination_transition_issue(current_url: str, next_url: str) -> str | None:
    current = _normalized_pagination_url(current_url)
    following = _normalized_pagination_url(next_url)
    if current is None or following is None:
        return "flow_next_url_invalid"
    current_identity, current_query = current
    next_identity, next_query = following
    if current_identity == next_identity:
        return "flow_next_url_not_advanced"
    for key, current_values in current_query.items():
        next_values = next_query.get(key)
        if next_values is None or next_values == current_values:
            continue
        if all(next_values[value] >= count for value, count in current_values.items()):
            return "flow_next_query_value_appended"
    return None


def _normalized_pagination_url(
    value: str,
) -> tuple[tuple[str, str, str, tuple[tuple[str, str], ...]], dict[str, Counter[str]]] | None:
    """Normalize URL syntax and query ordering while retaining duplicate values."""

    try:
        parts = urlsplit(canonical_wire_url(value.strip()))
        query_pairs = tuple(
            parse_qsl(
                parts.query,
                keep_blank_values=True,
                max_num_fields=MAX_FLOW_VALUES_PER_FIELD,
            )
        )
    except (TypeError, ValueError):
        return None
    query_values: dict[str, Counter[str]] = {}
    for key, item in query_pairs:
        query_values.setdefault(key, Counter())[item] += 1
    identity = (
        parts.scheme.casefold(),
        parts.netloc.casefold(),
        parts.path or "/",
        tuple(sorted(query_pairs)),
    )
    return identity, query_values


def _flow_issue(result: DraftLiveCheckResult, code: str, field: str) -> None:
    issue = f"{code} field={str(field)[:120]}"
    if issue not in result.issues:
        result.issues.append(issue)


def _append_follow_failure(
    failures: list[dict[str, object]],
    *,
    kind: str,
    target_crawler: str,
    target_page_type: str,
    issues: Sequence[object],
) -> None:
    """Expose bounded repair hints without returning private follow evidence."""

    if len(failures) >= MAX_FOLLOW_FAILURES:
        return
    safe_issues: list[dict[str, str]] = []
    for raw_issue in issues:
        safe_issue = _safe_follow_issue(raw_issue)
        if safe_issue not in safe_issues:
            safe_issues.append(safe_issue)
        if len(safe_issues) >= MAX_FOLLOW_ISSUES_PER_FAILURE:
            break
    failures.append(
        {
            "kind": "next" if kind == "next" else "detail",
            "target_crawler": (
                target_crawler
                if _NUMBERED_CRAWLER.fullmatch(target_crawler)
                else "[redacted]"
            ),
            "target_page_type": (
                target_page_type
                if _SAFE_FLOW_PAGE_TYPE.fullmatch(target_page_type)
                else "[redacted]"
            ),
            "issues": safe_issues or [{"code": "follow_validation_failed"}],
        }
    )


def _safe_follow_issue(raw_issue: object) -> dict[str, str]:
    """Reduce a child result issue to a host-owned code and safe field name."""

    text = str(raw_issue or "").strip()
    code, separator, field = text.partition(" field=")
    if code in _SAFE_FOLLOW_ISSUE_CODES:
        safe = {"code": code}
        safe_field = _safe_follow_field(field) if separator else None
        if safe_field is not None:
            safe["field"] = safe_field
        return safe

    field_prefixes = (
        ("required field missing on a record: ", "required_field_missing"),
        (
            "primary content field missing on a record: ",
            "primary_content_field_missing",
        ),
    )
    for prefix, safe_code in field_prefixes:
        if text.startswith(prefix):
            safe = {"code": safe_code}
            safe_field = _safe_follow_field(text.removeprefix(prefix))
            if safe_field is not None:
                safe["field"] = safe_field
            return safe

    prefix_codes = (
        ("codec contract failed to load", "codec_contract_load_failed"),
        ("crawler produced no runtime-recorded capture", "runtime_capture_missing"),
        (
            "crawler runtime capture lacks a platform_store receipt",
            "platform_store_receipt_missing",
        ),
        (
            "crawler runtime recorded an invalid capture identity",
            "runtime_capture_identity_invalid",
        ),
        (
            "crawler runtime capture has no matching platform store ledger entry",
            "platform_store_ledger_missing",
        ),
        (
            "crawler platform store capture does not belong to the live check URL",
            "capture_url_identity_mismatch",
        ),
        (
            "crawler platform store has an incomplete capture graph",
            "capture_graph_incomplete",
        ),
        (
            "verified platform capture row disappeared before audit",
            "capture_row_missing",
        ),
        (
            "crawler response artifact was not stored by this live check execution",
            "response_artifact_not_from_live_execution",
        ),
        ("recorded capture row is missing", "capture_row_missing"),
        ("capture has no trusted finished_at timestamp", "capture_time_missing"),
        ("capture finished_at predates this gate execution", "capture_evidence_stale"),
        ("capture did not complete successfully", "capture_not_completed"),
        ("capture http_status is not 2xx", "capture_http_status_not_2xx"),
        ("capture has no stored ", "capture_artifact_missing"),
        ("records=", "minimum_records_not_met"),
        ("record_view contract failed", "record_view_contract_failed"),
        ("record_view validation error", "record_view_validation_failed"),
        ("record types ", "record_type_mismatch"),
        ("live gate execution error", "follow_execution_failed"),
    )
    if "generated-code capability policy" in text:
        return {"code": "generated_code_capability_policy_failed"}
    for prefix, safe_code in prefix_codes:
        if text.startswith(prefix):
            return {"code": safe_code}
    return {"code": "follow_validation_failed"}


def _safe_follow_field(value: object) -> str | None:
    text = str(value or "").strip()
    return text if _SAFE_FLOW_FIELD.fullmatch(text) else None


def _verified_runtime_capture_outcome(
    db: Session,
    *,
    runtime: Any,
    expected_url: str,
    stored_artifact_ids: tuple[int, ...],
    result: DraftLiveCheckResult,
) -> tuple[str, int, dict[str, object]] | None:
    """Require platform-owned proof before authored capture data is audited."""

    recorded = runtime.primary_capture()
    if recorded is None:
        result.issues.append(
            "crawler produced no runtime-recorded capture (platform store primitive never ran)"
        )
        return None
    if recorded.persistence_receipt != PLATFORM_STORE_RECEIPT:
        result.issues.append("crawler runtime capture lacks a platform_store receipt")
        return None

    capture_kind = str(recorded.kind).strip().lower()
    capture_id = normalize_capture_id(recorded.id)
    if (
        capture_kind not in {"get", "post"}
        or capture_id is None
        or not isinstance(recorded.id, int)
        or isinstance(recorded.id, bool)
    ):
        result.issues.append("crawler runtime recorded an invalid capture identity")
        return None

    if not runtime.persistence_uow.contains_platform_store(capture_kind, capture_id):
        result.issues.append(
            "crawler runtime capture has no matching platform store ledger entry"
        )
        return None

    try:
        persisted = capture_is_persisted(
            db,
            capture_kind=capture_kind,
            capture_id=capture_id,
            expected_url=expected_url,
        )
    except CaptureIdentityMismatchError:
        result.issues.append(
            "crawler platform store capture does not belong to the live check URL"
        )
        return None
    if not persisted:
        result.issues.append(
            "crawler platform store has an incomplete capture graph"
        )
        return None

    from webarchiver.db.models import GetCapture, PostCapture

    capture_model = GetCapture if capture_kind == "get" else PostCapture
    capture = (
        db.query(capture_model)
        .filter(
            capture_model.id == capture_id,
            capture_model.is_deleted.is_(False),
        )
        .one_or_none()
    )
    if capture is None:
        result.issues.append("verified platform capture row disappeared before audit")
        return None
    artifact_field = (
        "artifact_id" if capture_model is GetCapture else "response_artifact_id"
    )
    response_artifact_id = getattr(capture, artifact_field, None)
    traced_artifact_ids = {
        artifact_id
        for artifact_id in stored_artifact_ids
        if (
            isinstance(artifact_id, int)
            and not isinstance(artifact_id, bool)
            and artifact_id > 0
        )
    }
    if (
        not isinstance(response_artifact_id, int)
        or isinstance(response_artifact_id, bool)
        or response_artifact_id <= 0
        or response_artifact_id not in traced_artifact_ids
    ):
        result.issues.append(
            "crawler response artifact was not stored by this live check execution"
        )
        return None
    return capture_kind, capture_id, dict(recorded.result)


def _audit_capture_and_records(
    db: Session,
    *,
    check: Any,
    contract: Any,
    capture_kind: str,
    capture_id: int,
    payload: dict[str, object],
    records: list[dict[str, object]] | None = None,
    started_at: datetime,
    stored_artifact_ids: tuple[int, ...],
    result: DraftLiveCheckResult,
) -> None:
    from webarchiver.db.enums import CaptureStatus
    from webarchiver.db.models import GetCapture, PostCapture
    from webarchiver.site_ai.records import record_views_from_result
    from webarchiver.site_ai.runtime_assertions import (
        SiteAiAssertionError,
        assert_record_view,
        project_record_view,
    )

    model = GetCapture if capture_kind == "get" else PostCapture
    capture = (
        db.query(model)
        .filter(model.id == capture_id, model.is_deleted.is_(False))
        .one_or_none()
    )
    if capture is None:
        result.issues.append("recorded capture row is missing")
        return
    result.capture_id = capture_id
    finished_at = getattr(capture, "finished_at", None)
    capture_started = getattr(capture, "started_at", None)
    trusted_crawl_time: int | None = None
    if not isinstance(finished_at, datetime):
        result.issues.append("capture has no trusted finished_at timestamp")
    else:
        normalized = (
            finished_at.replace(tzinfo=UTC)
            if finished_at.tzinfo is None
            else finished_at.astimezone(UTC)
        )
        trusted_crawl_time = unix_seconds(normalized)
        result.capture_finished_at = trusted_crawl_time
        if normalized < started_at.replace(microsecond=0):
            result.issues.append(
                "capture finished_at predates this gate execution; the crawler "
                "reused stale evidence instead of fetching live"
            )
    capture_completed = capture.status == CaptureStatus.COMPLETED
    if not capture_completed:
        result.issues.append("capture did not complete successfully")
    http_status = getattr(capture, "http_status", None)
    http_succeeded = (
        isinstance(http_status, int)
        and not isinstance(http_status, bool)
        and 200 <= http_status < 300
    )
    if not http_succeeded:
        result.issues.append(f"capture http_status is not 2xx: {http_status!r}")
    artifact_field = "artifact_id" if model is GetCapture else "response_artifact_id"
    capture_artifact_id = getattr(capture, artifact_field, None)
    artifact_exists = (
        isinstance(capture_artifact_id, int)
        and not isinstance(capture_artifact_id, bool)
        and capture_artifact_id > 0
    )
    if not artifact_exists:
        result.issues.append(f"capture has no stored {artifact_field}")
    _ = capture_started

    records = (
        [dict(record) for record in records]
        if records is not None
        else record_views_from_result(payload, url=check.url)
    )
    result.record_count = len(records)
    if len(records) < int(check.min_records):
        result.issues.append(
            f"records={len(records)} < min_records={int(check.min_records)}"
        )
    if not records:
        return
    trusted_provenance = (
        trusted_crawl_time is not None
        and capture_completed
        and http_succeeded
        and artifact_exists
    )
    if trusted_provenance:
        trusted_source_url = str(
            getattr(capture, "final_url", None) or check.url
        ).strip()
        for record in records:
            # All three values are platform-owned. Authored source URLs,
            # clocks, and capture ids are replaced before projection or
            # assertions run.
            record["source_url"] = trusted_source_url
            record["crawl_time"] = trusted_crawl_time
            record["source_capture_id"] = int(capture_id)
    contract_failures = 0
    for record in records:
        try:
            projected = project_record_view(dict(record), contract)
            if trusted_provenance and (
                projected.get("source_url") != trusted_source_url
                or projected.get("crawl_time") != trusted_crawl_time
                or projected.get("source_capture_id") != int(capture_id)
            ):
                raise SiteAiAssertionError(
                    "platform capture provenance was not preserved",
                    failure_kind="record_assert_fail",
                    evidence={"capture_id": int(capture_id)},
                )
            assert_record_view(projected, contract)
        except SiteAiAssertionError as exc:
            contract_failures += 1
            if contract_failures <= 3:
                result.issues.append(
                    f"record_view contract failed: {str(exc)[:240]}"
                )
        except Exception as exc:
            contract_failures += 1
            if contract_failures <= 3:
                result.issues.append(
                    f"record_view validation error: {type(exc).__name__}: {str(exc)[:200]}"
                )
    for field_name in check.required_fields:
        if not all(
            _field_present(_lookup(record, field_name)) for record in records
        ):
            result.issues.append(f"required field missing on a record: {field_name}")
    for field_name in check.primary_content_fields:
        if not all(
            _field_present(_lookup(record, field_name)) for record in records
        ):
            result.issues.append(
                f"primary content field missing on a record: {field_name}"
            )
    declared_types = {str(item) for item in check.record_types}
    observed_types = {
        str(record.get("record_type") or "") for record in records
    } - {""}
    if observed_types and not observed_types & declared_types:
        result.issues.append(
            f"record types {sorted(observed_types)} do not match declared "
            f"{sorted(declared_types)}"
        )
    if check.expect_media:
        result.media = _audit_media_integrity(
            db,
            records=records,
            check=check,
            stored_artifact_ids=stored_artifact_ids,
        )
        for issue in result.media.get("issues", ()):
            if not isinstance(issue, Mapping):
                result.issues.append("media_integrity_failed")
                continue
            code = str(issue.get("code") or "media_integrity_failed")
            field = issue.get("field")
            result.issues.append(
                code if field is None else f"{code} field={str(field)[:120]}"
            )


def _audit_media_integrity(
    db: Session,
    *,
    records: list[dict[str, object]],
    check: Any,
    stored_artifact_ids: tuple[int, ...],
) -> dict[str, object]:
    """Bind every declared media item to bounded current-run byte evidence."""

    from webarchiver.site_ai.media_integrity import validate_record_media_integrity
    from webarchiver.storage.factory import build_artifact_storage

    try:
        raw = validate_record_media_integrity(
            db,
            records=records,
            media_fields=tuple(check.media_fields),
            expected_media_count_field=getattr(
                check,
                "expected_media_count_field",
                None,
            ),
            stored_artifact_ids=stored_artifact_ids,
            storage=build_artifact_storage(),
        )
    except Exception:
        return {
            "profile": "webarchiver-record-media-integrity-v1",
            "passed": False,
            "issue_count": 1,
            "issues": [{"code": "media_integrity_execution_failed"}],
            "counts": {
                "declared_records": len(records),
                "declared_media_fields": len(tuple(check.media_fields)),
            },
        }
    safe_issues: list[dict[str, object]] = []
    allowed_context = {
        "record_index",
        "field",
        "item_index",
        "declared",
        "limit",
        "omitted",
        "expected",
        "observed",
        "url_count",
    }
    for issue in raw.get("issues", ()):
        if not isinstance(issue, Mapping):
            safe_issues.append({"code": "media_integrity_failed"})
            continue
        safe = {"code": str(issue.get("code") or "media_integrity_failed")[:120]}
        for key in allowed_context:
            value = issue.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                safe[key] = value
            elif key == "field" and isinstance(value, str):
                safe[key] = value[:120]
        safe_issues.append(safe)
    return {
        "profile": str(raw.get("profile") or "webarchiver-record-media-integrity-v1"),
        "passed": raw.get("passed") is True,
        "issue_count": int(raw.get("issue_count") or len(safe_issues)),
        "issues_omitted": int(raw.get("issues_omitted") or 0),
        "issues": safe_issues,
        "counts": {
            str(key): int(value)
            for key, value in dict(raw.get("counts") or {}).items()
            if isinstance(value, int) and not isinstance(value, bool)
        },
        "bounds": {
            str(key): int(value)
            for key, value in dict(raw.get("bounds") or {}).items()
            if isinstance(value, int) and not isinstance(value, bool)
        },
    }


def _lookup(record: dict[str, object], path: str) -> object:
    current: object = record
    for part in str(path).split("."):
        if isinstance(current, dict):
            current = current.get(part)
        else:
            return None
    return current


def _field_present(value: object) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, dict)):
        return bool(value)
    return True


__all__ = [
    "CHECK_TIMEOUT_SECONDS_ENV",
    "DEFAULT_CHECK_TIMEOUT_SECONDS",
    "DEFAULT_MAX_CHECKS",
    "DEFAULT_MAX_FETCHES_PER_CHECK",
    "DEFAULT_TOTAL_TIMEOUT_SECONDS",
    "DraftLiveCheckResult",
    "MAX_CHECKS_ENV",
    "MAX_FETCHES_PER_CHECK_ENV",
    "RATE_LIMIT_MAX_RETRIES_PER_CHECK",
    "RATE_LIMIT_MAX_SLEEP_SECONDS",
    "TOTAL_TIMEOUT_SECONDS_ENV",
    "resolve_pool_proxy_url",
    "run_draft_live_gate",
]
