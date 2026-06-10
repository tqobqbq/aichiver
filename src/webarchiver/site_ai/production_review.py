from __future__ import annotations

import hashlib
from typing import Callable

from sqlalchemy.orm import Session

from webarchiver.db.models import SiteAiPackage, SiteAiRecordView
from webarchiver.site_ai.records import PRODUCTION_STAGE
from webarchiver.site_ai.review_assets import read_global_assets, read_package_assets


def run_due_production_review(
    db: Session,
    *,
    package: SiteAiPackage,
    review_runner: Callable[[dict[str, object]], dict[str, object]] | None = None,
) -> dict[str, object] | None:
    checkpoint = package.review_checkpoint_json if isinstance(package.review_checkpoint_json, dict) else {}
    if checkpoint.get("action") != "llm_review_due":
        return None
    review = review_runner or _default_review_runner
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
    note = str(decision.get("note") or decision.get("reason") or "LLM production review")[:1000]
    package.review_checkpoint_json = {
        **checkpoint,
        "action": "human_finalize_due",
        "llm_review_status": "completed",
        "llm_review_summary": summary,
        "llm_review_decision": decision,
        "llm_recommendation": decision_text,
        "llm_note": note,
    }
    db.flush()
    return package.review_checkpoint_json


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


def _default_review_runner(*, summary: dict[str, object]) -> dict[str, object]:
    """Direct one-shot CLI structured call (codex/claude) for production review."""
    import json
    import os
    from pathlib import Path

    from webarchiver.ai.cli_runtime import run_structured_cli, site_ai_agent_env
    from webarchiver.ai.prompts import SITE_AI_PRODUCTION_REVIEW_PROMPT

    prompt = SITE_AI_PRODUCTION_REVIEW_PROMPT
    full_prompt = (
        f"{prompt.instructions}\n\n"
        f"INPUT (JSON):\n{json.dumps(summary, ensure_ascii=False)}\n\n"
        "Return only the final JSON object that conforms to the required output schema."
    )
    provider = (os.environ.get("WEBARCHIVER_LLM_CLI_PROVIDER") or "codex").strip().lower()
    repo_root = Path(os.environ.get("WEBARCHIVER_LLM_CLI_ROOT") or Path.cwd())
    timeout = float(os.environ.get("WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS") or 120.0)
    final, _session_id, _rc = run_structured_cli(
        prompt=full_prompt,
        output_schema=prompt.response_schema,
        provider=provider,
        model=(os.environ.get("WEBARCHIVER_CODEX_MODEL", "").strip() or None),
        env=site_ai_agent_env(),
        repo_root=repo_root,
        sandbox="read-only",
        timeout=timeout,
    )
    payload = json.loads(final)
    if not isinstance(payload, dict):
        raise ValueError("production review CLI returned a non-object result")
    return payload
