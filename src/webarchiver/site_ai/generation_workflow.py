from __future__ import annotations

from datetime import datetime
from typing import Any, Callable

from sqlalchemy.orm import Session

from webarchiver.application.failure_payloads import exception_error_kind, failure_payload
from webarchiver.db.models import ApexDomain, CrawlPlan, SiteAiPackage
from webarchiver.site_ai.agent_run_config import (
    agent_max_draft_bytes,
    agent_max_switches,
    agent_reference_root,
    agent_repo_root,
    agent_review_package_root,
    agent_run_id,
    agent_run_root,
)
from webarchiver.site_ai.generation_inputs import int_or_none, production_site_ai_package
from webarchiver.site_ai.generation_payloads import (
    authored_artifacts,
    crawler_supersedes,
    mapping_or_empty,
    mapping_or_none,
    refusal_package_dir,
    rewrite_context as build_rewrite_context,
)
from webarchiver.site_ai.package_governance import mark_package_rewrite_started, record_refused_generation
from webarchiver.site_ai.package_materialization import materialize_site_package
from webarchiver.site_ai.policy import ApexGenerationSignal
from webarchiver.site_ai.round_trip_samples import round_trip_samples_for_apex
from webarchiver.site_ai.routing import route_script_id_for_apex


def generate_for_apex(
    db: Session,
    apex: ApexDomain,
    signal: ApexGenerationSignal,
    *,
    now_fn: Callable[[], datetime],
    agent_generation_fn: Callable[..., dict[str, object]],
    storage_factory: Callable[[], Any],
) -> dict[str, object]:
    if production_site_ai_package(db, apex_domain_id=apex.id) is not None:
        return {"status": "skipped", "reason": "already_routed", "apex_domain_id": apex.id}

    apex.site_ai_generation_attempt_count = int(getattr(apex, "site_ai_generation_attempt_count", 0) or 0) + 1
    _write_generation_note(
        apex,
        status="running",
        signal=signal,
        extra={
            "started_at": now_fn().isoformat(),
            "site_ai_generation_attempt_count": apex.site_ai_generation_attempt_count,
        },
    )
    db.commit()

    try:
        generation_result = agent_generation_fn(
            db,
            apex=apex,
            run_root=agent_run_root(),
            run_id=agent_run_id(apex, now_fn()),
            repo_root=agent_repo_root(),
            agent_reference_root=agent_reference_root(),
            max_switches=agent_max_switches(),
            max_draft_bytes=agent_max_draft_bytes(),
        )
        if generation_result.get("status") == "refused":
            package = record_refused_generation(
                db,
                apex_domain_id=apex.id,
                apex_hostname=apex.apex_hostname,
                package_dir=refusal_package_dir(route_script_id_for_apex(apex)),
                generated_spec=mapping_or_none(generation_result.get("generated_spec")),
                refusal=mapping_or_empty(generation_result.get("refusal")),
            )
            _write_generation_note(
                apex,
                status="refused",
                signal=signal,
                extra={
                    "site_package_id": package.id,
                    "finished_at": now_fn().isoformat(),
                    "refusal": generation_result.get("refusal"),
                },
            )
            db.commit()
            return {
                "status": "refused",
                "apex_domain_id": apex.id,
                "apex_hostname": apex.apex_hostname,
                "signal": signal.as_dict(),
                "site_package_id": package.id,
                "refusal": generation_result.get("refusal"),
                "agent": generation_result.get("agent"),
            }

        script_id, folder = _materialize_generation_result(
            db,
            apex=apex,
            generation_result=generation_result,
            storage_factory=storage_factory,
        )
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
                "finished_at": now_fn().isoformat(),
                "acceptance": generation_result.get("acceptance"),
            },
        )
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
            "acceptance": generation_result.get("acceptance"),
            "validation": generation_result.get("validation"),
            "agent": generation_result.get("agent"),
        }
    except Exception as exc:
        db.rollback()
        apex = db.query(ApexDomain).filter(ApexDomain.id == apex.id).one_or_none() or apex
        _write_generation_note(
            apex,
            status="failed",
            signal=signal,
            extra={
                "error_kind": exception_error_kind(exc),
                "reason": "site_ai_generation_failed",
                "next_action": "inspect_logs",
                "finished_at": now_fn().isoformat(),
            },
        )
        db.commit()
        return failure_payload(
            status="failed",
            error_kind=exception_error_kind(exc),
            reason="site_ai_generation_failed",
            next_action="inspect_logs",
            extras={
                "apex_domain_id": apex.id,
                "apex_hostname": apex.apex_hostname,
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
    package = db.query(SiteAiPackage).filter(SiteAiPackage.id == package_id).one_or_none()
    if package is None:
        raise LookupError("site AI package not found")
    if package.status != "frozen":
        raise ValueError("site AI package must be frozen before rewrite")

    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one()
    rewrite_context = build_rewrite_context(
        package,
        instruction=instruction,
        degraded_plans=_degraded_plans(db, package),
    )
    generation_result = agent_generation_fn(
        db,
        apex=apex,
        run_root=agent_run_root(),
        run_id=agent_run_id(apex, now_fn()),
        context={"rewrite_context": rewrite_context},
        repo_root=agent_repo_root(),
        agent_reference_root=agent_reference_root(),
        max_switches=agent_max_switches(),
        max_draft_bytes=agent_max_draft_bytes(),
    )
    if generation_result.get("status") == "refused":
        refused = record_refused_generation(
            db,
            apex_domain_id=apex.id,
            apex_hostname=apex.apex_hostname,
            package_dir=refusal_package_dir(route_script_id_for_apex(apex)),
            generated_spec=mapping_or_none(generation_result.get("generated_spec")),
            refusal=mapping_or_empty(generation_result.get("refusal")),
        )
        mark_package_rewrite_started(db, package=package, rewrite_package_id=refused.id)
        db.commit()
        return {
            "status": "refused",
            "site_package_id": refused.id,
            "refusal": generation_result.get("refusal"),
            "agent": generation_result.get("agent"),
        }

    script_id, folder = _materialize_generation_result(
        db,
        apex=apex,
        generation_result=generation_result,
        storage_factory=storage_factory,
        missing_root_error="no non-production staging root for rewrite materialization; refusing to write production (fail closed)",
    )
    new_package = db.query(SiteAiPackage).filter(SiteAiPackage.id == folder.get("site_package_id")).one()
    new_package.rewrite_failures = package.rewrite_failures
    mark_package_rewrite_started(db, package=package, rewrite_package_id=new_package.id)
    apex.status = "active"
    db.commit()
    return {
        "status": "staging",
        "apex_domain_id": apex.id,
        "apex_hostname": apex.apex_hostname,
        "previous_package_id": package.id,
        "site_package_id": new_package.id,
        "trial_run_id": folder.get("trial_run_id"),
        "script_id": script_id,
        "script_path": folder["script_path"],
        "rewrite_context": rewrite_context,
        "validation": generation_result.get("validation"),
        "agent": generation_result.get("agent"),
    }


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


def _materialize_generation_result(
    db: Session,
    *,
    apex: ApexDomain,
    generation_result: dict[str, object],
    storage_factory: Callable[[], Any],
    missing_root_error: str = "no non-production staging root for materialization; refusing to write production (fail closed)",
) -> tuple[int, dict[str, object]]:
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
    round_trip_samples = round_trip_samples_for_apex(
        db,
        apex_domain_id=apex.id,
        scripts=authored["scripts"],
        codecs=authored["codecs"],
        router_path=authored["router"],
        storage_factory=storage_factory,
    )
    folder = materialize_site_package(
        db,
        script_id=script_id,
        target_script_id=target_script_id,
        scripts=authored["scripts"],
        codecs=authored["codecs"],
        router_path=authored["router"],
        apex_hostname=apex.apex_hostname,
        apex_domain_id=apex.id,
        root=review_root,
        round_trip_samples_by_codec=round_trip_samples,
        crawler_supersedes=crawler_supersedes(authored),
        plans_module_path=str(authored["plans_module"]) if authored.get("plans_module") else None,
        plans=authored.get("plans") if isinstance(authored.get("plans"), dict) else None,
        live_checks=(
            authored.get("live_checks")
            if isinstance(authored.get("live_checks"), list)
            else None
        ),
    )
    return script_id, folder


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
