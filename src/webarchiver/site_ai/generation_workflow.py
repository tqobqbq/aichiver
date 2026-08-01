from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from sqlalchemy.orm import Session

from webarchiver.application.failure_payloads import exception_error_kind, failure_payload
from webarchiver.db.models import ApexDomain, CrawlPlan, SiteAiPackage
from webarchiver.db.session import ensure_savepoint_parent_transaction
from webarchiver.site_ai.agent_run_config import (
    agent_max_draft_bytes,
    agent_reference_root,
    agent_repo_root,
    agent_review_package_root,
    agent_run_id,
    agent_run_root,
)
from webarchiver.site_ai.generation_inputs import (
    int_or_none,
    pending_site_ai_package,
    production_site_ai_package,
)
from webarchiver.site_ai.generation_payloads import (
    authored_artifacts,
    crawler_supersedes,
    mapping_or_empty,
    mapping_or_none,
    refusal_package_dir,
    rewrite_context as build_rewrite_context,
)
from webarchiver.site_ai.generation_lease import (
    GENERATION_LEASE_NOTE_KEY,
    GenerationLease,
    GenerationLeaseConflict,
    generation_subject_version,
    release_generation_lease,
    require_generation_lease,
    reserve_generation_lease,
)
from webarchiver.site_ai.governance_locks import (
    SiteAiGovernanceConflict,
    lock_package_governance,
)
from webarchiver.site_ai.package_governance import mark_package_rewrite_started, record_refused_generation
from webarchiver.site_ai.package_materialization import (
    PreparedSitePackage,
    prepare_site_package,
    publish_prepared_site_package,
)
from webarchiver.site_ai.policy import ApexGenerationSignal
from webarchiver.site_ai.round_trip_samples import (
    preferred_round_trip_capture_ids,
    round_trip_samples_for_apex,
)
from webarchiver.site_ai.routing import route_script_id_for_apex
from webarchiver.time import unix_seconds


_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _AgentApexSnapshot:
    id: int
    apex_hostname: str
    route_script_id: int
    status: str
    is_deleted: bool
    notes_json: dict[str, object]


def generate_for_apex(
    db: Session,
    apex: ApexDomain,
    signal: ApexGenerationSignal,
    *,
    now_fn: Callable[[], datetime],
    agent_generation_fn: Callable[..., dict[str, object]],
    storage_factory: Callable[[], Any],
) -> dict[str, object]:
    apex_id = int(apex.id)
    reservation = _reserve_generation(
        db,
        apex_id=apex_id,
        signal=signal,
        now_fn=now_fn,
    )
    if isinstance(reservation, dict):
        return reservation
    lease, apex = reservation

    try:
        generation_result = agent_generation_fn(
            db,
            apex=apex,
            run_root=agent_run_root(),
            run_id=agent_run_id(apex, now_fn()),
            repo_root=agent_repo_root(),
            agent_reference_root=agent_reference_root(),
            max_draft_bytes=agent_max_draft_bytes(),
        )
        db.commit()
        if generation_result.get("status") == "refused":
            return _settle_generation_refusal(
                db,
                lease=lease,
                signal=signal,
                generation_result=generation_result,
                now_fn=now_fn,
            )

        prepared = _prepare_generation_result(
            db,
            apex=apex,
            lease=lease,
            generation_result=generation_result,
            storage_factory=storage_factory,
        )
        apex = _lock_apex(db, lease.apex_domain_id)
        _require_generation_subject(
            apex,
            lease=lease,
            now=now_fn(),
        )
        conflict = _current_generation_package(db, apex_domain_id=apex.id)
        if conflict is not None:
            raise GenerationLeaseConflict(
                f"site AI package {conflict.id} appeared during generation"
            )
        folder = publish_prepared_site_package(db, prepared)
        script_id = int(folder["script_id"])
        _write_generation_note(
            apex,
            status="staging",
            signal=signal,
            extra={
                "script_id": script_id,
                "script_path": folder["script_path"],
                "target_script_id": folder["target_script_id"],
                "site_package_id": folder.get("site_package_id"),
                "trial_run_id": folder.get("trial_run_id"),
                "finished_at": unix_seconds(now_fn()),
                "acceptance": generation_result.get("acceptance"),
                "active_crawl": folder["active_crawl"],
            },
        )
        if not release_generation_lease(apex, lease):
            raise GenerationLeaseConflict("site AI generation lease changed before commit")
        db.commit()
        generation_result["script_path"] = folder["script_path"]
        generation_result["script_folder"] = folder
        return {
            "status": "staging",
            "apex_domain_id": apex.id,
            "apex_hostname": apex.apex_hostname,
            "route_script_id": route_script_id_for_apex(apex),
            "signal": signal.as_dict(),
            "script_id": script_id,
            "script_path": folder["script_path"],
            "script_folder": folder,
            "site_package_id": folder.get("site_package_id"),
            "trial_run_id": folder.get("trial_run_id"),
            "active_crawl": folder["active_crawl"],
            "acceptance": generation_result.get("acceptance"),
            "validation": generation_result.get("validation"),
            "agent": generation_result.get("agent"),
        }
    except Exception as exc:
        _LOGGER.exception(
            "site AI generation failed for apex_domain_id=%s",
            apex_id,
        )
        db.rollback()
        _settle_failed_lease(
            db,
            lease=lease,
            signal=signal,
            failure=exc,
            now_fn=now_fn,
        )
        stale = isinstance(exc, GenerationLeaseConflict)
        db.commit()
        return failure_payload(
            status="failed",
            error_kind="conflict" if stale else exception_error_kind(exc),
            reason=(
                "site_ai_generation_lease_lost"
                if stale
                else "site_ai_generation_failed"
            ),
            next_action="retry_later" if stale else "inspect_logs",
            extras={
                "apex_domain_id": apex_id,
                "signal": signal.as_dict(),
            },
        )


def rewrite_frozen_package(
    db: Session,
    *,
    package_id: int,
    instruction: str | None,
    now_fn: Callable[[], datetime],
    agent_generation_fn: Callable[..., dict[str, object]],
    storage_factory: Callable[[], Any],
) -> dict[str, object]:
    reservation = _reserve_rewrite(
        db,
        package_id=package_id,
        instruction=instruction,
        now_fn=now_fn,
    )
    if isinstance(reservation, dict):
        return reservation
    lease, apex, rewrite_context = reservation

    try:
        generation_result = agent_generation_fn(
            db,
            apex=apex,
            run_root=agent_run_root(),
            run_id=agent_run_id(apex, now_fn()),
            context={"rewrite_context": rewrite_context},
            repo_root=agent_repo_root(),
            agent_reference_root=agent_reference_root(),
            max_draft_bytes=agent_max_draft_bytes(),
        )
        db.commit()
        if generation_result.get("status") == "refused":
            apex, package, current_context = _lock_rewrite_subject(
                db,
                lease=lease,
                instruction=instruction,
                now=now_fn(),
            )
            refused = record_refused_generation(
                db,
                apex_domain_id=apex.id,
                apex_hostname=apex.apex_hostname,
                package_dir=refusal_package_dir(apex.id, lease.token),
                generated_spec=mapping_or_none(
                    generation_result.get("generated_spec")
                ),
                refusal=mapping_or_empty(generation_result.get("refusal")),
                predecessor_package_id=package.id,
            )
            settled_refusal = _settled_refusal_payload(refused)
            if not release_generation_lease(apex, lease):
                raise GenerationLeaseConflict(
                    "site AI rewrite lease changed before commit"
                )
            db.commit()
            return {
                "status": "refused",
                "site_package_id": refused.id,
                "previous_package_id": package.id,
                "previous_package_status": package.status,
                "apex_status": apex.status,
                "refusal": settled_refusal,
                "agent": generation_result.get("agent"),
                "rewrite_context": current_context,
            }

        prepared = _prepare_generation_result(
            db,
            apex=apex,
            lease=lease,
            generation_result=generation_result,
            storage_factory=storage_factory,
            missing_root_error="no non-production staging root for rewrite materialization; refusing to write production (fail closed)",
        )
        apex, package, current_context = _lock_rewrite_subject(
            db,
            lease=lease,
            instruction=instruction,
            now=now_fn(),
        )
        folder = publish_prepared_site_package(db, prepared)
        new_package = (
            db.query(SiteAiPackage)
            .filter(SiteAiPackage.id == folder.get("site_package_id"))
            .one()
        )
        new_package.rewrite_failures = package.rewrite_failures
        mark_package_rewrite_started(
            db,
            package=package,
            rewrite_package_id=new_package.id,
        )
        apex.status = "active"
        if not release_generation_lease(apex, lease):
            raise GenerationLeaseConflict("site AI rewrite lease changed before commit")
        db.commit()
        return {
            "status": "staging",
            "apex_domain_id": apex.id,
            "apex_hostname": apex.apex_hostname,
            "previous_package_id": package.id,
            "site_package_id": new_package.id,
            "trial_run_id": folder.get("trial_run_id"),
            "script_id": int(folder["script_id"]),
            "script_path": folder["script_path"],
            "active_crawl": folder["active_crawl"],
            "rewrite_context": current_context,
            "validation": generation_result.get("validation"),
            "agent": generation_result.get("agent"),
        }
    except Exception as exc:
        db.rollback()
        _settle_failed_lease(
            db,
            lease=lease,
            signal=None,
            failure=exc,
            now_fn=now_fn,
        )
        db.commit()
        raise


def _reserve_generation(
    db: Session,
    *,
    apex_id: int,
    signal: ApexGenerationSignal,
    now_fn: Callable[[], datetime],
) -> tuple[GenerationLease, _AgentApexSnapshot] | dict[str, object]:
    try:
        return _reserve_generation_transaction(
            db,
            apex_id=apex_id,
            signal=signal,
            now_fn=now_fn,
        )
    except BaseException:
        db.rollback()
        raise


def _reserve_generation_transaction(
    db: Session,
    *,
    apex_id: int,
    signal: ApexGenerationSignal,
    now_fn: Callable[[], datetime],
) -> tuple[GenerationLease, _AgentApexSnapshot] | dict[str, object]:
    apex = _lock_apex(db, apex_id)
    blocker, reason = _generation_blocker(db, apex_domain_id=apex.id)
    if blocker is not None:
        db.commit()
        return {
            "status": "skipped",
            "reason": reason,
            "apex_domain_id": apex_id,
        }
    now = now_fn()
    lease = reserve_generation_lease(
        apex,
        operation="generate",
        subject_version=_generation_subject(apex),
        now=now,
    )
    if lease is None:
        db.commit()
        return {
            "status": "skipped",
            "reason": "site_ai_generation_in_progress",
            "apex_domain_id": apex_id,
            "signal": signal.as_dict(),
        }
    apex.site_ai_generation_attempt_count = int(
        apex.site_ai_generation_attempt_count or 0
    ) + 1
    _write_generation_note(
        apex,
        status="running",
        signal=signal,
        extra={
            "started_at": unix_seconds(now),
            "site_ai_generation_attempt_count": (
                apex.site_ai_generation_attempt_count
            ),
        },
    )
    db.flush()
    agent_apex = _agent_apex_snapshot(apex)
    db.commit()
    return lease, agent_apex


def _reserve_rewrite(
    db: Session,
    *,
    package_id: int,
    instruction: str | None,
    now_fn: Callable[[], datetime],
) -> tuple[GenerationLease, _AgentApexSnapshot, dict[str, object]] | dict[str, object]:
    try:
        return _reserve_rewrite_transaction(
            db,
            package_id=package_id,
            instruction=instruction,
            now_fn=now_fn,
        )
    except BaseException:
        db.rollback()
        raise


def _reserve_rewrite_transaction(
    db: Session,
    *,
    package_id: int,
    instruction: str | None,
    now_fn: Callable[[], datetime],
) -> tuple[GenerationLease, _AgentApexSnapshot, dict[str, object]] | dict[str, object]:
    apex, package = lock_package_governance(db, package_id=package_id)
    if package.status != "frozen":
        raise ValueError("site AI package must be frozen before rewrite")
    rewrite_context, subject_version = _rewrite_subject(
        db,
        apex=apex,
        package=package,
        instruction=instruction,
    )
    lease = reserve_generation_lease(
        apex,
        operation="rewrite",
        package_id=int(package.id),
        subject_version=subject_version,
        now=now_fn(),
    )
    if lease is None:
        db.commit()
        return {
            "status": "skipped",
            "reason": "site_ai_generation_in_progress",
            "previous_package_id": int(package.id),
        }
    db.flush()
    agent_apex = _agent_apex_snapshot(apex)
    db.commit()
    return lease, agent_apex, rewrite_context


def _settle_generation_refusal(
    db: Session,
    *,
    lease: GenerationLease,
    signal: ApexGenerationSignal,
    generation_result: dict[str, object],
    now_fn: Callable[[], datetime],
) -> dict[str, object]:
    apex = _lock_apex(db, lease.apex_domain_id)
    _require_generation_subject(apex, lease=lease, now=now_fn())
    blocker = _current_generation_package(db, apex_domain_id=apex.id)
    if blocker is not None:
        raise GenerationLeaseConflict(
            f"site AI package {blocker.id} appeared during generation"
        )
    package = record_refused_generation(
        db,
        apex_domain_id=apex.id,
        apex_hostname=apex.apex_hostname,
        package_dir=refusal_package_dir(apex.id, lease.token),
        generated_spec=mapping_or_none(generation_result.get("generated_spec")),
        refusal=mapping_or_empty(generation_result.get("refusal")),
    )
    settled_refusal = _settled_refusal_payload(package)
    _write_generation_note(
        apex,
        status="refused",
        signal=signal,
        extra={
            "site_package_id": package.id,
            "finished_at": unix_seconds(now_fn()),
            "refusal": settled_refusal,
        },
    )
    if not release_generation_lease(apex, lease):
        raise GenerationLeaseConflict("site AI generation lease changed before commit")
    db.commit()
    return {
        "status": "refused",
        "apex_domain_id": apex.id,
        "apex_hostname": apex.apex_hostname,
        "signal": signal.as_dict(),
        "site_package_id": package.id,
        "refusal": settled_refusal,
        "agent": generation_result.get("agent"),
    }


def _settled_refusal_payload(package: SiteAiPackage) -> dict[str, object]:
    plan = (
        package.change_plan_json
        if isinstance(package.change_plan_json, dict)
        else {}
    )
    return {
        "reason": plan.get("reason") or package.review_note or "LLM refused generation",
        "recommended_action": (
            plan.get("recommended_action") or "keep_default_capture"
        ),
    }


def _lock_rewrite_subject(
    db: Session,
    *,
    lease: GenerationLease,
    instruction: str | None,
    now: datetime,
) -> tuple[ApexDomain, SiteAiPackage, dict[str, object]]:
    if lease.package_id is None:  # pragma: no cover - dataclass invariant
        raise GenerationLeaseConflict("rewrite lease has no package identity")
    apex, package = lock_package_governance(db, package_id=lease.package_id)
    if package.status != "frozen":
        raise SiteAiGovernanceConflict(
            f"site AI package {package.id} is no longer frozen for rewrite"
        )
    context, subject_version = _rewrite_subject(
        db,
        apex=apex,
        package=package,
        instruction=instruction,
    )
    require_generation_lease(
        apex,
        lease,
        subject_version=subject_version,
        now=now,
    )
    conflict = (
        db.query(SiteAiPackage.id)
        .filter(
            SiteAiPackage.apex_domain_id == apex.id,
            SiteAiPackage.id != package.id,
            SiteAiPackage.status.in_(("staging", "candidate")),
        )
        .first()
    )
    if conflict is not None:
        raise GenerationLeaseConflict(
            f"site AI package {int(conflict[0])} appeared during rewrite"
        )
    return apex, package, context


def _settle_failed_lease(
    db: Session,
    *,
    lease: GenerationLease,
    signal: ApexGenerationSignal | None,
    failure: Exception,
    now_fn: Callable[[], datetime],
) -> None:
    apex = _lock_apex(db, lease.apex_domain_id)
    if not release_generation_lease(apex, lease):
        return
    if signal is not None:
        _write_generation_note(
            apex,
            status="failed",
            signal=signal,
            extra={
                "error_kind": exception_error_kind(failure),
                "reason": "site_ai_generation_failed",
                "next_action": "inspect_logs",
                "finished_at": unix_seconds(now_fn()),
            },
        )


def _lock_apex(db: Session, apex_domain_id: int) -> ApexDomain:
    ensure_savepoint_parent_transaction(db)
    apex = (
        db.query(ApexDomain)
        .populate_existing()
        .filter(ApexDomain.id == apex_domain_id)
        .with_for_update()
        .one_or_none()
    )
    if apex is None:
        raise LookupError("apex domain not found")
    return apex


def _agent_apex_snapshot(apex: ApexDomain) -> _AgentApexSnapshot:
    notes = dict(apex.notes_json or {})
    notes.pop(GENERATION_LEASE_NOTE_KEY, None)
    return _AgentApexSnapshot(
        id=int(apex.id),
        apex_hostname=str(apex.apex_hostname),
        route_script_id=int(apex.route_script_id or 0),
        status=str(apex.status),
        is_deleted=bool(apex.is_deleted),
        notes_json=notes,
    )


def _require_generation_subject(
    apex: ApexDomain,
    *,
    lease: GenerationLease,
    now: datetime,
) -> None:
    require_generation_lease(
        apex,
        lease,
        subject_version=_generation_subject(apex),
        now=now,
    )


def _generation_subject(apex: ApexDomain) -> str:
    return generation_subject_version(
        {
            "profile": "site-ai-generation-subject-v1",
            "apex_domain_id": int(apex.id),
            "apex_hostname": str(apex.apex_hostname),
            "route_script_id": int(apex.route_script_id or 0),
            "status": str(apex.status),
            "is_deleted": bool(apex.is_deleted),
        }
    )


def _rewrite_subject(
    db: Session,
    *,
    apex: ApexDomain,
    package: SiteAiPackage,
    instruction: str | None,
) -> tuple[dict[str, object], str]:
    context = build_rewrite_context(
        package,
        instruction=instruction,
        degraded_plans=_degraded_plans(db, package),
    )
    version = generation_subject_version(
        {
            "profile": "site-ai-rewrite-subject-v2",
            "apex_domain_id": int(apex.id),
            "apex_hostname": str(apex.apex_hostname),
            "route_script_id": int(apex.route_script_id or 0),
            "apex_status": str(apex.status),
            "apex_is_deleted": bool(apex.is_deleted),
            "package_id": int(package.id),
            "package_apex_domain_id": int(package.apex_domain_id),
            "package_apex_hostname": str(package.apex_hostname),
            "script_id": (
                int(package.script_id) if package.script_id is not None else None
            ),
            "staging_run_id": str(package.staging_run_id or ""),
            "package_path": str(package.package_path),
            "rewrite_context": context,
        }
    )
    return context, version


def _generation_blocker(
    db: Session,
    *,
    apex_domain_id: int,
) -> tuple[SiteAiPackage | None, str | None]:
    production = production_site_ai_package(db, apex_domain_id=apex_domain_id)
    if production is not None:
        return production, "already_routed"
    pending = pending_site_ai_package(db, apex_domain_id=apex_domain_id)
    if pending is not None:
        return pending, f"site_ai_package_{pending.status}"
    return None, None


def _current_generation_package(
    db: Session,
    *,
    apex_domain_id: int,
) -> SiteAiPackage | None:
    return _generation_blocker(db, apex_domain_id=apex_domain_id)[0]


def _degraded_plans(db: Session, package: SiteAiPackage) -> list[dict[str, object]]:
    """Degraded crawl plans of the previous package — the active-crawl repair
    signal the rewrite agent should address (D7)."""
    if package.script_id is None:
        return []
    rows = (
        db.query(CrawlPlan)
        .filter(CrawlPlan.route_script_id == int(package.script_id), CrawlPlan.status == "degraded")
        .order_by(CrawlPlan.entrypoint.asc())
        .all()
    )
    return [
        {
            "entrypoint": row.entrypoint,
            "interval_seconds": row.interval_seconds,
            "consecutive_failures": row.consecutive_failures,
            "last_error": row.last_error,
        }
        for row in rows
    ]


def _prepare_generation_result(
    db: Session,
    *,
    apex: ApexDomain | _AgentApexSnapshot,
    lease: GenerationLease,
    generation_result: dict[str, object],
    storage_factory: Callable[[], Any],
    missing_root_error: str = "no non-production staging root for materialization; refusing to write production (fail closed)",
) -> PreparedSitePackage:
    script_id = int_or_none(generation_result.get("script_id"))
    target_script_id = int_or_none(generation_result.get("target_script_id"))
    if target_script_id is None:
        target_script_id = script_id
    script_path = generation_result.get("script_path")
    if script_id is None or target_script_id is None or not isinstance(script_path, str) or not script_path:
        raise RuntimeError("generated workflow did not return script_id, target_script_id, and script_path")
    review_root = agent_review_package_root(generation_result)
    if review_root is None:
        raise RuntimeError(missing_root_error)
    authored = authored_artifacts(generation_result)
    apex_id = int(apex.id)
    apex_hostname = str(apex.apex_hostname)
    round_trip_samples = round_trip_samples_for_apex(
        db,
        apex_domain_id=apex_id,
        scripts=authored["scripts"],
        codecs=authored["codecs"],
        router_path=authored["router"],
        storage_factory=storage_factory,
        preferred_capture_ids=preferred_round_trip_capture_ids(
            authored.get("live_checks")
        ),
    )
    db.commit()
    staging_root = review_root.parent / (
        f".{review_root.name}-{lease.token}.prepared"
    )
    if staging_root.exists():
        raise RuntimeError("generation preparation directory already exists")
    return prepare_site_package(
        script_id=script_id,
        target_script_id=target_script_id,
        scripts=authored["scripts"],
        codecs=authored["codecs"],
        router_path=authored["router"],
        apex_hostname=apex_hostname,
        apex_domain_id=apex_id,
        staging_root=staging_root,
        final_root=review_root,
        round_trip_samples_by_codec=round_trip_samples,
        crawler_supersedes=crawler_supersedes(authored),
        active_crawl=authored["active_crawl"],
        plans_module_path=str(authored["plans_module"]) if authored.get("plans_module") else None,
        plans=authored.get("plans") if isinstance(authored.get("plans"), dict) else None,
        live_checks=(
            authored.get("live_checks")
            if isinstance(authored.get("live_checks"), list)
            else None
        ),
    )


def _write_generation_note(
    apex: ApexDomain,
    *,
    status: str,
    signal: ApexGenerationSignal,
    extra: dict[str, object],
) -> None:
    notes = dict(apex.notes_json or {})
    notes["site_ai_generation"] = {
        "profile": "site-ai-generation-state-v1",
        "status": status,
        "signal": signal.as_dict(),
        **extra,
    }
    apex.notes_json = notes


__all__ = ["generate_for_apex", "rewrite_frozen_package"]
