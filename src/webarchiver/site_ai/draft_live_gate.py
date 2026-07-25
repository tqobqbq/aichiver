"""Draft-stage live runtime gate (§18.20 items 1-2).

Static draft validation proves reconstruction on historical evidence; it cannot
prove that the authored crawler produces non-empty records, trusted capture
timestamps, correct capture provenance, or stored media bytes on the real
site.  r104 passed every static gate and failed all four live checks.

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
import signal
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

from sqlalchemy.orm import Session

from webarchiver.capture.network_policy import (
    NetworkTargetBlocked,
    require_public_http_url,
)
from webarchiver.capture.politeness import RateLimitDeferred
from webarchiver.replay.urlkey_index import (
    ReplayCaptureIdentityMismatchError,
    replay_urlkey_capture_index_is_persisted,
)
from webarchiver.script_runtime.binding import (
    PLATFORM_STORE_RECEIPT,
    normalize_capture_id,
)
from webarchiver.site_ai.agent_lease import FinishArtifacts
from webarchiver.site_ai.codec_loader import load_template_contract
from webarchiver.site_ai.errors import SitePackageError

MAX_MEDIA_BINARY_PROBES_PER_CHECK = 2
MAX_MEDIA_PROBE_BYTES = 262_144  # head-read cap per artifact probe
# Finish validation runs several live checks back-to-back; apex politeness can
# legitimately defer a later check. Treat that as a scheduler wait, not a draft
# defect — sleep for the advertised retry_after and re-run the same check.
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
_HTML_MARKERS = (b"<!doctype html", b"<html", b"<head", b"<body")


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
    capture_finished_at: str | None = None
    record_count: int = 0
    issues: list[str] = field(default_factory=list)
    media: dict[str, object] = field(default_factory=dict)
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
            **({"budget": dict(self.budget)} if self.budget else {}),
        }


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
    """Execute each declared live check once from the draft and audit records.

    Returns a report with per-check evidence; ``passed`` is the conjunction of
    every executed check.  ``urls`` restricts execution to a subset (the MCP
    self-check tool passes one URL); the finish gate runs all declared checks.
    Pass either the full ``artifacts`` (finish gate) or bare ``checks``
    (self-check tool).
    """

    root = Path(draft_root).expanduser().resolve(strict=False)
    checks = list(checks if checks is not None else artifacts.live_checks)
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
                            executor(
                                db,
                                draft_root=root,
                                check=check,
                                apex_hostname=apex_hostname,
                                result=result,
                            )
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
                            result.issues.append(
                                "live gate execution error: "
                                f"{type(exc).__name__}"
                            )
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


def _execute_draft_check(
    db: Session,
    *,
    draft_root: Path,
    check: Any,
    apex_hostname: str,
    result: DraftLiveCheckResult,
) -> None:
    require_public_http_url(check.url)
    from webarchiver.site_ai.agent_draft_validation import (
        validate_generated_code_capabilities,
    )
    from webarchiver.capture.proxy_context import use_capture_proxy
    from webarchiver.script_runtime.binding import ScriptRuntime, bind_runtime
    from webarchiver.script_runtime.loader import get_script_root, load_script_module
    from webarchiver.script_runtime.routing import RouteResolver

    router_path = draft_root / "router.py"
    router_policy_issues = validate_generated_code_capabilities(router_path)
    if router_policy_issues:
        result.issues.extend(router_policy_issues)
        return
    router = load_script_module(str(router_path))
    route_url = getattr(router, "route_url", None)
    if not callable(route_url):
        result.issues.append("draft router.py must define route_url")
        return
    from webarchiver.site_ai.target_routing import (
        audit_code_owned_target_routing,
        target_routing_issue_messages,
    )

    target_routing = audit_code_owned_target_routing(
        db,
        apex_hostname=apex_hostname,
        route_url=route_url,
        live_check_urls=(check.url,),
    )
    if target_routing.get("passed") is not True:
        # Target strings are code-owned inputs.  The model only needs the
        # low-cardinality violation category to repair its router; echoing the
        # subject-bearing URL would widen the model-visible data surface.
        result.url = "[target-redacted]"
        result.issues.extend(target_routing_issue_messages(target_routing))
        return
    routed = route_url(check.url)
    if routed != check.crawler:
        result.issues.append(
            f"router routes to {routed!r} but the live check declares {check.crawler!r}"
        )
        return
    script_path = (draft_root / str(check.crawler)).resolve(strict=False)
    try:
        script_path.relative_to(draft_root)
    except ValueError:
        result.issues.append("routed crawler escapes the draft root")
        return
    if not script_path.is_file():
        result.issues.append(f"routed crawler is missing: {check.crawler}")
        return
    script_policy_issues = validate_generated_code_capabilities(script_path)
    if script_policy_issues:
        result.issues.extend(script_policy_issues)
        return
    try:
        contract = load_template_contract(draft_root, script_path=script_path)
    except SitePackageError as exc:
        result.issues.append(f"codec contract failed to load: {str(exc)[:200]}")
        return
    module = load_script_module(str(script_path))
    runtime = ScriptRuntime(
        db=db,
        script_id=0,
        script_path=str(script_path),
        scripts_root=get_script_root(),
        route_resolver=RouteResolver(get_script_root()),
        discovery_enabled=False,
        defer_commit=True,
    )
    artifact_checkpoint = runtime.stored_artifact_checkpoint()
    proxy = resolve_pool_proxy_url(db)
    started_at = datetime.now(UTC)
    with use_capture_proxy(proxy):
        with bind_runtime(runtime):
            # The audit verifies a real fetch; force past capture-TTL reuse of
            # exploration captures so the crawler's live path actually runs.
            module.capture_url(script_id=0, url=check.url, force=True)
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
        return
    capture_kind, capture_id, payload = outcome
    _audit_capture_and_records(
        db,
        check=check,
        contract=contract,
        capture_kind=capture_kind,
        capture_id=capture_id,
        payload=payload,
        started_at=started_at,
        stored_artifact_ids=stored_artifact_ids,
        result=result,
    )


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
        persisted = replay_urlkey_capture_index_is_persisted(
            db,
            capture_kind=capture_kind,
            capture_id=capture_id,
            expected_url=expected_url,
        )
    except ReplayCaptureIdentityMismatchError:
        result.issues.append(
            "crawler platform store capture does not belong to the live check URL"
        )
        return None
    if not persisted:
        result.issues.append(
            "crawler platform store is missing its verified Capture+Replay identity"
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
    trusted_crawl_time: str | None = None
    if not isinstance(finished_at, datetime):
        result.issues.append("capture has no trusted finished_at timestamp")
    else:
        normalized = (
            finished_at.replace(tzinfo=UTC)
            if finished_at.tzinfo is None
            else finished_at.astimezone(UTC)
        )
        trusted_crawl_time = normalized.isoformat()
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

    records = record_views_from_result(payload, url=check.url)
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
        result.media = _audit_media_bytes(
            db,
            records=records,
            check=check,
            stored_artifact_ids=stored_artifact_ids,
        )
        for issue in result.media.get("issues", ()):
            result.issues.append(str(issue))


def _audit_media_bytes(
    db: Session,
    *,
    records: list[dict[str, object]],
    check: Any,
    stored_artifact_ids: tuple[int, ...],
) -> dict[str, object]:
    """Verify the crawler stored real non-HTML media bytes, with probe caps.

    Only existing artifacts are read (bounded head bytes); the gate never
    fetches media itself — a URL without stored bytes is the r104 failure.
    """

    from webarchiver.site_ai.execution_assertions import artifact_id_from_ref
    from webarchiver.storage.factory import build_artifact_storage
    from webarchiver.db.models import Artifact

    issues: list[str] = []
    artifact_ids: list[int] = []
    for record in records:
        for field_name in check.media_fields:
            value = _lookup(record, field_name)
            for ref in _iter_refs(value):
                artifact_id = artifact_id_from_ref(ref, db=db)
                if artifact_id is not None and artifact_id not in artifact_ids:
                    artifact_ids.append(artifact_id)
        refs = record.get("artifact_refs")
        for ref in _iter_refs(refs, mapping_values_are_refs=True):
            artifact_id = artifact_id_from_ref(ref, db=db)
            if artifact_id is not None and artifact_id not in artifact_ids:
                artifact_ids.append(artifact_id)
    if not artifact_ids:
        issues.append(
            "expect_media=true but no record binds a stored artifact reference; "
            "media URLs alone are not archived media"
        )
        return {"probed": [], "issues": issues}
    returned_this_check = {
        artifact_id
        for artifact_id in stored_artifact_ids
        if (
            isinstance(artifact_id, int)
            and not isinstance(artifact_id, bool)
            and artifact_id > 0
        )
    }
    unproven_ids = [
        artifact_id
        for artifact_id in artifact_ids
        if artifact_id not in returned_this_check
    ]
    if unproven_ids:
        issues.append(
            "media artifact references were not returned by store_artifact "
            "during this live check: "
            f"count={len(unproven_ids)}, ids={unproven_ids[:4]}"
        )
    current_artifact_ids = [
        artifact_id
        for artifact_id in artifact_ids
        if artifact_id in returned_this_check
    ]
    if not current_artifact_ids:
        return {
            "probed": [],
            "probe_limit": MAX_MEDIA_BINARY_PROBES_PER_CHECK,
            "artifact_ref_count": len(artifact_ids),
            "current_store_ref_count": 0,
            "unproven_artifact_ref_count": len(unproven_ids),
            "issues": issues,
        }
    probed: list[dict[str, object]] = []
    storage = None
    for artifact_id in current_artifact_ids[:MAX_MEDIA_BINARY_PROBES_PER_CHECK]:
        row = (
            db.query(Artifact)
            .filter(Artifact.id == artifact_id, Artifact.is_deleted.is_(False))
            .one_or_none()
        )
        if row is None:
            issues.append(f"media artifact {artifact_id} does not exist")
            continue
        try:
            if storage is None:
                storage = build_artifact_storage()
            data = storage.get_bytes(row.storage_path)[:MAX_MEDIA_PROBE_BYTES]
        except Exception as exc:
            issues.append(
                f"media artifact {artifact_id} bytes unreadable: {type(exc).__name__}"
            )
            continue
        head = bytes(data[:512]).lstrip().lower()
        looks_html = any(head.startswith(marker) for marker in _HTML_MARKERS) or (
            b"<html" in head
        )
        probed.append(
            {
                "artifact_id": int(artifact_id),
                "bytes": int(row.size_bytes),
                "looks_html": looks_html,
            }
        )
        if not data:
            issues.append(f"media artifact {artifact_id} is empty")
        elif looks_html:
            issues.append(
                f"media artifact {artifact_id} contains HTML, not media bytes"
            )
    return {
        "probed": probed,
        "probe_limit": MAX_MEDIA_BINARY_PROBES_PER_CHECK,
        "artifact_ref_count": len(artifact_ids),
        "current_store_ref_count": len(current_artifact_ids),
        "unproven_artifact_ref_count": len(unproven_ids),
        "issues": issues,
    }


def _iter_refs(value: object, *, mapping_values_are_refs: bool = False):
    if value is None:
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            yield from _iter_refs(
                item,
                mapping_values_are_refs=mapping_values_are_refs,
            )
        return
    if isinstance(value, dict):
        reference_keys = {
            "artifact_id",
            "response_artifact_id",
            "artifact_path",
            "storage_path",
        }
        if reference_keys & {str(key) for key in value}:
            yield value
            return
        for item in value.values():
            if mapping_values_are_refs or isinstance(item, (dict, list, tuple)):
                yield from _iter_refs(
                    item,
                    mapping_values_are_refs=mapping_values_are_refs,
                )
        return
    yield value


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
    "MAX_MEDIA_BINARY_PROBES_PER_CHECK",
    "MAX_MEDIA_PROBE_BYTES",
    "RATE_LIMIT_MAX_RETRIES_PER_CHECK",
    "RATE_LIMIT_MAX_SLEEP_SECONDS",
    "TOTAL_TIMEOUT_SECONDS_ENV",
    "resolve_pool_proxy_url",
    "run_draft_live_gate",
]
