from __future__ import annotations

import hashlib
from typing import Any, Callable

from sqlalchemy.orm import Session

from webarchiver.db.models import SiteAiPackage, SiteAiRecordView
from webarchiver.site_ai.governance import record_production_review_decision
from webarchiver.site_ai.records import PRODUCTION_STAGE
from webarchiver.site_ai.review_assets import append_review_event, read_global_assets, read_package_assets, write_global_asset, write_package_asset


LOCAL_NOTE_KEYS = {"local_notes", "route_notes", "known_failures"}


def run_due_production_review(
    db: Session,
    *,
    package: SiteAiPackage,
    provider_factory: Callable[[], Any] | None = None,
) -> dict[str, object] | None:
    checkpoint = package.review_checkpoint_json if isinstance(package.review_checkpoint_json, dict) else {}
    if checkpoint.get("action") != "llm_review_due":
        return None
    provider = (provider_factory or _default_provider_factory)()
    review = getattr(provider, "review_site_ai_production", None)
    if not callable(review):
        checkpoint["llm_review_status"] = "unavailable"
        checkpoint["llm_review_error"] = "provider_missing_review_site_ai_production"
        package.review_checkpoint_json = checkpoint
        db.flush()
        return checkpoint
    summary = production_review_summary(db, package=package, checkpoint=checkpoint)
    try:
        decision = review(summary=summary)
    except Exception as exc:
        checkpoint["llm_review_status"] = "failed"
        checkpoint["llm_review_error"] = type(exc).__name__
        package.review_checkpoint_json = checkpoint
        db.flush()
        return checkpoint
    decision_text = str(decision.get("decision") or "").strip().lower() if isinstance(decision, dict) else ""
    if decision_text not in {"continue", "freeze_and_rewrite", "request_human_review", "update_notes"}:
        checkpoint["llm_review_status"] = "failed"
        checkpoint["llm_review_error"] = "invalid_decision"
        package.review_checkpoint_json = checkpoint
        db.flush()
        return checkpoint
    note_updates = _apply_note_updates(package, decision) if decision_text == "update_notes" and isinstance(decision, dict) else []
    note = str(decision.get("note") or decision.get("reason") or "LLM production review")[:1000]
    record_production_review_decision(
        db,
        package_id=package.id,
        decision=decision_text,
        reviewer="llm_production_reviewer",
        note=note,
    )
    package.review_checkpoint_json = {
        **(package.review_checkpoint_json or {}),
        "llm_review_status": "completed",
        "llm_review_summary": summary,
        "llm_review_decision": decision,
        "llm_note_updates": note_updates,
    }
    db.flush()
    return package.review_checkpoint_json


def _apply_note_updates(package: SiteAiPackage, decision: dict[str, object]) -> list[dict[str, object]]:
    updates = decision.get("note_updates")
    if not isinstance(updates, list):
        return []
    applied: list[dict[str, object]] = []
    for raw in updates[:20]:
        if not isinstance(raw, dict):
            continue
        scope = str(raw.get("scope") or "").strip().lower()
        key = str(raw.get("key") or "").strip()
        content = str(raw.get("content") or "")
        if scope == "global":
            if key and key != "global_notes":
                continue
            path = write_global_asset("global_notes", content)
            event = {"profile": "site-ai-production-review-note-update-v1", "scope": "global", "key": "global_notes", "path": path}
        elif scope == "local" and key in LOCAL_NOTE_KEYS:
            path = write_package_asset(package.package_path, key, content)
            event = {"profile": "site-ai-production-review-note-update-v1", "scope": "local", "key": key, "path": path}
        else:
            continue
        append_review_event(package.package_path, event="production_review_note_update", payload=event)
        applied.append(event)
    return applied


def production_review_summary(db: Session, *, package: SiteAiPackage, checkpoint: dict[str, object]) -> dict[str, object]:
    rows = (
        db.query(SiteAiRecordView)
        .filter(
            SiteAiRecordView.site_package_id == package.id,
            SiteAiRecordView.stage == PRODUCTION_STAGE,
            SiteAiRecordView.is_deleted.is_(False),
        )
        .order_by(SiteAiRecordView.id.desc())
        .limit(20)
        .all()
    )
    return {
        "profile": "site-ai-production-review-summary-v1",
        "package": {
            "id": package.id,
            "apex_hostname": package.apex_hostname,
            "status": package.status,
            "package_version": package.package_version,
            "approved_git_tag": package.approved_git_tag,
            "approved_git_commit": package.approved_git_commit,
            "production_success_count": package.production_success_count,
        },
        "checkpoint": checkpoint,
        "change_plan": package.change_plan_json or {},
        "contract": _compact_contract(package.contract_json),
        "failure_summary": package.failure_summary_json or {},
        "notes": _notes_summary(package),
        "recent_records": [_compact_record(row) for row in rows],
        "raw_html_included": False,
    }


def _notes_summary(package: SiteAiPackage) -> dict[str, object]:
    local = read_package_assets(package.package_path)
    global_assets = read_global_assets()
    return {
        "local": {key: _text_digest(value) for key, value in local.items()},
        "global": {key: _text_digest(value) for key, value in global_assets.items()},
    }


def _text_digest(value: str) -> dict[str, object]:
    text = str(value or "")
    return {
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "chars": len(text),
        "preview": text[:500],
    }


def _compact_contract(contract: object) -> dict[str, object]:
    payload = contract if isinstance(contract, dict) else {}
    return {
        "routes": payload.get("routes") if isinstance(payload.get("routes"), list) else [],
        "record_schema": payload.get("record_schema") if isinstance(payload.get("record_schema"), dict) else {},
        "failure_policy": payload.get("failure_policy") if isinstance(payload.get("failure_policy"), dict) else {},
    }


def _compact_record(row: SiteAiRecordView) -> dict[str, object]:
    record = row.record_json if isinstance(row.record_json, dict) else {}
    preview = {key: _preview(value) for key, value in record.items() if not str(key).startswith("_")}
    return {
        "record_key": row.record_key,
        "source_url": row.source_url,
        "record_type": row.record_type,
        "fields": preview,
    }


def _preview(value: object) -> object:
    if isinstance(value, str):
        return value[:500]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:500]


def _default_provider_factory() -> Any:
    from webarchiver.ai.providers.claude import ClaudeProvider

    return ClaudeProvider()
