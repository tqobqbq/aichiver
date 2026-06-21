from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy.orm import Session

from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import ApexDomain, CrawlerScript, SiteAiPackage, SiteAiRecordView, SiteAiTrialRun
from webarchiver.site_ai.contracts import PRODUCTION_PACKAGE_STATUSES, SiteAiPackageManifest
from webarchiver.site_ai.gitops import package_git_baseline, snapshot_candidate_package
from webarchiver.site_ai.kadoa_gate import validate_historical_acceptance
from webarchiver.site_ai.records import STAGING_STAGE, clear_staging_records, promote_staging_records
from webarchiver.site_ai.review_assets import append_review_event
from webarchiver.site_ai.runtime_assertions import SiteAiAssertionError
from webarchiver.storage.factory import build_artifact_storage

REQUIRED_CONSECUTIVE_SUCCESSES = 10
MAX_REWRITE_FAILURES = 5
PRODUCTION_FINALIZE_THRESHOLD = 10


def create_staging_package(
    db: Session,
    *,
    apex_domain_id: int,
    apex_hostname: str,
    script_id: int,
    package_dir: Path,
    manifest: SiteAiPackageManifest,
    template_meta: dict[str, object],
    change_plan: dict[str, object],
) -> tuple[SiteAiPackage, SiteAiTrialRun]:
    staging_run_id = _new_staging_run_id()
    package = SiteAiPackage(
        apex_domain_id=apex_domain_id,
        apex_hostname=apex_hostname,
        script_id=script_id,
        package_path=str(package_dir),
        package_version=manifest.package_version,
        status="staging",
        staging_run_id=staging_run_id,
        manifest_json=manifest.model_dump(mode="json", exclude_none=True),
        contract_json=dict(template_meta),
        change_plan_json=change_plan,
    )
    db.add(package)
    db.flush()
    package.candidate_git_ref = _git_ref(package_git_baseline(package_path=str(package_dir)))
    trial = _create_trial_run(db, package=package)
    db.flush()
    return package, trial


def staging_package_for_apex(db: Session, apex_domain_id: int) -> SiteAiPackage | None:
    return (
        db.query(SiteAiPackage)
        .filter(
            SiteAiPackage.apex_domain_id == apex_domain_id,
            SiteAiPackage.status == "staging",
        )
        .order_by(SiteAiPackage.id.desc())
        .first()
    )


def candidate_package_for_apex(db: Session, apex_domain_id: int) -> SiteAiPackage | None:
    return (
        db.query(SiteAiPackage)
        .filter(
            SiteAiPackage.apex_domain_id == apex_domain_id,
            SiteAiPackage.status == "candidate",
        )
        .order_by(SiteAiPackage.id.desc())
        .first()
    )


def frozen_package_for_apex(db: Session, apex_domain_id: int) -> SiteAiPackage | None:
    return (
        db.query(SiteAiPackage)
        .filter(
            SiteAiPackage.apex_domain_id == apex_domain_id,
            SiteAiPackage.status == "frozen",
        )
        .order_by(SiteAiPackage.id.desc())
        .first()
    )


def latest_trial_run(db: Session, package: SiteAiPackage) -> SiteAiTrialRun:
    trial = (
        db.query(SiteAiTrialRun)
        .filter(SiteAiTrialRun.site_package_id == package.id)
        .order_by(SiteAiTrialRun.id.desc())
        .first()
    )
    if trial is not None:
        return trial
    trial = _create_trial_run(db, package=package)
    db.flush()
    return trial


def package_for_script(db: Session, script_id: int) -> SiteAiPackage | None:
    return (
        db.query(SiteAiPackage)
        .filter(SiteAiPackage.script_id == script_id)
        .order_by(SiteAiPackage.id.desc())
        .first()
    )


def current_trial_run(db: Session, package: SiteAiPackage) -> SiteAiTrialRun:
    trial = (
        db.query(SiteAiTrialRun)
        .filter(
            SiteAiTrialRun.site_package_id == package.id,
            SiteAiTrialRun.status == "running",
        )
        .order_by(SiteAiTrialRun.id.desc())
        .first()
    )
    if trial is not None:
        return trial
    trial = _create_trial_run(db, package=package)
    db.flush()
    return trial


def record_trial_success(db: Session, *, package: SiteAiPackage, trial: SiteAiTrialRun) -> SiteAiTrialRun:
    trial.executed_url_count += 1
    trial.successful_url_count += 1
    trial.consecutive_successes += 1
    package.consecutive_successes = trial.consecutive_successes
    required = _required_successes(package)
    if trial.consecutive_successes >= required:
        trial.status = "candidate"
        trial.acceptance_status = "accepted"
        trial.acceptance_reason = "required_consecutive_successes_satisfied"
        package.status = "candidate"
    else:
        trial.acceptance_status = "not_evaluated"
        trial.acceptance_reason = "awaiting_required_consecutive_successes"
    db.flush()
    return trial


def record_trial_failure(
    db: Session,
    *,
    package: SiteAiPackage,
    trial: SiteAiTrialRun,
    failure: Exception,
) -> SiteAiTrialRun:
    trial.executed_url_count += 1
    trial.failed_url_count += 1
    trial.consecutive_successes = 0
    trial.status = "failed"
    trial.acceptance_status = "needs_review"
    trial.acceptance_reason = "trial_assert_or_runtime_failure"
    package.consecutive_successes = 0
    package.rewrite_failures += 1
    package.status = "frozen"
    package.failure_summary_json = compact_failure_evidence(failure, rewrite_failures=package.rewrite_failures)
    clear_staging_records(db, package=package)
    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one_or_none()
    if apex is not None:
        apex.status = "paused"
    db.flush()
    return trial


def freeze_package_for_failure(
    db: Session,
    *,
    package: SiteAiPackage,
    failure: Exception,
) -> SiteAiPackage:
    package.status = "frozen"
    package.failure_summary_json = compact_failure_evidence(failure, rewrite_failures=package.rewrite_failures)
    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one_or_none()
    if apex is not None:
        apex.status = "paused"
    db.flush()
    return package


def approve_candidate_package(
    db: Session,
    *,
    package_id: int,
    review_note: str | None = None,
    require_git_commit: bool = True,
) -> SiteAiPackage:
    package = db.query(SiteAiPackage).filter(SiteAiPackage.id == package_id).one_or_none()
    if package is None:
        raise LookupError("site AI package not found")
    if package.status != "candidate":
        raise ValueError(f"site_ai package {package_id} has status {package.status!r}, expected candidate")
    if package.script_id is None:
        raise ValueError("site_ai package has no script_id")
    staging_count = (
        db.query(SiteAiRecordView)
        .filter(
            SiteAiRecordView.site_package_id == package.id,
            SiteAiRecordView.stage == STAGING_STAGE,
            SiteAiRecordView.is_deleted.is_(False),
        )
        .count()
    )
    if staging_count <= 0:
        raise ValueError("site_ai package has no staging record_view rows to promote")
    from webarchiver.site_ai.site_packages import promote_site_package_files

    _assert_historical_acceptance(db, package=package)
    promote_site_package_files(db, package=package)
    script = db.query(CrawlerScript).filter(CrawlerScript.id == package.script_id).one()
    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one()
    promoted_count = promote_staging_records(db, package=package)
    if promoted_count <= 0:
        raise ValueError("site_ai package has no staging record_view rows to promote")
    git_approval = snapshot_candidate_package(
        package_path=package.package_path,
        apex_hostname=package.apex_hostname,
        package_id=package.id,
    )
    if require_git_commit and (not git_approval.get("managed") or not git_approval.get("commit")):
        raise ValueError(f"site_ai package cannot be approved without a Git commit: {git_approval.get('reason') or git_approval.get('error') or 'commit_failed'}")
    now = datetime.now(UTC)
    (
        db.query(SiteAiPackage)
        .filter(
            SiteAiPackage.apex_domain_id == package.apex_domain_id,
            SiteAiPackage.status.in_(PRODUCTION_PACKAGE_STATUSES),
            SiteAiPackage.id != package.id,
        )
        .update({"status": "frozen"}, synchronize_session=False)
    )
    package.status = "approved"
    package.reviewed_at = now
    package.approved_at = now
    package.review_note = review_note
    package.failure_summary_json = None
    package.approved_git_commit = _git_commit(git_approval)
    script.reviewed_at = now
    script.review_note = review_note
    script.status = ScriptStatus.ACTIVE
    script.is_active = True
    apex.route_script_id = script.id
    apex.status = "active"
    db.flush()
    return package


def _assert_historical_acceptance(db: Session, *, package: SiteAiPackage) -> None:
    """Kadoa acceptance gate: rewritten packages must preserve historical records."""
    superseded_script_ids = _superseded_script_ids(package)
    previous = (
        db.query(SiteAiPackage)
        .join(SiteAiRecordView, SiteAiRecordView.site_package_id == SiteAiPackage.id)
        .filter(
            SiteAiPackage.apex_domain_id == package.apex_domain_id,
            SiteAiPackage.id != package.id,
            SiteAiPackage.status.in_(PRODUCTION_PACKAGE_STATUSES),
            SiteAiRecordView.stage == "production",
            SiteAiRecordView.is_deleted.is_(False),
        )
        .order_by(SiteAiPackage.id.desc())
        .first()
    )
    if previous is None:
        return
    old_rows_query = db.query(SiteAiRecordView).filter(
        SiteAiRecordView.site_package_id == previous.id,
        SiteAiRecordView.stage == "production",
        SiteAiRecordView.is_deleted.is_(False),
    )
    if superseded_script_ids:
        old_rows_query = old_rows_query.filter(SiteAiRecordView.script_id.in_(superseded_script_ids))
    old_rows = old_rows_query.order_by(SiteAiRecordView.id.asc()).all()
    if not old_rows:
        return
    old_payloads = [_record_payload(row) for row in old_rows]
    new_payloads = _candidate_reextract_payloads(db, package=package, historical_rows=old_rows)
    issues: list[dict[str, object]] = []
    checked_records = 0
    for row, old_payload, new_payload in zip(old_rows, old_payloads, new_payloads, strict=True):
        old_meta = _historical_codec_meta(db, package=previous, row=row)
        new_meta = new_payload.pop("_codec_meta", None)
        result = validate_historical_acceptance(
            [old_payload],
            [new_payload],
            old_key_fields=_record_key_fields(old_meta),
            new_key_fields=_record_key_fields(new_meta),
            schema_migration=_schema_migration(new_meta),
        )
        checked_records += result.checked_records
        if not result.accepted:
            issues.extend(result.to_json()["issues"])
    if not issues:
        return
    raise SiteAiAssertionError(
        "historical record acceptance gate failed",
        failure_kind="historical_acceptance_fail",
        evidence={
            "previous_package_id": previous.id,
            "candidate_package_id": package.id,
            "reextract_used": True,
            "status": "rejected",
            "checked_records": checked_records,
            "issues": issues,
        },
        )


def _superseded_script_ids(package: SiteAiPackage) -> list[int]:
    manifest = package.manifest_json if isinstance(package.manifest_json, dict) else {}
    try:
        parsed = SiteAiPackageManifest.model_validate(manifest)
    except Exception:
        return []
    ids = [row.supersedes for row in parsed.crawlers if row.supersedes is not None]
    return sorted({int(value) for value in ids if isinstance(value, int) and not isinstance(value, bool) and value > 0})


def _record_payload(row: SiteAiRecordView) -> dict[str, object]:
    record = dict(row.record_json or {})
    quality = record.pop("_codec_quality", None)
    payload: dict[str, object] = {"record": record}
    if isinstance(quality, dict):
        payload["quality"] = quality
    return payload


def _candidate_reextract_payloads(
    db: Session,
    *,
    package: SiteAiPackage,
    historical_rows: list[SiteAiRecordView],
) -> list[dict[str, object]]:
    """Re-run the candidate codec against historical artifact HTML.

    Kadoa acceptance is a deterministic replay gate, not a comparison against the
    candidate's current staging rows. If historical production rows no longer
    carry artifact references, the package lacks the evidence required to approve
    a rewrite safely and must fail closed.
    """
    refs = [_artifact_id_from_record(row.record_json or {}) for row in historical_rows]
    missing_ref_count = sum(ref is None for ref in refs)
    if not refs or missing_ref_count:
        raise SiteAiAssertionError(
            "historical artifact references are incomplete",
            failure_kind="historical_acceptance_fail",
            evidence={
                "candidate_package_id": package.id,
                "historical_record_count": len(historical_rows),
                "missing_artifact_ref_count": missing_ref_count or len(historical_rows),
            },
        )
    from webarchiver.db.models import Artifact
    from webarchiver.replay.render_interpretation import _decode_with_charset_detection
    from webarchiver.script_runtime.loader import load_script_module
    from webarchiver.site_ai.site_packages import load_codec
    from webarchiver.site_ai.template_tree import assert_extract

    storage = build_artifact_storage()
    payloads: list[dict[str, object]] = []
    router = None
    router_path = Path(package.package_path) / "router.py"
    if router_path.is_file():
        router = load_script_module(str(router_path))
    for row, artifact_id in zip(historical_rows, refs, strict=True):
        artifact = db.query(Artifact).filter(Artifact.id == artifact_id, Artifact.is_deleted.is_(False)).one_or_none()
        if artifact is None:
            raise SiteAiAssertionError(
                "historical artifact is missing",
                failure_kind="historical_acceptance_fail",
                evidence={"candidate_package_id": package.id, "artifact_id": artifact_id},
            )
        try:
            raw = storage.get_bytes(artifact.storage_path)
        except FileNotFoundError as exc:
            raise SiteAiAssertionError(
                "historical artifact bytes are missing",
                failure_kind="historical_acceptance_fail",
                evidence={"candidate_package_id": package.id, "artifact_id": artifact_id, "storage_path": artifact.storage_path},
            ) from exc
        html, ok, error = _decode_with_charset_detection(raw, content_type="text/html")
        if not ok or html is None:
            raise SiteAiAssertionError(
                "historical artifact cannot be decoded",
                failure_kind="historical_acceptance_fail",
                evidence={"candidate_package_id": package.id, "artifact_id": artifact_id, "decode_error": error},
            )
        script_path = _route_candidate_script(router, package.package_path, str(row.source_url))
        plan = load_codec(Path(package.package_path), script_path=script_path)
        result = assert_extract(plan, html)
        if result.status != "ok":
            raise SiteAiAssertionError(
                "candidate codec failed on historical artifact",
                failure_kind="historical_acceptance_fail",
                evidence={
                    "candidate_package_id": package.id,
                    "artifact_id": artifact_id,
                    "url": row.source_url,
                    "status": result.status,
                    "drift": [item.to_json() for item in result.drift[:5]],
                    "quality": result.quality,
                },
            )
        record = dict(result.extracted)
        record.setdefault("source_url", row.source_url)
        payloads.append({
            "record": record,
            "quality": result.quality,
            "residual_breakdown": result.residual_breakdown,
            "status": result.status,
            "drift": [item.to_json() for item in result.drift[:5]],
            "_codec_meta": dict(plan.meta),
        })
    return payloads


def _artifact_id_from_record(record: dict[str, object]) -> int | None:
    refs = record.get("artifact_refs")
    if not isinstance(refs, dict):
        return None
    candidates = [refs.get("useful_payload"), *refs.values()]
    for item in candidates:
        if isinstance(item, dict):
            value = item.get("artifact_id")
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                return value
    return None


def _route_candidate_script(router: object | None, package_path: str, url: str) -> str | None:
    route_url = getattr(router, "route_url", None)
    if not callable(route_url):
        raise SiteAiAssertionError(
            "candidate package router is missing route_url",
            failure_kind="historical_acceptance_fail",
            evidence={"candidate_package_path": package_path, "url": url, "status": "unrouted"},
        )
    routed = route_url(url)
    if not isinstance(routed, str) or not routed.strip():
        raise SiteAiAssertionError(
            "candidate package router did not select a script for historical artifact",
            failure_kind="historical_acceptance_fail",
            evidence={"candidate_package_path": package_path, "url": url, "status": "unrouted"},
        )
    package_dir = Path(package_path).expanduser().resolve(strict=False)
    routed_path = Path(routed).expanduser()
    resolved = routed_path.resolve(strict=False) if routed_path.is_absolute() else (package_dir / routed_path).resolve(strict=False)
    try:
        resolved.relative_to(package_dir)
    except ValueError as exc:
        raise SiteAiAssertionError(
            "candidate package router selected a script outside the package",
            failure_kind="historical_acceptance_fail",
            evidence={"candidate_package_path": package_path, "url": url, "status": "unrouted", "script_path": routed},
        ) from exc
    return str(resolved)


def _historical_codec_meta(db: Session, *, package: SiteAiPackage, row: SiteAiRecordView) -> object:
    from webarchiver.site_ai.site_packages import SitePackageError, load_codec

    script = db.query(CrawlerScript).filter(CrawlerScript.id == row.script_id).one_or_none()
    if script is not None:
        try:
            return dict(load_codec(Path(package.package_path), script_path=script.script_path).meta)
        except SitePackageError as exc:
            legacy_without_routed_codec = (
                "crawler codec not found" in str(exc)
                or "crawler script path escapes package root" in str(exc)
            )
            if not legacy_without_routed_codec:
                raise
    return package.contract_json


def _record_key_fields(contract_json: object) -> list[str]:
    contract = contract_json if isinstance(contract_json, dict) else {}
    schema = contract.get("record_schema") if isinstance(contract.get("record_schema"), dict) else {}
    keys = schema.get("key_fields")
    if not isinstance(keys, list):
        return ["source_url"]
    normalized = [str(item).strip() for item in keys if str(item).strip()]
    return normalized or ["source_url"]


def _schema_migration(contract_json: object) -> dict[str, object] | None:
    contract = contract_json if isinstance(contract_json, dict) else {}
    migration = contract.get("schema_migration")
    return dict(migration) if isinstance(migration, dict) else None


def reject_candidate_package(db: Session, *, package_id: int, review_note: str | None = None) -> SiteAiPackage:
    package = db.query(SiteAiPackage).filter(SiteAiPackage.id == package_id).one_or_none()
    if package is None:
        raise LookupError("site AI package not found")
    if package.status not in {"candidate", "staging", "frozen"}:
        raise ValueError(f"site_ai package {package_id} cannot be rejected from status {package.status!r}")
    clear_staging_records(db, package=package)
    _drop_trial_schemas(db, package=package)
    from webarchiver.site_ai.site_packages import discard_review_package_files

    discard_review_package_files(package=package)
    package.status = "refused"
    package.reviewed_at = datetime.now(UTC)
    package.review_note = review_note
    # Rejection resolves the freeze; the transient failure evidence is no longer
    # needed by any consumer, so delete it rather than persist it indefinitely.
    package.failure_summary_json = None
    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one_or_none()
    if apex is not None:
        apex.status = "active"
    db.flush()
    return package


def _drop_trial_schemas(db: Session, *, package: SiteAiPackage) -> None:
    bind = db.get_bind()
    if bind is None or bind.dialect.name != "postgresql":
        return
    from webarchiver.route_packages.trial_staging import RoutePackageTrialStaging

    staging = RoutePackageTrialStaging()
    trials = db.query(SiteAiTrialRun).filter(SiteAiTrialRun.site_package_id == package.id).all()
    for trial in trials:
        staging.drop_schema(db, staging.schema_name(package.id, trial.id))


def record_refused_generation(
    db: Session,
    *,
    apex_domain_id: int,
    apex_hostname: str,
    package_dir: Path,
    generated_spec: dict[str, object] | None,
    refusal: dict[str, object],
) -> SiteAiPackage:
    change_plan = _refusal_change_plan(generated_spec, refusal)
    package = SiteAiPackage(
        apex_domain_id=apex_domain_id,
        apex_hostname=apex_hostname,
        script_id=None,
        package_path=str(package_dir),
        package_version="refused",
        status="refused",
        manifest_json={"status": "refused", "apex_hostname": apex_hostname},
        contract_json=generated_spec or {},
        change_plan_json=change_plan,
        review_note=str(refusal.get("reason") or "LLM refused generation"),
    )
    db.add(package)
    db.flush()
    append_review_event(
        package.package_path,
        event="refuse_generation",
        payload={"profile": "site-ai-refusal-v1", **package.change_plan_json},
    )
    return package


def _refusal_change_plan(generated_spec: dict[str, object] | None, refusal: dict[str, object]) -> dict[str, object]:
    if isinstance(generated_spec, dict) and isinstance(generated_spec.get("change_plan"), dict):
        plan = dict(generated_spec["change_plan"])
        plan.setdefault("recommended_action", refusal.get("recommended_action") or "keep_default_capture")
        return plan
    return {
        "decision": "refuse_generation",
        "reason": str(refusal.get("reason") or "LLM refused generation"),
        "change_type": "refusal",
        "recommended_action": refusal.get("recommended_action") or "keep_default_capture",
        "render_impact": "No site AI renderer will be promoted.",
        "rollback_plan": "Continue default capture.",
    }


def record_production_success(db: Session, *, package: SiteAiPackage) -> SiteAiPackage:
    package.production_success_count = (package.production_success_count or 0) + 1
    checkpoint_action = (package.review_checkpoint_json or {}).get("action")
    review_pending = checkpoint_action in {"llm_review_due", "human_finalize_due", "human_review_continue", "finalized"}
    # Single-fire: arm the LLM review exactly once, on the capture that crosses the
    # threshold. The counter never resets, so a later `update_notes`/`continue`/git-fail
    # decision that clears the checkpoint action can never re-open the auto review (§12.1).
    if (
        package.status == "approved"
        and package.production_success_count == PRODUCTION_FINALIZE_THRESHOLD
        and not review_pending
    ):
        package.review_checkpoint_json = {
            "profile": "site-ai-final-review-checkpoint-v1",
            "threshold": PRODUCTION_FINALIZE_THRESHOLD,
            "production_success_count": package.production_success_count,
            "action": "llm_review_due",
            "raw_html_included": False,
            "created_at": datetime.now(UTC).isoformat(),
        }
    db.flush()
    return package


def record_human_instruction(
    db: Session,
    *,
    package_id: int,
    instruction: str,
    reviewer: str | None = None,
) -> SiteAiPackage:
    text = instruction.strip()
    if not text:
        raise ValueError("instruction is required")
    package = db.query(SiteAiPackage).filter(SiteAiPackage.id == package_id).one_or_none()
    if package is None:
        raise LookupError("site AI package not found")
    clear_staging_records(db, package=package)
    package.status = "frozen"
    package.consecutive_successes = 0
    package.review_note = text
    package.failure_summary_json = {
        "profile": "site-ai-human-rewrite-instruction-v1",
        "action": "freeze_apex_and_request_llm_rewrite",
        "instruction": text[:1000],
        "reviewer": reviewer,
        "raw_html_included": False,
        "created_at": datetime.now(UTC).isoformat(),
    }
    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one_or_none()
    if apex is not None:
        apex.status = "paused"
    append_review_event(package.package_path, event="human_instruction", payload=package.failure_summary_json)
    db.flush()
    return package


def mark_package_rewrite_started(db: Session, *, package: SiteAiPackage, rewrite_package_id: int) -> SiteAiPackage:
    package.status = "refused"
    package.review_note = f"rewritten by site AI package {rewrite_package_id}"
    # Failure evidence is persisted only long enough to drive the rewrite that
    # consumes it: rewrite_frozen_package reads failure_summary_json into the
    # rewrite prompt before reaching this point. Once a rewrite has started the
    # evidence has served its purpose, so delete it instead of letting it linger.
    evidence_cleared = package.failure_summary_json is not None
    package.failure_summary_json = None
    append_review_event(
        package.package_path,
        event="rewrite_started",
        payload={
            "profile": "site-ai-rewrite-started-v1",
            "rewrite_package_id": rewrite_package_id,
            "failure_evidence_cleared": evidence_cleared,
            "raw_html_included": False,
        },
    )
    db.flush()
    return package


def record_production_review_decision(
    db: Session,
    *,
    package_id: int,
    decision: str,
    reviewer: str | None = None,
    note: str | None = None,
) -> SiteAiPackage:
    package = db.query(SiteAiPackage).filter(SiteAiPackage.id == package_id).one_or_none()
    if package is None:
        raise LookupError("site AI package not found")
    normalized = decision.strip().lower()
    if normalized not in {"continue", "finalize", "freeze_and_rewrite", "request_human_review", "update_notes"}:
        raise ValueError("invalid production review decision")
    if normalized == "finalize" and (package.review_checkpoint_json or {}).get("action") != "human_finalize_due":
        raise ValueError("finalize requires a completed LLM production review")
    payload = {
        "profile": "site-ai-production-review-decision-v1",
        "decision": normalized,
        "reviewer": reviewer,
        "note": note,
        "raw_html_included": False,
        "created_at": datetime.now(UTC).isoformat(),
    }
    append_review_event(package.package_path, event="production_review", payload=payload)
    if normalized in {"freeze_and_rewrite", "request_human_review"}:
        package.status = "frozen"
        apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one_or_none()
        if apex is not None:
            apex.status = "paused"
        payload["git_review_snapshot"] = snapshot_candidate_package(
            package_path=package.package_path,
            apex_hostname=package.apex_hostname,
            package_id=package.id,
        )
    elif package.status in PRODUCTION_PACKAGE_STATUSES:
        if normalized == "finalize":
            package.status = "finalized"
            package.reviewed_at = datetime.now(UTC)
            payload["action"] = "finalized"
        elif normalized == "continue":
            payload["action"] = "human_review_continue"
        git_review = snapshot_candidate_package(
            package_path=package.package_path,
            apex_hostname=package.apex_hostname,
            package_id=package.id,
            message=f"Record site AI production review for {package.apex_hostname} #{package.id}",
        )
        payload["git_review_snapshot"] = git_review
        if git_review.get("commit"):
            package.approved_git_commit = _git_commit(git_review)
        else:
            payload["action"] = "review_git_commit_unavailable"
    package.review_checkpoint_json = payload
    db.flush()
    return package


def approve_autonomy(
    db: Session,
    *,
    package_id: int,
    review_note: str | None = None,
    resource_apply: dict[str, object] | None = None,
) -> SiteAiPackage:
    package = db.query(SiteAiPackage).filter(SiteAiPackage.id == package_id).one_or_none()
    if package is None:
        raise LookupError("site AI package not found")
    if package.status != "approved":
        raise ValueError("site_ai autonomy requires an approved package")
    manifest = dict(package.manifest_json or {})
    autonomy = dict(manifest.get("autonomy") or {})
    if autonomy.get("enabled") is not True:
        raise ValueError("site_ai package manifest does not enable autonomy")
    package.status = "autonomous"
    package.review_note = review_note
    append_review_event(
        package.package_path,
        event="autonomy_approved",
        payload={"profile": "site-ai-autonomy-approval-v1", "review_note": review_note, "resource_apply": resource_apply or {}},
    )
    db.flush()
    return package


def compact_failure_evidence(failure: Exception, *, rewrite_failures: int) -> dict[str, object]:
    evidence = getattr(failure, "evidence", None)
    payload = {
        "profile": "site-ai-compact-failure-evidence-v1",
        "failure_kind": str(getattr(failure, "failure_kind", type(failure).__name__)),
        "message": str(failure)[:300],
        "rewrite_failures": rewrite_failures,
        "raw_html_included": False,
    }
    if isinstance(evidence, dict):
        payload["evidence"] = _compact_mapping(evidence)
    if rewrite_failures >= MAX_REWRITE_FAILURES:
        payload["action"] = "hold_for_human"
    else:
        payload["action"] = "freeze_apex_and_request_llm_rewrite"
    return payload


def _create_trial_run(db: Session, *, package: SiteAiPackage) -> SiteAiTrialRun:
    staging_run_id = package.staging_run_id or _new_staging_run_id()
    package.staging_run_id = staging_run_id
    trial = SiteAiTrialRun(
        site_package_id=package.id,
        apex_domain_id=package.apex_domain_id,
        script_id=package.script_id,
        staging_run_id=staging_run_id,
        rewrite_attempt=package.rewrite_failures,
    )
    db.add(trial)
    return trial


def _required_successes(package: SiteAiPackage) -> int:
    manifest = package.manifest_json if isinstance(package.manifest_json, dict) else {}
    policy = manifest.get("trial_policy") if isinstance(manifest, dict) else None
    value = policy.get("required_consecutive_successes") if isinstance(policy, dict) else None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return REQUIRED_CONSECUTIVE_SUCCESSES
    return value


def _new_staging_run_id() -> str:
    return f"staging-{uuid4().hex[:16]}"


def _git_ref(payload: dict[str, object]) -> str | None:
    value = payload.get("commit")
    return str(value) if isinstance(value, str) and value else None


def _git_commit(payload: dict[str, object]) -> str | None:
    value = payload.get("approved_commit") or payload.get("commit")
    return str(value) if isinstance(value, str) and value else None


def _compact_mapping(value: dict[str, object]) -> dict[str, object]:
    compact: dict[str, object] = {}
    for key, item in value.items():
        if isinstance(item, str):
            compact[key] = item[:300]
        elif isinstance(item, (int, float, bool)) or item is None:
            compact[key] = item
        elif isinstance(item, list):
            compact[key] = [str(part)[:120] for part in item[:10]]
        elif isinstance(item, dict):
            compact[key] = _compact_mapping(item)
    return compact
