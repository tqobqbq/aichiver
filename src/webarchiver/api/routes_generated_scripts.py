from __future__ import annotations

import json
import math
import os
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from webarchiver.ai.codex_config import CodexAIConfigError
from webarchiver.ai.providers.claude import LLMProviderError, LLMProviderOutputError
from webarchiver.api.deps import db_session
from webarchiver.api.runtime import (
    generated_script_benchmark_dataset_service,
    generated_script_file_service,
    generated_script_run_service,
    generated_site_crawler_service,
    generated_script_workflow,
)

router = APIRouter(prefix="/api/generated-scripts", tags=["generated-scripts"])
file_service = generated_script_file_service
run_service = generated_script_run_service
benchmark_dataset_service = generated_script_benchmark_dataset_service
workflow = generated_script_workflow
site_crawler_service = generated_site_crawler_service


@router.post("")
def create_generated_script(payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    raw_samples = payload.get("samples") or []
    if not isinstance(raw_samples, list):
        raise HTTPException(status_code=400, detail="samples must be a list")
    samples = _normalize_samples(raw_samples)
    trial_urls = _normalize_trial_urls(payload.get("trial_urls"))
    benchmark_dataset_id = _optional_int(payload.get("benchmark_dataset_id"))
    summarize_samples = _optional_bool(payload.get("summarize_samples"), field_name="summarize_samples")
    use_generated_spec = _optional_bool(payload.get("use_generated_spec"), field_name="use_generated_spec")
    max_repair_attempts = _optional_non_negative_int(
        payload.get("max_repair_attempts"), field_name="max_repair_attempts"
    )
    max_evaluation_repair_cycles = _optional_non_negative_int(
        payload.get("max_evaluation_repair_cycles"), field_name="max_evaluation_repair_cycles"
    )
    workflow_kwargs: dict[str, object] = {
        "samples": samples,
        "suggested_script_name": str(payload.get("suggested_script_name") or "").strip() or None,
        "apex_domain": str(payload.get("apex_domain") or "").strip().lower() or None,
        "trial_urls": trial_urls,
        "benchmark_dataset_id": benchmark_dataset_id,
        "summarize_samples": summarize_samples,
        "use_generated_spec": use_generated_spec,
    }
    if max_repair_attempts:
        workflow_kwargs["max_repair_attempts"] = max_repair_attempts
    if max_evaluation_repair_cycles:
        workflow_kwargs["max_evaluation_repair_cycles"] = max_evaluation_repair_cycles
    provider_call_gate_fn = _generated_script_ai_budget_approval_gate_fn()
    if provider_call_gate_fn is not None:
        workflow_kwargs["provider_call_gate_fn"] = provider_call_gate_fn
    _enforce_generated_script_ai_token_quota(db)
    try:
        return workflow.create_and_optionally_trial(db, **workflow_kwargs)
    except LLMProviderOutputError as exc:
        detail: dict[str, object] = {"error": "ai_provider_invalid_output", "message": str(exc)}
        feedback = getattr(exc, "feedback", None)
        if isinstance(feedback, dict):
            detail["feedback"] = feedback
        raise HTTPException(
            status_code=502,
            detail=detail,
        ) from exc
    except CodexAIConfigError as exc:
        raise HTTPException(
            status_code=503,
            detail={"error": "ai_provider_not_configured", "message": str(exc)},
        ) from exc
    except LLMProviderError as exc:
        raise HTTPException(
            status_code=502,
            detail={"error": "ai_provider_request_failed", "message": str(exc)},
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/benchmark-datasets")
def create_benchmark_dataset(payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    name = str(payload.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="name is required")
    urls = payload.get("urls") or []
    if not isinstance(urls, list):
        raise HTTPException(status_code=400, detail="urls must be a list")
    normalized_urls = _normalize_benchmark_urls(urls)
    metadata = payload.get("metadata")
    return benchmark_dataset_service.create_dataset(
        db,
        name=name,
        urls=normalized_urls,
        apex_domain=str(payload.get("apex_domain") or "").strip().lower() or None,
        description=str(payload.get("description") or "").strip() or None,
        source=str(payload.get("source") or "").strip() or "manual",
        metadata=metadata if isinstance(metadata, dict) else None,
    )


@router.get("/runs")
def list_generated_script_runs(limit: int = 20, db: Session = Depends(db_session)) -> dict[str, object]:
    return run_service.list_generated_script_runs(db, limit=_bounded_limit(limit))


@router.get("/validation-outcome-scorecard")
def list_validation_outcome_scorecard(limit: int = 20, db: Session = Depends(db_session)) -> dict[str, object]:
    return run_service.validation_outcome_scorecard(db, limit=_bounded_limit(limit))


@router.get("/saved-information-scorecard")
def list_saved_information_scorecard(limit: int = 20, db: Session = Depends(db_session)) -> dict[str, object]:
    return run_service.saved_information_scorecard(db, limit=_bounded_limit(limit))


@router.get("/usefulness-pressure-profile")
def list_generated_crawler_usefulness_pressure_profile(
    limit: int = 20,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return run_service.usefulness_pressure_profile(db, limit=_bounded_limit(limit))


@router.get("/content-near-duplicate-signature-profile")
def list_generated_crawler_content_near_duplicate_signature_profile(
    limit: int = 20,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return run_service.content_near_duplicate_signature_profile(db, limit=_bounded_limit(limit))


@router.get("/content-near-duplicate-index-feed-readiness-profile")
def list_generated_crawler_content_near_duplicate_index_feed_readiness_profile(
    limit: int = 20,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return run_service.content_near_duplicate_index_feed_readiness_profile(db, limit=_bounded_limit(limit))


@router.get("/structured-metadata-scorecard")
def list_structured_metadata_scorecard(limit: int = 20, db: Session = Depends(db_session)) -> dict[str, object]:
    return run_service.structured_metadata_scorecard(db, limit=_bounded_limit(limit))


@router.get("/selector-drift-scorecard")
def list_selector_drift_scorecard(limit: int = 20, db: Session = Depends(db_session)) -> dict[str, object]:
    return run_service.selector_drift_scorecard(db, limit=_bounded_limit(limit))


@router.get("/selector-robustness-scorecard")
def list_selector_robustness_scorecard(limit: int = 20, db: Session = Depends(db_session)) -> dict[str, object]:
    return run_service.selector_robustness_scorecard(db, limit=_bounded_limit(limit))


@router.get("/browser-escalation-scorecard")
def list_browser_escalation_scorecard(limit: int = 20, db: Session = Depends(db_session)) -> dict[str, object]:
    return run_service.browser_escalation_scorecard(db, limit=_bounded_limit(limit))


@router.get("/browser-trace-readiness-profile")
def list_browser_trace_readiness_profile(limit: int = 20, db: Session = Depends(db_session)) -> dict[str, object]:
    return run_service.browser_trace_readiness_profile(db, limit=_bounded_limit(limit))


@router.get("/ai-call-usage-scorecard")
def list_ai_call_usage_scorecard(
    limit: int = 20,
    token_budget: int | None = None,
    input_token_price_usd_per_million: float | None = None,
    output_token_price_usd_per_million: float | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.ai_call_usage_scorecard(
            db,
            limit=_bounded_limit(limit),
            token_budget=_optional_positive_int(token_budget, field_name="token_budget"),
            input_token_price_usd_per_million=_optional_non_negative_float(
                input_token_price_usd_per_million,
                field_name="input_token_price_usd_per_million",
            ),
            output_token_price_usd_per_million=_optional_non_negative_float(
                output_token_price_usd_per_million,
                field_name="output_token_price_usd_per_million",
            ),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/prompt-model-evaluation-scorecard")
def list_prompt_model_evaluation_scorecard(limit: int = 20, db: Session = Depends(db_session)) -> dict[str, object]:
    return run_service.prompt_model_evaluation_scorecard(db, limit=_bounded_limit(limit))


@router.get("/prompt-model-rollback-advisory-preview")
def list_prompt_model_rollback_advisory_preview(limit: int = 20, db: Session = Depends(db_session)) -> dict[str, object]:
    return run_service.prompt_model_rollback_advisory_preview(db, limit=_bounded_limit(limit))


@router.post("/prompt-model-rollout-decision-record")
def record_prompt_model_rollout_decision(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.record_prompt_model_rollout_decision(
            db,
            prompt_key=_required_text(payload.get("prompt_key"), field_name="prompt_key", max_length=160),
            prompt_version=_required_text(payload.get("prompt_version"), field_name="prompt_version", max_length=64),
            prompt_schema_name=_required_text(
                payload.get("prompt_schema_name"),
                field_name="prompt_schema_name",
                max_length=160,
            ),
            model=_required_text(payload.get("model"), field_name="model", max_length=120),
            decision=_required_text(payload.get("decision"), field_name="decision", max_length=32),
            provider=_optional_text_value(payload.get("provider"), default=None),
            decision_status=_optional_text_value(payload.get("decision_status"), default="recorded") or "recorded",
            target_prompt_version=_optional_text_value(payload.get("target_prompt_version"), default=None),
            evidence_source=_optional_text_value(payload.get("evidence_source"), default="operator_review")
            or "operator_review",
            evidence_window_run_count=_optional_non_negative_int_value(
                payload.get("evidence_window_run_count"),
                default=0,
                field_name="evidence_window_run_count",
            ),
            benchmark_pass_rate=_optional_ratio(
                payload.get("benchmark_pass_rate"),
                field_name="benchmark_pass_rate",
            ),
            accepted_run_count=_optional_non_negative_int_value(
                payload.get("accepted_run_count"),
                default=0,
                field_name="accepted_run_count",
            ),
            needs_review_run_count=_optional_non_negative_int_value(
                payload.get("needs_review_run_count"),
                default=0,
                field_name="needs_review_run_count",
            ),
            rejected_run_count=_optional_non_negative_int_value(
                payload.get("rejected_run_count"),
                default=0,
                field_name="rejected_run_count",
            ),
            total_repair_attempt_count=_optional_non_negative_int_value(
                payload.get("total_repair_attempt_count"),
                default=0,
                field_name="total_repair_attempt_count",
            ),
            decision_reason=_optional_text_value(payload.get("decision_reason"), default=None),
            decided_by=_optional_text_value(payload.get("decided_by"), default=None),
            source=_optional_text_value(payload.get("source"), default=None),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/prompt-model-rollout-decision-profile")
def list_prompt_model_rollout_decision_profile(
    limit: int = 20,
    prompt_key: str | None = None,
    model: str | None = None,
    decision_status: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.prompt_model_rollout_decision_profile(
            db,
            limit=_bounded_limit(limit),
            prompt_key=_optional_query_text(prompt_key),
            model=_optional_query_text(model),
            decision_status=_optional_query_text(decision_status),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/prompt-model-offline-replay-work-items-enqueue")
def enqueue_prompt_model_offline_replay_work_items(
    limit: int = 20,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return run_service.enqueue_prompt_model_offline_replay_work_items(db, limit=_bounded_limit(limit))


@router.post("/prompt-model-offline-replay-work-item-claim-next")
def claim_next_prompt_model_offline_replay_work_item(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    worker_id = _required_text(payload.get("worker_id"), field_name="worker_id")
    visibility_timeout_seconds = _visibility_timeout_seconds(payload.get("visibility_timeout_seconds"))
    try:
        return run_service.claim_next_prompt_model_offline_replay_work_item(
            db,
            worker_id=worker_id,
            visibility_timeout_seconds=visibility_timeout_seconds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/prompt-model-offline-replay-work-items/{work_item_id}/heartbeat")
def heartbeat_prompt_model_offline_replay_work_item(
    work_item_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    worker_id = _required_text(payload.get("worker_id"), field_name="worker_id")
    claim_token = _required_text(payload.get("claim_token"), field_name="claim_token")
    try:
        return run_service.heartbeat_prompt_model_offline_replay_work_item(
            db,
            work_item_id=work_item_id,
            worker_id=worker_id,
            claim_token=claim_token,
            worker_stage=str(payload.get("worker_stage") or "claimed"),
            progress_summary=_optional_dict(payload.get("progress_summary")),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/prompt-model-offline-replay-work-items/{work_item_id}/complete")
def complete_prompt_model_offline_replay_work_item(
    work_item_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    worker_id = _required_text(payload.get("worker_id"), field_name="worker_id")
    claim_token = _required_text(payload.get("claim_token"), field_name="claim_token")
    completion_status = _required_text(payload.get("completion_status"), field_name="completion_status")
    try:
        return run_service.complete_prompt_model_offline_replay_work_item(
            db,
            work_item_id=work_item_id,
            worker_id=worker_id,
            claim_token=claim_token,
            completion_status=completion_status,
            completion_summary=_optional_dict(payload.get("completion_summary")),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/prompt-model-offline-replay-work-items/{work_item_id}/result-record")
def record_prompt_model_offline_replay_result(
    work_item_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    worker_id = _required_text(payload.get("worker_id"), field_name="worker_id")
    claim_token = _required_text(payload.get("claim_token"), field_name="claim_token")
    result_status = _required_text(payload.get("result_status"), field_name="result_status")
    try:
        return run_service.record_prompt_model_offline_replay_result(
            db,
            work_item_id=work_item_id,
            worker_id=worker_id,
            claim_token=claim_token,
            result_status=result_status,
            replayed_sample_count=_optional_non_negative_int_value(
                payload.get("replayed_sample_count"),
                default=0,
                field_name="replayed_sample_count",
            ),
            passed_sample_count=_optional_non_negative_int_value(
                payload.get("passed_sample_count"),
                default=0,
                field_name="passed_sample_count",
            ),
            failed_sample_count=_optional_non_negative_int_value(
                payload.get("failed_sample_count"),
                default=0,
                field_name="failed_sample_count",
            ),
            error_count=_optional_non_negative_int_value(
                payload.get("error_count"),
                default=0,
                field_name="error_count",
            ),
            evidence_source=_optional_text_value(payload.get("evidence_source"), default="offline_replay_worker")
            or "offline_replay_worker",
            artifact_digest_prefix=_optional_text_value(payload.get("artifact_digest_prefix"), default=None),
            result_summary=_optional_dict(payload.get("result_summary")),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/prompt-model-offline-replay-work-items/{work_item_id}/process-claimed")
def process_claimed_prompt_model_offline_replay_work_item(
    work_item_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    worker_id = _required_text(payload.get("worker_id"), field_name="worker_id")
    claim_token = _required_text(payload.get("claim_token"), field_name="claim_token")
    try:
        return run_service.process_claimed_prompt_model_offline_replay_work_item(
            db,
            work_item_id=work_item_id,
            worker_id=worker_id,
            claim_token=claim_token,
            complete=_optional_bool(payload.get("complete", True), field_name="complete"),
            min_pass_rate=_ratio_value(payload.get("min_pass_rate", 0.8), field_name="min_pass_rate"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/prompt-model-offline-replay-worker-tick")
def run_prompt_model_offline_replay_worker_tick(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    worker_id = _required_text(payload.get("worker_id"), field_name="worker_id")
    visibility_timeout_seconds = _visibility_timeout_seconds(payload.get("visibility_timeout_seconds"))
    try:
        return run_service.prompt_model_offline_replay_worker_tick(
            db,
            worker_id=worker_id,
            visibility_timeout_seconds=visibility_timeout_seconds,
            complete=_optional_bool(payload.get("complete", True), field_name="complete"),
            min_pass_rate=_ratio_value(payload.get("min_pass_rate", 0.8), field_name="min_pass_rate"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/prompt-model-offline-replay-work-items/reclaim-expired")
def reclaim_expired_prompt_model_offline_replay_work_items(
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    request_payload = payload or {}
    try:
        return run_service.reclaim_expired_prompt_model_offline_replay_work_items(
            db,
            limit=_bounded_limit(_optional_int_value(request_payload.get("limit"), default=20, field_name="limit")),
            max_attempt_count=_optional_int_value(
                request_payload.get("max_attempt_count"),
                default=3,
                field_name="max_attempt_count",
            ),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/prompt-model-offline-replay-result-profile")
def list_prompt_model_offline_replay_result_profile(
    limit: int = 20,
    result_status: str | None = None,
    prompt_key: str | None = None,
    model: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.prompt_model_offline_replay_result_profile(
            db,
            limit=_bounded_limit(limit),
            result_status=_optional_query_text(result_status),
            prompt_key=_optional_query_text(prompt_key),
            model=_optional_query_text(model),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/prompt-model-offline-replay-rollout-gate-profile")
def list_prompt_model_offline_replay_rollout_gate_profile(
    limit: int = 20,
    prompt_key: str | None = None,
    model: str | None = None,
    min_result_count: int = 1,
    min_replayed_sample_count: int = 1,
    min_pass_rate: float = 0.8,
    max_error_rate: float = 0.05,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.prompt_model_offline_replay_rollout_gate_profile(
            db,
            limit=_bounded_limit(limit),
            prompt_key=_optional_query_text(prompt_key),
            model=_optional_query_text(model),
            min_result_count=_optional_non_negative_int_value(
                min_result_count,
                default=1,
                field_name="min_result_count",
            ),
            min_replayed_sample_count=_optional_non_negative_int_value(
                min_replayed_sample_count,
                default=1,
                field_name="min_replayed_sample_count",
            ),
            min_pass_rate=_ratio_value(min_pass_rate, field_name="min_pass_rate"),
            max_error_rate=_ratio_value(max_error_rate, field_name="max_error_rate"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/prompt-model-offline-replay-rollout-decision-controller")
def run_prompt_model_offline_replay_rollout_decision_controller(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.prompt_model_offline_replay_rollout_decision_controller(
            db,
            prompt_key=_required_text(payload.get("prompt_key"), field_name="prompt_key", max_length=160),
            prompt_version=_required_text(payload.get("prompt_version"), field_name="prompt_version", max_length=64),
            prompt_schema_name=_required_text(
                payload.get("prompt_schema_name"),
                field_name="prompt_schema_name",
                max_length=160,
            ),
            model=_required_text(payload.get("model"), field_name="model", max_length=120),
            apply=_optional_bool(payload.get("apply"), field_name="apply"),
            decision=_optional_text_value(payload.get("decision"), default="promote") or "promote",
            decided_by=_optional_text_value(payload.get("decided_by"), default=None),
            limit=_bounded_limit(_optional_int_value(payload.get("limit"), default=20, field_name="limit")),
            min_result_count=_optional_non_negative_int_value(
                payload.get("min_result_count"),
                default=1,
                field_name="min_result_count",
            ),
            min_replayed_sample_count=_optional_non_negative_int_value(
                payload.get("min_replayed_sample_count"),
                default=1,
                field_name="min_replayed_sample_count",
            ),
            min_pass_rate=_ratio_value(payload.get("min_pass_rate", 0.8), field_name="min_pass_rate"),
            max_error_rate=_ratio_value(payload.get("max_error_rate", 0.05), field_name="max_error_rate"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/prompt-model-offline-replay-execution-plan-profile")
def list_prompt_model_offline_replay_execution_plan_profile(
    limit: int = 20,
    replay_status: str | None = "pending",
    min_label_coverage_ratio: float = 0.8,
    min_holdout_sample_count: int = 1,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.prompt_model_offline_replay_execution_plan_profile(
            db,
            limit=_bounded_limit(limit),
            replay_status=_optional_query_text(replay_status),
            min_label_coverage_ratio=_ratio_value(
                min_label_coverage_ratio,
                field_name="min_label_coverage_ratio",
            ),
            min_holdout_sample_count=_optional_non_negative_int_value(
                min_holdout_sample_count,
                default=1,
                field_name="min_holdout_sample_count",
            ),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/prompt-model-offline-replay-work-item-profile")
def list_prompt_model_offline_replay_work_item_profile(
    limit: int = 20,
    replay_status: str | None = None,
    prompt_key: str | None = None,
    model: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.prompt_model_offline_replay_work_item_profile(
            db,
            limit=_bounded_limit(limit),
            replay_status=_optional_query_text(replay_status),
            prompt_key=_optional_query_text(prompt_key),
            model=_optional_query_text(model),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/ai-call-quota-ledger-record")
def record_ai_call_quota_ledger(limit: int = 20, db: Session = Depends(db_session)) -> dict[str, object]:
    return run_service.record_ai_call_quota_ledger(db, limit=_bounded_limit(limit))


@router.post("/ai-provider-price-version-record")
def record_ai_provider_price_version(payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    try:
        return run_service.record_ai_provider_price_version(
            db,
            provider=_required_text(payload.get("provider"), field_name="provider", max_length=64),
            model=_required_text(payload.get("model"), field_name="model", max_length=120),
            price_version=_required_text(payload.get("price_version"), field_name="price_version", max_length=64),
            input_token_price_per_million=_required_non_negative_float(
                payload.get("input_token_price_per_million"),
                field_name="input_token_price_per_million",
            ),
            output_token_price_per_million=_required_non_negative_float(
                payload.get("output_token_price_per_million"),
                field_name="output_token_price_per_million",
            ),
            currency=_optional_text_value(payload.get("currency"), default="USD"),
            effective_from=_optional_datetime_field(payload.get("effective_from"), field_name="effective_from"),
            effective_to=_optional_datetime_field(payload.get("effective_to"), field_name="effective_to"),
            source=_optional_text_value(payload.get("source"), default=None),
            status=_optional_text_value(payload.get("status"), default="active"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/ai-provider-price-table-profile")
def list_ai_provider_price_table_profile(
    limit: int = 20,
    provider: str | None = None,
    model: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.ai_provider_price_table_profile(
            db,
            limit=_bounded_limit(limit),
            provider=_optional_query_text(provider),
            model=_optional_query_text(model),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/ai-provider-billing-reconciliation-record")
def record_ai_provider_billing_reconciliation(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.record_ai_provider_billing_reconciliation(
            db,
            provider=_required_text(payload.get("provider"), field_name="provider", max_length=64),
            billing_period_start=_required_datetime_field(
                payload.get("billing_period_start"),
                field_name="billing_period_start",
            ),
            billing_period_end=_required_datetime_field(
                payload.get("billing_period_end"),
                field_name="billing_period_end",
            ),
            provider_billed_cost=_required_non_negative_float(
                payload.get("provider_billed_cost"),
                field_name="provider_billed_cost",
            ),
            currency=_optional_text_value(payload.get("currency"), default="USD"),
            source=_optional_text_value(payload.get("source"), default=None),
            ledger_limit=_optional_int_value(payload.get("ledger_limit"), default=10_000, field_name="ledger_limit"),
            tolerance_cost=_optional_non_negative_float(payload.get("tolerance_cost"), field_name="tolerance_cost")
            or 0.01,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/ai-budget-approval-record")
def record_ai_budget_approval(payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    try:
        token_budget = _optional_non_negative_int_value(
            payload.get("token_budget"),
            default=0,
            field_name="token_budget",
        )
        cost_budget = _optional_non_negative_float(payload.get("cost_budget"), field_name="cost_budget") or 0.0
        if token_budget == 0 and cost_budget == 0:
            raise ValueError("token_budget or cost_budget is required")
        return run_service.record_ai_budget_approval(
            db,
            budget_scope=_required_text(payload.get("budget_scope"), field_name="budget_scope", max_length=80),
            token_budget=token_budget,
            cost_budget=cost_budget,
            provider=_optional_text_value(payload.get("provider"), default=None),
            model=_optional_text_value(payload.get("model"), default=None),
            currency=_optional_text_value(payload.get("currency"), default="USD") or "USD",
            budget_period_start=_optional_datetime_field(
                payload.get("budget_period_start"),
                field_name="budget_period_start",
            ),
            budget_period_end=_optional_datetime_field(
                payload.get("budget_period_end"),
                field_name="budget_period_end",
            ),
            approval_status=_optional_text_value(payload.get("approval_status"), default="approved") or "approved",
            requested_by=_optional_text_value(payload.get("requested_by"), default=None),
            approved_by=_optional_text_value(payload.get("approved_by"), default=None),
            source=_optional_text_value(payload.get("source"), default=None),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/ai-budget-approval-profile")
def list_ai_budget_approval_profile(
    limit: int = 20,
    budget_scope: str | None = None,
    approval_status: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.ai_budget_approval_profile(
            db,
            limit=_bounded_limit(limit),
            budget_scope=_optional_query_text(budget_scope),
            approval_status=_optional_query_text(approval_status),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/repair-readiness-scorecard")
def list_repair_readiness_scorecard(limit: int = 20, db: Session = Depends(db_session)) -> dict[str, object]:
    return run_service.repair_readiness_scorecard(db, limit=_bounded_limit(limit))


@router.get("/quality-improvement-profile")
def list_quality_improvement_profile(limit: int = 20, db: Session = Depends(db_session)) -> dict[str, object]:
    return run_service.quality_improvement_profile(db, limit=_bounded_limit(limit))


@router.get("/learning-backlog-profile")
def list_generated_crawler_learning_backlog_profile(
    limit: int = 20,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return run_service.learning_backlog_profile(db, limit=_bounded_limit(limit))


@router.get("/learning-export-readiness-profile")
def list_generated_crawler_learning_export_readiness_profile(
    limit: int = 20,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return run_service.learning_export_readiness_profile(db, limit=_bounded_limit(limit))


@router.get("/learning-sample-manifest-profile")
def list_generated_crawler_learning_sample_manifest_profile(
    limit: int = 20,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return run_service.learning_sample_manifest_profile(db, limit=_bounded_limit(limit))


@router.post("/learning-sample-label-record")
def record_generated_crawler_learning_sample_label(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.record_learning_sample_label(
            db,
            sample_key_hash_prefix=_required_text(
                payload.get("sample_key_hash_prefix"),
                field_name="sample_key_hash_prefix",
                max_length=32,
            ),
            evidence_schema_version=_required_text(
                payload.get("evidence_schema_version") or "generated-learning-export-row-v1",
                field_name="evidence_schema_version",
                max_length=96,
            ),
            split=_required_text(payload.get("split"), field_name="split", max_length=32),
            label_kind=_required_text(payload.get("label_kind"), field_name="label_kind", max_length=64),
            label_value=_required_text(payload.get("label_value"), field_name="label_value", max_length=64),
            source=_required_text(payload.get("source") or "manual_review", field_name="source", max_length=120),
            script_id=_optional_int(payload.get("script_id")),
            run_id=_optional_int(payload.get("run_id")),
            label_status=_required_text(payload.get("label_status") or "recorded", field_name="label_status", max_length=32),
            confidence_bucket=_optional_text_token(
                payload.get("confidence_bucket"),
                field_name="confidence_bucket",
                max_length=32,
            ),
            reviewer_id=_optional_text_token(payload.get("reviewer_id"), field_name="reviewer_id", max_length=255),
            label_metadata=payload.get("label_metadata") if isinstance(payload.get("label_metadata"), dict) else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/learning-sample-label-profile")
def list_generated_crawler_learning_sample_label_profile(
    limit: int = 20,
    split: str | None = None,
    label_kind: str | None = None,
    label_status: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.learning_sample_label_profile(
            db,
            limit=_bounded_limit(limit),
            split=_optional_query_text(split),
            label_kind=_optional_query_text(label_kind),
            label_status=_optional_query_text(label_status),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/learning-holdout-label-readiness-profile")
def list_generated_crawler_learning_holdout_label_readiness_profile(
    limit: int = 20,
    min_label_coverage_ratio: float = 0.8,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.learning_holdout_label_readiness_profile(
            db,
            limit=_bounded_limit(limit),
            min_label_coverage_ratio=min_label_coverage_ratio,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/learning-label-studio-task-export-profile")
def list_generated_crawler_learning_label_studio_task_export_profile(
    limit: int = 20,
    split: str | None = None,
    label_status: str | None = "recorded",
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.learning_label_studio_task_export_profile(
            db,
            limit=_bounded_limit(limit),
            split=_optional_query_text(split),
            label_status=_optional_query_text(label_status),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/learning-holdout-dataset-package-profile")
def list_generated_crawler_learning_holdout_dataset_package_profile(
    limit: int = 20,
    min_label_coverage_ratio: float = 0.8,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.learning_holdout_dataset_package_profile(
            db,
            limit=_bounded_limit(limit),
            min_label_coverage_ratio=min_label_coverage_ratio,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/learning-snapshot-manifest-record")
def record_generated_crawler_learning_snapshot_manifest(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.record_learning_snapshot_manifest(
            db,
            snapshot_id=_required_text(payload.get("snapshot_id"), field_name="snapshot_id", max_length=96),
            export_window=_required_text(payload.get("export_window"), field_name="export_window", max_length=64),
            shard_id=_optional_non_negative_int_value(payload.get("shard_id"), default=0, field_name="shard_id"),
            evidence_schema_version=_required_text(
                payload.get("evidence_schema_version") or "generated-learning-export-row-v1",
                field_name="evidence_schema_version",
                max_length=96,
            ),
            producer_version=_required_text(
                payload.get("producer_version") or "generated-learning-snapshot-manifest-ledger-v1",
                field_name="producer_version",
                max_length=96,
            ),
            manifest_digest_prefix=_required_text(
                payload.get("manifest_digest_prefix"),
                field_name="manifest_digest_prefix",
                max_length=32,
            ),
            source_run_watermark=_optional_non_negative_int_value(
                payload.get("source_run_watermark"),
                default=0,
                field_name="source_run_watermark",
            ),
            source_label_watermark=_optional_non_negative_int_value(
                payload.get("source_label_watermark"),
                default=0,
                field_name="source_label_watermark",
            ),
            row_count=_optional_non_negative_int_value(payload.get("row_count"), default=0, field_name="row_count"),
            training_row_count=_optional_non_negative_int_value(
                payload.get("training_row_count"),
                default=0,
                field_name="training_row_count",
            ),
            holdout_row_count=_optional_non_negative_int_value(
                payload.get("holdout_row_count"),
                default=0,
                field_name="holdout_row_count",
            ),
            labeled_holdout_row_count=_optional_non_negative_int_value(
                payload.get("labeled_holdout_row_count"),
                default=0,
                field_name="labeled_holdout_row_count",
            ),
            byte_count=_optional_non_negative_int_value(payload.get("byte_count"), default=0, field_name="byte_count"),
            content_digest_prefix=_optional_text_token(
                payload.get("content_digest_prefix"),
                field_name="content_digest_prefix",
                max_length=32,
            ),
            input_profile_digest_prefix=_optional_text_token(
                payload.get("input_profile_digest_prefix"),
                field_name="input_profile_digest_prefix",
                max_length=32,
            ),
            manifest_status=_required_text(
                payload.get("manifest_status") or "recorded",
                field_name="manifest_status",
                max_length=32,
            ),
            manifest_metadata=payload.get("manifest_metadata") if isinstance(payload.get("manifest_metadata"), dict) else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/learning-snapshot-manifest-profile")
def list_generated_crawler_learning_snapshot_manifest_profile(
    limit: int = 20,
    manifest_status: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.learning_snapshot_manifest_profile(
            db,
            limit=_bounded_limit(limit),
            manifest_status=_optional_query_text(manifest_status),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/learning-snapshot-export-work-items-enqueue")
def enqueue_generated_crawler_learning_snapshot_export_work_items(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.enqueue_learning_snapshot_export_work_items(
            db,
            limit=_bounded_limit(_optional_int_value(payload.get("limit"), default=20, field_name="limit")),
            manifest_status=_required_text(
                payload.get("manifest_status") or "recorded",
                field_name="manifest_status",
                max_length=32,
            ),
            export_kind=_required_text(
                payload.get("export_kind") or "compact_learning_rows",
                field_name="export_kind",
                max_length=64,
            ),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/learning-snapshot-export-work-item-profile")
def list_generated_crawler_learning_snapshot_export_work_item_profile(
    limit: int = 20,
    export_status: str | None = None,
    snapshot_id: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.learning_snapshot_export_work_item_profile(
            db,
            limit=_bounded_limit(limit),
            export_status=_optional_query_text(export_status),
            snapshot_id=_optional_query_text(snapshot_id),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/learning-snapshot-export-work-item-claim-next")
def claim_next_generated_crawler_learning_snapshot_export_work_item(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.claim_next_learning_snapshot_export_work_item(
            db,
            worker_id=_required_text(payload.get("worker_id"), field_name="worker_id", max_length=120),
            visibility_timeout_seconds=_optional_int_value(
                payload.get("visibility_timeout_seconds"),
                default=300,
                field_name="visibility_timeout_seconds",
            ),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/learning-snapshot-export-work-items/{work_item_id}/heartbeat")
def heartbeat_generated_crawler_learning_snapshot_export_work_item(
    work_item_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.heartbeat_learning_snapshot_export_work_item(
            db,
            work_item_id=work_item_id,
            worker_id=_required_text(payload.get("worker_id"), field_name="worker_id", max_length=120),
            claim_token=_required_text(payload.get("claim_token"), field_name="claim_token", max_length=255),
            worker_stage=_required_text(
                payload.get("worker_stage") or "exporting",
                field_name="worker_stage",
                max_length=64,
            ),
            progress_summary=payload.get("progress_summary") if isinstance(payload.get("progress_summary"), dict) else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/learning-snapshot-export-work-items/{work_item_id}/complete")
def complete_generated_crawler_learning_snapshot_export_work_item(
    work_item_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.complete_learning_snapshot_export_work_item(
            db,
            work_item_id=work_item_id,
            worker_id=_required_text(payload.get("worker_id"), field_name="worker_id", max_length=120),
            claim_token=_required_text(payload.get("claim_token"), field_name="claim_token", max_length=255),
            completion_status=_required_text(
                payload.get("completion_status"),
                field_name="completion_status",
                max_length=32,
            ),
            completion_summary=payload.get("completion_summary") if isinstance(payload.get("completion_summary"), dict) else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/learning-snapshot-export-work-item-reclaim-expired")
def reclaim_expired_generated_crawler_learning_snapshot_export_work_items(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.reclaim_expired_learning_snapshot_export_work_items(
            db,
            limit=_bounded_limit(_optional_int_value(payload.get("limit"), default=20, field_name="limit")),
            max_attempt_count=_optional_int_value(
                payload.get("max_attempt_count"),
                default=3,
                field_name="max_attempt_count",
            ),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/learning-snapshot-export-work-items/{work_item_id}/process-claimed")
def process_claimed_generated_crawler_learning_snapshot_export_work_item(
    work_item_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.process_claimed_learning_snapshot_export_work_item(
            db,
            work_item_id=work_item_id,
            worker_id=_required_text(payload.get("worker_id"), field_name="worker_id", max_length=120),
            claim_token=_required_text(payload.get("claim_token"), field_name="claim_token", max_length=255),
            complete=bool(payload.get("complete", True)),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/learning-snapshot-export-result-profile")
def list_generated_crawler_learning_snapshot_export_result_profile(
    limit: int = 20,
    result_status: str | None = None,
    snapshot_id: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.learning_snapshot_export_result_profile(
            db,
            limit=_bounded_limit(limit),
            result_status=_optional_query_text(result_status),
            snapshot_id=_optional_query_text(snapshot_id),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/learning-snapshot-export-artifact-fixity-profile")
def list_generated_crawler_learning_snapshot_export_artifact_fixity_profile(
    limit: int = 20,
    result_status: str | None = None,
    snapshot_id: str | None = None,
    max_artifact_bytes: int = 1_048_576,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.learning_snapshot_export_artifact_fixity_profile(
            db,
            limit=_bounded_limit(limit),
            result_status=_optional_query_text(result_status),
            snapshot_id=_optional_query_text(snapshot_id),
            max_artifact_bytes=_optional_int_value(
                max_artifact_bytes,
                default=1_048_576,
                field_name="max_artifact_bytes",
            ),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/learning-snapshot-export-artifact-fixity-records")
def record_generated_crawler_learning_snapshot_export_artifact_fixity(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.record_learning_snapshot_export_artifact_fixity(
            db,
            limit=_bounded_limit(payload.get("limit", 20)),
            result_status=_optional_query_text(payload.get("result_status")),
            snapshot_id=_optional_query_text(payload.get("snapshot_id")),
            max_artifact_bytes=_optional_int_value(
                payload.get("max_artifact_bytes"),
                default=1_048_576,
                field_name="max_artifact_bytes",
            ),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/learning-snapshot-export-worker-tick")
def run_generated_crawler_learning_snapshot_export_worker_tick(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.learning_snapshot_export_worker_tick(
            db,
            worker_id=_required_text(payload.get("worker_id"), field_name="worker_id", max_length=120),
            visibility_timeout_seconds=_optional_int_value(
                payload.get("visibility_timeout_seconds"),
                default=300,
                field_name="visibility_timeout_seconds",
            ),
            complete=bool(payload.get("complete", True)),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/monitoring-change-evidence-profile")
def list_generated_crawler_monitoring_change_evidence_profile(
    limit: int = 20,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return run_service.monitoring_change_evidence_profile(db, limit=_bounded_limit(limit))


@router.get("/learning-export-capacity-plan")
def list_generated_crawler_learning_export_capacity_plan(
    expected_run_count: int = 100_000_000,
    average_compact_row_bytes: int = 768,
    learning_backlog_candidate_rate: float = 0.08,
    validation_holdout_fraction: float = 0.2,
    retained_export_window_count: int = 6,
    shard_count: int = 2048,
) -> dict[str, object]:
    try:
        return run_service.learning_export_capacity_plan(
            expected_run_count=expected_run_count,
            average_compact_row_bytes=average_compact_row_bytes,
            learning_backlog_candidate_rate=learning_backlog_candidate_rate,
            validation_holdout_fraction=validation_holdout_fraction,
            retained_export_window_count=retained_export_window_count,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/learning-snapshot-manifest-plan")
def list_generated_crawler_learning_snapshot_manifest_plan(
    expected_export_row_count: int = 48_000_000,
    average_manifest_entry_bytes: int = 256,
    export_window_count: int = 6,
    shard_count: int = 2048,
    checkpoint_interval_windows: int = 2,
) -> dict[str, object]:
    try:
        return run_service.learning_snapshot_manifest_plan(
            expected_export_row_count=expected_export_row_count,
            average_manifest_entry_bytes=average_manifest_entry_bytes,
            export_window_count=export_window_count,
            shard_count=shard_count,
            checkpoint_interval_windows=checkpoint_interval_windows,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/saved-field-coverage-plan")
def list_generated_crawler_saved_field_coverage_plan(
    expected_run_count: int = 100_000_000,
    average_declared_field_count: int = 12,
    observed_field_coverage_rate: float = 0.65,
    average_field_evidence_row_bytes: int = 96,
    retained_evidence_window_count: int = 8,
    shard_count: int = 2048,
) -> dict[str, object]:
    try:
        return run_service.saved_field_coverage_plan(
            expected_run_count=expected_run_count,
            average_declared_field_count=average_declared_field_count,
            observed_field_coverage_rate=observed_field_coverage_rate,
            average_field_evidence_row_bytes=average_field_evidence_row_bytes,
            retained_evidence_window_count=retained_evidence_window_count,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/content-near-duplicate-index-plan")
def list_generated_crawler_content_near_duplicate_index_plan(
    expected_saved_record_count: int = 1_000_000_000,
    retained_signature_window_count: int = 4,
    minhash_permutation_count: int = 128,
    minhash_hash_bytes: int = 8,
    average_signature_metadata_bytes: int = 128,
    lsh_band_count: int = 32,
    average_lsh_bucket_entry_bytes: int = 48,
    candidate_pair_rate: float = 0.08,
    average_candidate_pair_row_bytes: int = 96,
    shard_count: int = 4096,
    target_lsh_entries_per_shard: int = 50_000_000,
) -> dict[str, object]:
    try:
        return run_service.content_near_duplicate_index_plan(
            expected_saved_record_count=expected_saved_record_count,
            retained_signature_window_count=retained_signature_window_count,
            minhash_permutation_count=minhash_permutation_count,
            minhash_hash_bytes=minhash_hash_bytes,
            average_signature_metadata_bytes=average_signature_metadata_bytes,
            lsh_band_count=lsh_band_count,
            average_lsh_bucket_entry_bytes=average_lsh_bucket_entry_bytes,
            candidate_pair_rate=candidate_pair_rate,
            average_candidate_pair_row_bytes=average_candidate_pair_row_bytes,
            shard_count=shard_count,
            target_lsh_entries_per_shard=target_lsh_entries_per_shard,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/saved-information-yield-plan")
def list_generated_crawler_saved_information_yield_plan(
    expected_capture_count: int = 100_000_000_000,
    baseline_extracted_bytes_per_capture: int = 3_072,
    ai_extracted_bytes_per_capture: int = 512,
    ai_script_coverage_rate: float = 0.6,
    expected_script_count: int = 10_000,
    per_script_template_signature_bytes: int = 2_048,
    saved_record_index_row_bytes: int = 96,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return run_service.saved_information_yield_plan(
            expected_capture_count=expected_capture_count,
            baseline_extracted_bytes_per_capture=baseline_extracted_bytes_per_capture,
            ai_extracted_bytes_per_capture=ai_extracted_bytes_per_capture,
            ai_script_coverage_rate=ai_script_coverage_rate,
            expected_script_count=expected_script_count,
            per_script_template_signature_bytes=per_script_template_signature_bytes,
            saved_record_index_row_bytes=saved_record_index_row_bytes,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/extraction-schema-migration-plan")
def list_generated_crawler_extraction_schema_migration_plan(
    expected_script_count: int = 10_000,
    average_schema_versions_per_script: int = 3,
    saved_records_per_script_version: int = 1_000_000,
    baseline_re_extraction_bytes_per_record: int = 1_024,
    schema_lineage_row_bytes: int = 192,
    migrated_records_rate: float = 0.6,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return run_service.extraction_schema_migration_plan(
            expected_script_count=expected_script_count,
            average_schema_versions_per_script=average_schema_versions_per_script,
            saved_records_per_script_version=saved_records_per_script_version,
            baseline_re_extraction_bytes_per_record=baseline_re_extraction_bytes_per_record,
            schema_lineage_row_bytes=schema_lineage_row_bytes,
            migrated_records_rate=migrated_records_rate,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/accuracy-improvement-tracking-plan")
def list_generated_crawler_accuracy_improvement_tracking_plan(
    expected_script_count: int = 10_000,
    expected_versions_per_year: int = 4,
    project_horizon_years: int = 5,
    benchmark_sample_size_per_version: int = 100,
    accuracy_metric_count: int = 5,
    accuracy_history_row_bytes: int = 96,
    regression_alert_row_bytes: int = 160,
    benchmark_fixture_bytes_per_url: int = 16_384,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return run_service.accuracy_improvement_tracking_plan(
            expected_script_count=expected_script_count,
            expected_versions_per_year=expected_versions_per_year,
            project_horizon_years=project_horizon_years,
            benchmark_sample_size_per_version=benchmark_sample_size_per_version,
            accuracy_metric_count=accuracy_metric_count,
            accuracy_history_row_bytes=accuracy_history_row_bytes,
            regression_alert_row_bytes=regression_alert_row_bytes,
            benchmark_fixture_bytes_per_url=benchmark_fixture_bytes_per_url,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/provenance-audit-ledger-plan")
def list_generated_crawler_provenance_audit_ledger_plan(
    expected_script_count: int = 10_000,
    expected_runs_per_script_per_year: int = 12,
    project_horizon_years: int = 5,
    provenance_row_bytes: int = 256,
    prompt_artifact_row_bytes: int = 128,
    model_version_registry_row_bytes: int = 256,
    expected_distinct_prompt_artifacts_per_script: int = 4,
    expected_distinct_model_versions: int = 20,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return run_service.provenance_audit_ledger_plan(
            expected_script_count=expected_script_count,
            expected_runs_per_script_per_year=expected_runs_per_script_per_year,
            project_horizon_years=project_horizon_years,
            provenance_row_bytes=provenance_row_bytes,
            prompt_artifact_row_bytes=prompt_artifact_row_bytes,
            model_version_registry_row_bytes=model_version_registry_row_bytes,
            expected_distinct_prompt_artifacts_per_script=expected_distinct_prompt_artifacts_per_script,
            expected_distinct_model_versions=expected_distinct_model_versions,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/user-topic-intent-ledger-plan")
def list_generated_crawler_user_topic_intent_ledger_plan(
    expected_user_topic_intent_count: int = 1_000_000,
    expected_pivot_sites_per_intent: int = 5,
    average_intent_row_bytes: int = 256,
    average_topic_profile_row_bytes: int = 512,
    average_intent_state_transition_row_bytes: int = 96,
    expected_intent_state_transitions_per_intent: int = 6,
    expected_active_intent_ratio: float = 0.4,
    project_horizon_years: int = 5,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return run_service.user_topic_intent_ledger_plan(
            expected_user_topic_intent_count=expected_user_topic_intent_count,
            expected_pivot_sites_per_intent=expected_pivot_sites_per_intent,
            average_intent_row_bytes=average_intent_row_bytes,
            average_topic_profile_row_bytes=average_topic_profile_row_bytes,
            average_intent_state_transition_row_bytes=average_intent_state_transition_row_bytes,
            expected_intent_state_transitions_per_intent=expected_intent_state_transitions_per_intent,
            expected_active_intent_ratio=expected_active_intent_ratio,
            project_horizon_years=project_horizon_years,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/spec-compilation-readiness-plan")
def list_generated_crawler_spec_compilation_readiness_plan(
    expected_script_count: int = 10_000,
    expected_active_spec_versions_per_script: int = 2,
    average_site_profile_row_bytes: int = 512,
    average_route_spec_row_bytes: int = 192,
    average_extraction_spec_row_bytes: int = 384,
    average_action_plan_row_bytes: int = 192,
    average_capability_grant_row_bytes: int = 96,
    average_compiled_adapter_cache_bytes_per_version: int = 32_768,
    expected_capabilities_per_spec: int = 4,
    expected_action_steps_per_spec: int = 12,
    expected_route_patterns_per_spec: int = 6,
    fallback_python_script_count_per_horizon: int = 1_000,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return run_service.spec_compilation_readiness_plan(
            expected_script_count=expected_script_count,
            expected_active_spec_versions_per_script=expected_active_spec_versions_per_script,
            average_site_profile_row_bytes=average_site_profile_row_bytes,
            average_route_spec_row_bytes=average_route_spec_row_bytes,
            average_extraction_spec_row_bytes=average_extraction_spec_row_bytes,
            average_action_plan_row_bytes=average_action_plan_row_bytes,
            average_capability_grant_row_bytes=average_capability_grant_row_bytes,
            average_compiled_adapter_cache_bytes_per_version=average_compiled_adapter_cache_bytes_per_version,
            expected_capabilities_per_spec=expected_capabilities_per_spec,
            expected_action_steps_per_spec=expected_action_steps_per_spec,
            expected_route_patterns_per_spec=expected_route_patterns_per_spec,
            fallback_python_script_count_per_horizon=fallback_python_script_count_per_horizon,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/recurring-schedule-capacity-plan")
def list_generated_crawler_recurring_schedule_capacity_plan(
    expected_site_count: int = 100_000,
    topics_per_site: int = 5,
    average_interval_hours: int = 24,
    average_urls_per_run: int = 50,
    average_schedule_row_bytes: int = 256,
    worker_count: int = 2_000,
    shard_count: int = 2048,
    concurrency_policy: str = "Forbid",
    starting_deadline_seconds: int = 3600,
    successful_history_limit: int = 1,
    failed_history_limit: int = 3,
    time_zone: str = "Etc/UTC",
) -> dict[str, object]:
    try:
        return run_service.recurring_schedule_capacity_plan(
            expected_site_count=expected_site_count,
            topics_per_site=topics_per_site,
            average_interval_hours=average_interval_hours,
            average_urls_per_run=average_urls_per_run,
            average_schedule_row_bytes=average_schedule_row_bytes,
            worker_count=worker_count,
            shard_count=shard_count,
            concurrency_policy=concurrency_policy,
            starting_deadline_seconds=starting_deadline_seconds,
            successful_history_limit=successful_history_limit,
            failed_history_limit=failed_history_limit,
            time_zone=time_zone,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/monitoring-window-capacity-plan")
def list_generated_crawler_monitoring_window_capacity_plan(
    expected_site_count: int = 100_000,
    topics_per_site: int = 5,
    monitoring_window_hours: int = 6,
    average_interval_hours: int = 24,
    average_urls_per_run: int = 50,
    average_monitoring_row_bytes: int = 192,
    worker_count: int = 2_000,
    shard_count: int = 2048,
) -> dict[str, object]:
    try:
        return run_service.monitoring_window_capacity_plan(
            expected_site_count=expected_site_count,
            topics_per_site=topics_per_site,
            monitoring_window_hours=monitoring_window_hours,
            average_interval_hours=average_interval_hours,
            average_urls_per_run=average_urls_per_run,
            average_monitoring_row_bytes=average_monitoring_row_bytes,
            worker_count=worker_count,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/monitoring-change-evidence-plan")
def list_generated_crawler_monitoring_change_evidence_plan(
    expected_site_count: int = 100_000,
    topics_per_site: int = 5,
    retained_monitoring_window_count: int = 30,
    average_runs_per_monitoring_window: int = 1,
    drift_candidate_rate: float = 0.12,
    average_change_evidence_row_bytes: int = 224,
    shard_count: int = 2048,
) -> dict[str, object]:
    try:
        return run_service.monitoring_change_evidence_plan(
            expected_site_count=expected_site_count,
            topics_per_site=topics_per_site,
            retained_monitoring_window_count=retained_monitoring_window_count,
            average_runs_per_monitoring_window=average_runs_per_monitoring_window,
            drift_candidate_rate=drift_candidate_rate,
            average_change_evidence_row_bytes=average_change_evidence_row_bytes,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/repair-plan")
def list_generated_repair_plan(limit: int = 20, db: Session = Depends(db_session)) -> dict[str, object]:
    return run_service.generated_repair_plan(db, limit=_bounded_limit(limit))


@router.get("/promotion-readiness-profile")
def list_promotion_readiness_profile(limit: int = 20, db: Session = Depends(db_session)) -> dict[str, object]:
    return run_service.promotion_readiness_profile(db, limit=_bounded_limit(limit))


@router.get("/deployment-profile")
def list_generated_crawler_deployment_profile(limit: int = 20, db: Session = Depends(db_session)) -> dict[str, object]:
    return run_service.generated_crawler_deployment_profile(db, limit=_bounded_limit(limit))


@router.get("/automation-plan")
def list_generated_crawler_automation_plan(limit: int = 20, db: Session = Depends(db_session)) -> dict[str, object]:
    return run_service.generated_crawler_automation_plan(db, limit=_bounded_limit(limit))


@router.get("/recurring-schedule-readiness-profile")
def list_generated_crawler_recurring_schedule_readiness_profile(
    limit: int = 20,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return run_service.recurring_schedule_readiness_profile(db, limit=_bounded_limit(limit))


@router.get("/automation-requests")
def list_generated_crawler_automation_requests(
    limit: int = 20,
    status: str | None = None,
    automation_kind: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return run_service.list_generated_crawler_automation_requests(
        db,
        limit=_bounded_limit(limit),
        status=status,
        automation_kind=_optional_automation_kind(automation_kind),
    )


@router.get("/automation-requests/queue-profile")
def list_generated_crawler_automation_request_queue_profile(
    limit: int = 20,
    automation_kind: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return run_service.generated_crawler_automation_request_queue_profile(
        db,
        limit=_bounded_limit(limit),
        automation_kind=_optional_automation_kind(automation_kind),
    )


@router.get("/automation-requests/completion-outcome-profile")
def list_generated_crawler_automation_request_completion_outcome_profile(
    limit: int = 20,
    automation_kind: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return run_service.generated_crawler_automation_request_completion_outcome_profile(
        db,
        limit=_bounded_limit(limit),
        automation_kind=_optional_automation_kind(automation_kind),
    )


@router.get("/automation-requests/improvement-priority-profile")
def list_generated_crawler_automation_request_improvement_priority_profile(
    limit: int = 20,
    automation_kind: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return run_service.generated_crawler_automation_request_improvement_priority_profile(
        db,
        limit=_bounded_limit(limit),
        automation_kind=_optional_automation_kind(automation_kind),
    )


@router.get("/automation-requests/repair-advisory-preview")
def list_generated_crawler_automation_request_repair_advisory_preview(
    limit: int = 20,
    automation_kind: str | None = None,
    repair_action: str | None = None,
    failure_reason: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.generated_crawler_automation_request_repair_advisory_preview(
            db,
            limit=_bounded_limit(limit),
            automation_kind=_optional_automation_kind(automation_kind),
            repair_action=_optional_repair_action(repair_action),
            failure_reason=_optional_failure_reason(failure_reason),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/automation-requests/retry-backoff-profile")
def list_generated_crawler_automation_request_retry_backoff_profile(
    limit: int = 20,
    automation_kind: str | None = None,
    max_retry_count: int = 3,
    initial_backoff_seconds: int = 300,
    max_backoff_seconds: int = 3600,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.generated_crawler_automation_request_retry_backoff_profile(
            db,
            limit=_bounded_limit(limit),
            automation_kind=_optional_automation_kind(automation_kind),
            max_retry_count=max_retry_count,
            initial_backoff_seconds=initial_backoff_seconds,
            max_backoff_seconds=max_backoff_seconds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/automation-requests/health-profile")
def list_generated_crawler_automation_request_health_profile(
    limit: int = 20,
    max_stalled_count: int = 3,
    automation_kind: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return run_service.generated_crawler_automation_request_health_profile(
        db,
        limit=_bounded_limit(limit),
        max_stalled_count=_max_stalled_count(max_stalled_count),
        automation_kind=_optional_automation_kind(automation_kind),
    )


@router.get("/automation-requests/dead-letter-review")
def list_generated_crawler_automation_request_dead_letter_review(
    limit: int = 20,
    automation_kind: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return run_service.generated_crawler_automation_request_dead_letter_review(
        db,
        limit=_bounded_limit(limit),
        automation_kind=_optional_automation_kind(automation_kind),
    )


@router.post("/automation-requests")
def record_generated_crawler_automation_requests(
    limit: int = 20,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return run_service.record_generated_crawler_automation_requests(db, limit=_bounded_limit(limit))


@router.post("/automation-requests/reclaim-stale")
def reclaim_stale_generated_crawler_automation_requests(
    limit: int = 20,
    max_stalled_count: int = 3,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return run_service.reclaim_stale_generated_crawler_automation_requests(
        db,
        limit=_bounded_limit(limit),
        max_stalled_count=_max_stalled_count(max_stalled_count),
    )


@router.post("/automation-requests/retry-requeue-ready")
def retry_requeue_ready_generated_crawler_automation_requests(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    reviewer = _required_text(payload.get("reviewer"), field_name="reviewer")
    automation_kind = _optional_automation_kind(payload.get("automation_kind"))
    try:
        return run_service.retry_requeue_ready_generated_crawler_automation_requests(
            db,
            reviewer=reviewer,
            limit=_bounded_limit(_optional_int_value(payload.get("limit"), default=20, field_name="limit")),
            automation_kind=automation_kind,
            max_retry_count=payload.get("max_retry_count", 3),
            initial_backoff_seconds=payload.get("initial_backoff_seconds", 300),
            max_backoff_seconds=payload.get("max_backoff_seconds", 3600),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/automation-requests/dead-letter-requeue")
def requeue_dead_letter_generated_crawler_automation_requests(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    reviewer = _required_text(payload.get("reviewer"), field_name="reviewer")
    automation_kind = _optional_automation_kind(payload.get("automation_kind"))
    try:
        return run_service.requeue_dead_letter_generated_crawler_automation_requests(
            db,
            reviewer=reviewer,
            limit=_bounded_limit(_optional_int_value(payload.get("limit"), default=20, field_name="limit")),
            automation_kind=automation_kind,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/automation-requests/claim-next")
def claim_next_generated_crawler_automation_request(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    worker_id = _required_text(payload.get("worker_id"), field_name="worker_id")
    automation_kind = _optional_automation_kind(payload.get("automation_kind"))
    automation_status = _optional_text_token(payload.get("automation_status"), field_name="automation_status", max_length=120)
    visibility_timeout_seconds = _visibility_timeout_seconds(payload.get("visibility_timeout_seconds"))
    try:
        return run_service.claim_next_generated_crawler_automation_request(
            db,
            worker_id=worker_id,
            automation_kind=automation_kind,
            automation_status=automation_status,
            visibility_timeout_seconds=visibility_timeout_seconds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/automation-requests/claim-next-preview")
def preview_next_generated_crawler_automation_request(
    automation_kind: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return run_service.preview_next_generated_crawler_automation_request(
            db,
            automation_kind=_optional_automation_kind(automation_kind),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/automation-requests/{request_id}/requeue")
def requeue_failed_generated_crawler_automation_request(
    request_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    reviewer = _required_text(payload.get("reviewer"), field_name="reviewer")
    try:
        return run_service.requeue_failed_generated_crawler_automation_request(
            db,
            request_id=request_id,
            reviewer=reviewer,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/automation-requests/{request_id}/retry-requeue")
def retry_requeue_failed_generated_crawler_automation_request(
    request_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    reviewer = _required_text(payload.get("reviewer"), field_name="reviewer")
    try:
        return run_service.retry_requeue_failed_generated_crawler_automation_request(
            db,
            request_id=request_id,
            reviewer=reviewer,
            max_retry_count=payload.get("max_retry_count", 3),
            initial_backoff_seconds=payload.get("initial_backoff_seconds", 300),
            max_backoff_seconds=payload.get("max_backoff_seconds", 3600),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/automation-requests/{request_id}/claim")
def claim_generated_crawler_automation_request(
    request_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    worker_id = _required_text(payload.get("worker_id"), field_name="worker_id")
    visibility_timeout_seconds = _visibility_timeout_seconds(payload.get("visibility_timeout_seconds"))
    try:
        return run_service.claim_generated_crawler_automation_request(
            db,
            request_id=request_id,
            worker_id=worker_id,
            visibility_timeout_seconds=visibility_timeout_seconds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/automation-requests/{request_id}/heartbeat")
def heartbeat_generated_crawler_automation_request(
    request_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    worker_id = _required_text(payload.get("worker_id"), field_name="worker_id")
    claim_token = _required_text(payload.get("claim_token"), field_name="claim_token")
    worker_stage = _required_text(payload.get("worker_stage"), field_name="worker_stage")
    progress_summary = _optional_limited_object(payload.get("progress_summary"), field_name="progress_summary")
    try:
        return run_service.heartbeat_generated_crawler_automation_request(
            db,
            request_id=request_id,
            worker_id=worker_id,
            claim_token=claim_token,
            worker_stage=worker_stage,
            progress_summary=progress_summary,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/automation-requests/{request_id}/renew")
def renew_generated_crawler_automation_request(
    request_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    worker_id = _required_text(payload.get("worker_id"), field_name="worker_id")
    claim_token = _required_text(payload.get("claim_token"), field_name="claim_token")
    visibility_timeout_seconds = _visibility_timeout_seconds(payload.get("visibility_timeout_seconds"))
    try:
        return run_service.renew_generated_crawler_automation_request(
            db,
            request_id=request_id,
            worker_id=worker_id,
            claim_token=claim_token,
            visibility_timeout_seconds=visibility_timeout_seconds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/automation-requests/{request_id}/complete")
def complete_generated_crawler_automation_request(
    request_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    worker_id = _required_text(payload.get("worker_id"), field_name="worker_id")
    claim_token = _required_text(payload.get("claim_token"), field_name="claim_token")
    completion_status = _completion_status(payload.get("completion_status"))
    completion_summary = _optional_summary(payload.get("completion_summary"))
    try:
        return run_service.complete_generated_crawler_automation_request(
            db,
            request_id=request_id,
            worker_id=worker_id,
            claim_token=claim_token,
            completion_status=completion_status,
            completion_summary=completion_summary,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers")
def create_generated_site_crawler(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.create_site_crawler(
            db,
            crawler_key=payload.get("crawler_key"),
            script_id=payload.get("script_id"),
            apex_domain_id=payload.get("apex_domain_id"),
            latest_run_id=payload.get("latest_run_id"),
            route_package_id=payload.get("route_package_id"),
            site_name=payload.get("site_name"),
            owner=payload.get("owner"),
            status=str(payload.get("status") or "draft"),
            deployment_status=str(payload.get("deployment_status") or "not_deployed"),
            schedule_status=str(payload.get("schedule_status") or "inactive"),
            review_status=str(payload.get("review_status") or "unreviewed"),
            scope=payload.get("scope"),
            seed_urls=payload.get("seed_urls"),
            topic_objective=payload.get("topic_objective"),
            schedule=payload.get("schedule"),
            field_schema=payload.get("field_schema"),
            quality_slo=payload.get("quality_slo"),
            storage_policy=payload.get("storage_policy"),
            metadata=payload.get("metadata"),
            next_due_at=_optional_datetime(payload.get("next_due_at")),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/site-crawlers")
def list_generated_site_crawlers(
    limit: int = 20,
    status: str | None = None,
    schedule_status: str | None = None,
    review_status: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.list_site_crawlers(
            db,
            limit=_bounded_limit(limit),
            status=status,
            schedule_status=schedule_status,
            review_status=review_status,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/schedule-requests")
def record_due_generated_site_crawler_schedule_requests(
    limit: int = 20,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.record_due_schedule_requests(db, limit=_bounded_limit(limit))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/schedule-worker-tick")
def tick_generated_site_crawler_schedule_worker(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    worker_id = _required_text(payload.get("worker_id"), field_name="worker_id")
    visibility_timeout_seconds = _visibility_timeout_seconds(payload.get("visibility_timeout_seconds"))
    try:
        return site_crawler_service.schedule_worker_tick(
            db,
            worker_id=worker_id,
            visibility_timeout_seconds=visibility_timeout_seconds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/schedule-requests/{request_id}/advance-cursor")
def advance_generated_site_crawler_schedule_cursor(
    request_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    payload = payload or {}
    try:
        return site_crawler_service.advance_schedule_cursor_from_request(
            db,
            request_id=request_id,
            now=_optional_datetime_field(payload.get("advanced_at"), field_name="advanced_at"),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/{crawler_id}/payloads")
def record_generated_site_crawler_useful_payload(
    crawler_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        payload_bytes, content_type = _useful_payload_bytes_and_content_type(payload)
        return site_crawler_service.record_useful_payload(
            db,
            crawler_id=crawler_id,
            generated_run_id=_required_positive_int(payload.get("generated_run_id"), field_name="generated_run_id"),
            payload=payload_bytes,
            content_type=content_type,
            idempotency_key=_optional_text_token(payload.get("idempotency_key"), field_name="idempotency_key"),
            source_capture_kind=_optional_text_token(
                payload.get("source_capture_kind"),
                field_name="source_capture_kind",
                max_length=16,
            ),
            source_capture_id=_optional_positive_int(
                payload.get("source_capture_id"),
                field_name="source_capture_id",
            ),
            template_noise_ratio=_optional_ratio(payload.get("template_noise_ratio"), field_name="template_noise_ratio"),
            source_response_digest=_optional_text_token(
                payload.get("source_response_digest"),
                field_name="source_response_digest",
                max_length=71,
            ),
            schema_version=_optional_text_token(payload.get("schema_version"), field_name="schema_version", max_length=64),
            selector_version=_optional_text_token(
                payload.get("selector_version"),
                field_name="selector_version",
                max_length=64,
            ),
            provenance=_optional_limited_object(payload.get("provenance"), field_name="provenance"),
            storage_skip_decision=_optional_bool(
                payload.get("storage_skip_decision"),
                field_name="storage_skip_decision",
            ),
            storage_skip_reason=_optional_text_token(
                payload.get("storage_skip_reason"),
                field_name="storage_skip_reason",
                max_length=120,
            ),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/site-crawlers/payload-storage-pressure-profile")
def list_generated_site_crawler_payload_storage_pressure_profile(
    limit: int = 20,
    site_crawler_id: int | None = None,
    generated_run_id: int | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.payload_storage_pressure_profile(
            db,
            limit=_bounded_limit(limit),
            site_crawler_id=site_crawler_id,
            generated_run_id=generated_run_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/site-crawlers/payload-schema-compatibility-profile")
def list_generated_site_crawler_payload_schema_compatibility_profile(
    limit: int = 20,
    site_crawler_id: int | None = None,
    generated_run_id: int | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.payload_schema_compatibility_profile(
            db,
            limit=_bounded_limit(limit),
            site_crawler_id=site_crawler_id,
            generated_run_id=generated_run_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/site-crawlers/payload-lsh-candidate-profile")
def list_generated_site_crawler_payload_lsh_candidate_profile(
    limit: int = 20,
    site_crawler_id: int | None = None,
    generated_run_id: int | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.payload_lsh_candidate_profile(
            db,
            limit=_bounded_limit(limit),
            site_crawler_id=site_crawler_id,
            generated_run_id=generated_run_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/site-crawlers/payload-lsh-similarity-verification-profile")
def list_generated_site_crawler_payload_lsh_similarity_verification_profile(
    limit: int = 20,
    site_crawler_id: int | None = None,
    generated_run_id: int | None = None,
    max_payload_bytes: int = 262_144,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.payload_lsh_similarity_verification_profile(
            db,
            limit=_bounded_limit(limit),
            site_crawler_id=site_crawler_id,
            generated_run_id=generated_run_id,
            max_payload_bytes=max_payload_bytes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/payload-lsh-similarity-verifications")
def record_generated_site_crawler_payload_lsh_similarity_verifications(
    limit: int = 20,
    site_crawler_id: int | None = None,
    generated_run_id: int | None = None,
    max_payload_bytes: int = 262_144,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.record_payload_lsh_similarity_verifications(
            db,
            limit=_bounded_limit(limit),
            site_crawler_id=site_crawler_id,
            generated_run_id=generated_run_id,
            max_payload_bytes=max_payload_bytes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/site-crawlers/payload-similarity-storage-gate-preview")
def list_generated_site_crawler_payload_similarity_storage_gate_preview(
    limit: int = 20,
    site_crawler_id: int | None = None,
    min_similarity_score: float = 0.9,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.payload_similarity_storage_gate_preview(
            db,
            limit=_bounded_limit(limit),
            site_crawler_id=site_crawler_id,
            min_similarity_score=min_similarity_score,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/site-crawlers/payload-field-similarity-candidate-profile")
def list_generated_site_crawler_payload_field_similarity_candidate_profile(
    limit: int = 20,
    site_crawler_id: int | None = None,
    generated_run_id: int | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.payload_field_similarity_candidate_profile(
            db,
            limit=_bounded_limit(limit),
            site_crawler_id=site_crawler_id,
            generated_run_id=generated_run_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/site-crawlers/payload-field-similarity-storage-gate-preview")
def list_generated_site_crawler_payload_field_similarity_storage_gate_preview(
    limit: int = 20,
    site_crawler_id: int | None = None,
    generated_run_id: int | None = None,
    min_shared_field_digest_count: int = 2,
    include_cross_crawler: bool = False,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.payload_field_similarity_storage_gate_preview(
            db,
            limit=_bounded_limit(limit),
            site_crawler_id=site_crawler_id,
            generated_run_id=generated_run_id,
            min_shared_field_digest_count=min_shared_field_digest_count,
            include_cross_crawler=include_cross_crawler,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/site-crawlers/payload-quality-trend-profile")
def list_generated_site_crawler_payload_quality_trend_profile(
    limit: int = 20,
    site_crawler_id: int | None = None,
    generated_run_id: int | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.payload_quality_trend_profile(
            db,
            limit=_bounded_limit(limit),
            site_crawler_id=site_crawler_id,
            generated_run_id=generated_run_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/site-crawlers/payload-quality-alert-profile")
def list_generated_site_crawler_payload_quality_alert_profile(
    limit: int = 20,
    site_crawler_id: int | None = None,
    generated_run_id: int | None = None,
    min_payload_count: int = 3,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.payload_quality_alert_profile(
            db,
            limit=_bounded_limit(limit),
            site_crawler_id=site_crawler_id,
            generated_run_id=generated_run_id,
            min_payload_count=min_payload_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/site-crawlers/payload-quality-runbook-profile")
def list_generated_site_crawler_payload_quality_runbook_profile(
    limit: int = 20,
    site_crawler_id: int | None = None,
    generated_run_id: int | None = None,
    min_payload_count: int = 3,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.payload_quality_runbook_profile(
            db,
            limit=_bounded_limit(limit),
            site_crawler_id=site_crawler_id,
            generated_run_id=generated_run_id,
            min_payload_count=min_payload_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/site-crawlers/payload-quality-prometheus-metrics")
def list_generated_site_crawler_payload_quality_prometheus_metrics(
    limit: int = 20,
    site_crawler_id: int | None = None,
    generated_run_id: int | None = None,
    min_payload_count: int = 3,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.payload_quality_prometheus_metrics(
            db,
            limit=_bounded_limit(limit),
            site_crawler_id=site_crawler_id,
            generated_run_id=generated_run_id,
            min_payload_count=min_payload_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/site-crawlers/payload-quality-prometheus-alert-rules")
def list_generated_site_crawler_payload_quality_prometheus_alert_rules() -> dict[str, object]:
    return site_crawler_service.payload_quality_prometheus_alert_rules()


@router.get("/site-crawlers/payload-quality-webhook-payload-profile")
def list_generated_site_crawler_payload_quality_webhook_payload_profile(
    limit: int = 20,
    site_crawler_id: int | None = None,
    generated_run_id: int | None = None,
    min_payload_count: int = 3,
    min_status: str = "warning",
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.payload_quality_webhook_payload_profile(
            db,
            limit=_bounded_limit(limit),
            site_crawler_id=site_crawler_id,
            generated_run_id=generated_run_id,
            min_payload_count=min_payload_count,
            min_status=min_status,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/payload-quality-alert-notifications-enqueue")
def enqueue_generated_site_crawler_payload_quality_alert_notification(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.enqueue_payload_quality_alert_notification(
            db,
            target_key=_optional_text_value(payload.get("target_key"), default="default") or "default",
            target_endpoint_hash_prefix=_optional_text_value(
                payload.get("target_endpoint_hash_prefix"),
                default=None,
            ),
            limit=_optional_int_value(payload.get("limit"), default=20, field_name="limit"),
            site_crawler_id=_optional_int(payload.get("site_crawler_id")),
            generated_run_id=_optional_int(payload.get("generated_run_id")),
            min_payload_count=_optional_int_value(
                payload.get("min_payload_count"),
                default=3,
                field_name="min_payload_count",
            ),
            min_status=_optional_text_value(payload.get("min_status"), default="warning") or "warning",
            max_attempts=_optional_int_value(payload.get("max_attempts"), default=3, field_name="max_attempts"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/site-crawlers/payload-quality-alert-notification-queue-profile")
def list_generated_site_crawler_payload_quality_alert_notification_queue_profile(
    limit: int = 20,
    target_key: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.payload_quality_alert_notification_queue_profile(
            db,
            limit=_bounded_limit(limit),
            target_key=target_key,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/site-crawlers/payload-quality-alert-notification-queue-alert-profile")
def list_generated_site_crawler_payload_quality_alert_notification_queue_alert_profile(
    limit: int = 20,
    target_key: str | None = None,
    pending_due_warning_threshold: int = 1,
    pending_due_critical_threshold: int = 100,
    oldest_due_age_warning_seconds: int = 300,
    oldest_due_age_critical_seconds: int = 1800,
    retry_pending_warning_threshold: int = 1,
    retry_pending_critical_threshold: int = 100,
    claimed_expired_warning_threshold: int = 1,
    claimed_expired_critical_threshold: int = 10,
    failed_warning_threshold: int = 1,
    failed_critical_threshold: int = 10,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.payload_quality_alert_notification_queue_alert_profile(
            db,
            limit=_bounded_limit(limit),
            target_key=target_key,
            pending_due_warning_threshold=pending_due_warning_threshold,
            pending_due_critical_threshold=pending_due_critical_threshold,
            oldest_due_age_warning_seconds=oldest_due_age_warning_seconds,
            oldest_due_age_critical_seconds=oldest_due_age_critical_seconds,
            retry_pending_warning_threshold=retry_pending_warning_threshold,
            retry_pending_critical_threshold=retry_pending_critical_threshold,
            claimed_expired_warning_threshold=claimed_expired_warning_threshold,
            claimed_expired_critical_threshold=claimed_expired_critical_threshold,
            failed_warning_threshold=failed_warning_threshold,
            failed_critical_threshold=failed_critical_threshold,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/payload-quality-alert-notification-claim-next")
def claim_next_generated_site_crawler_payload_quality_alert_notification(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.claim_next_payload_quality_alert_notification(
            db,
            worker_id=_required_text(payload.get("worker_id"), field_name="worker_id", max_length=255),
            target_key=_optional_text_value(payload.get("target_key"), default=None),
            visibility_timeout_seconds=_optional_int_value(
                payload.get("visibility_timeout_seconds"),
                default=300,
                field_name="visibility_timeout_seconds",
            ),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/payload-quality-alert-notification-reclaim-expired")
def reclaim_expired_generated_site_crawler_payload_quality_alert_notification_claims(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.reclaim_expired_payload_quality_alert_notification_claims(
            db,
            limit=_optional_int_value(payload.get("limit"), default=20, field_name="limit"),
            retry_delay_seconds=_optional_int_value(
                payload.get("retry_delay_seconds"),
                default=300,
                field_name="retry_delay_seconds",
            ),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/payload-quality-alert-notifications/{notification_id}/delivery-result")
def record_generated_site_crawler_payload_quality_alert_notification_delivery_result(
    notification_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.record_payload_quality_alert_notification_delivery_result(
            db,
            notification_id=notification_id,
            delivery_result=_required_text(payload.get("delivery_result"), field_name="delivery_result", max_length=32),
            http_status=_optional_int(payload.get("http_status")),
            error_kind=_optional_text_value(payload.get("error_kind"), default=None),
            retry_delay_seconds=_optional_int_value(
                payload.get("retry_delay_seconds"),
                default=300,
                field_name="retry_delay_seconds",
            ),
            worker_id=_optional_text_value(payload.get("worker_id"), default=None),
            claim_token=_optional_text_value(payload.get("claim_token"), default=None),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/site-crawlers/payload-selector-drift-repair-profile")
def list_generated_site_crawler_payload_selector_drift_repair_profile(
    limit: int = 20,
    site_crawler_id: int | None = None,
    generated_run_id: int | None = None,
    min_payload_count: int = 3,
    field_missing_rate_threshold: float = 0.5,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.payload_selector_drift_repair_profile(
            db,
            limit=_bounded_limit(limit),
            site_crawler_id=site_crawler_id,
            generated_run_id=generated_run_id,
            min_payload_count=min_payload_count,
            field_missing_rate_threshold=field_missing_rate_threshold,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/site-crawlers/selector-repair-policy-profile")
def list_generated_site_crawler_selector_repair_policy_profile(
    limit: int = 20,
    site_crawler_id: int | None = None,
    generated_run_id: int | None = None,
    min_payload_count: int = 3,
    field_missing_rate_threshold: float = 0.5,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.selector_repair_policy_profile(
            db,
            limit=_bounded_limit(limit),
            site_crawler_id=site_crawler_id,
            generated_run_id=generated_run_id,
            min_payload_count=min_payload_count,
            field_missing_rate_threshold=field_missing_rate_threshold,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/{crawler_id}/selector-drift-repair-requests")
def enqueue_generated_site_crawler_selector_drift_repair_requests(
    crawler_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.enqueue_selector_drift_repair_requests(
            db,
            site_crawler_id=crawler_id,
            limit=_bounded_limit(int(body.get("limit", 20))),
            generated_run_id=body.get("generated_run_id"),
            min_payload_count=int(body.get("min_payload_count", 3)),
            field_missing_rate_threshold=float(body.get("field_missing_rate_threshold", 0.5)),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-drift-repair-requests/{request_id}/process-claimed")
def process_claimed_generated_site_crawler_selector_drift_repair_request(
    request_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.process_claimed_selector_drift_repair_request(
            db,
            request_id=request_id,
            worker_id=_required_text(payload.get("worker_id"), field_name="worker_id"),
            claim_token=_required_text(payload.get("claim_token"), field_name="claim_token"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/site-crawlers/selector-drift-repair-requests/{request_id}/trial-profile")
def get_generated_site_crawler_selector_drift_repair_trial_profile(
    request_id: int,
    limit: int = 20,
    min_selector_success_rate: float = 0.8,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.selector_drift_repair_trial_profile(
            db,
            request_id=request_id,
            limit=_bounded_limit(limit),
            min_selector_success_rate=min_selector_success_rate,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/site-crawlers/selector-drift-repair-requests/{request_id}/candidate-selector-trial-profile")
def get_generated_site_crawler_selector_drift_candidate_selector_trial_profile(
    request_id: int,
    limit: int = 20,
    max_source_bytes: int = 262_144,
    max_candidate_selectors: int = 8,
    min_candidate_success_rate: float = 0.8,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.selector_drift_candidate_selector_trial_profile(
            db,
            request_id=request_id,
            limit=_bounded_limit(limit),
            max_source_bytes=max_source_bytes,
            max_candidate_selectors=max_candidate_selectors,
            min_candidate_success_rate=min_candidate_success_rate,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-drift-repair-requests/{request_id}/candidate-selector-trials")
def record_generated_site_crawler_selector_drift_candidate_selector_trials(
    request_id: int,
    limit: int = 20,
    max_source_bytes: int = 262_144,
    max_candidate_selectors: int = 8,
    min_candidate_success_rate: float = 0.8,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.record_selector_drift_candidate_selector_trials(
            db,
            request_id=request_id,
            limit=_bounded_limit(limit),
            max_source_bytes=max_source_bytes,
            max_candidate_selectors=max_candidate_selectors,
            min_candidate_success_rate=min_candidate_success_rate,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-repair-trials/{trial_id}/approval")
def approve_generated_site_crawler_selector_repair_trial(
    trial_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.approve_selector_drift_candidate_selector_trial(
            db,
            trial_id=trial_id,
            decision=_required_text(payload.get("decision"), field_name="decision"),
            reviewer_id=_required_text(payload.get("reviewer_id"), field_name="reviewer_id", max_length=255),
            review_note=_optional_text_token(payload.get("review_note"), field_name="review_note", max_length=1000),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-repair-approvals/{approval_id}/update-proposal")
def record_generated_site_crawler_selector_update_proposal(
    approval_id: int,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.record_selector_drift_selector_update_proposal(
            db,
            approval_id=approval_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-update-proposals/{proposal_id}/materialization-requests")
def record_generated_site_crawler_selector_materialization_request(
    proposal_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.record_selector_drift_selector_materialization_request(
            db,
            proposal_id=proposal_id,
            materialization_kind=str(body.get("materialization_kind") or "generated_spec_selector_materialization"),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-materialization-requests/{materialization_request_id}/process")
def process_generated_site_crawler_selector_materialization_request(
    materialization_request_id: int,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.process_selector_drift_selector_materialization_request(
            db,
            materialization_request_id=materialization_request_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-materialization-requests/{materialization_request_id}/materialize-deterministic-patch-artifact")
def materialize_generated_site_crawler_selector_deterministic_patch_artifact(
    materialization_request_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.materialize_selector_drift_deterministic_patch_artifact(
            db,
            materialization_request_id=materialization_request_id,
            limit=int(body.get("limit") or 20),
            max_source_bytes=int(body.get("max_source_bytes") or 262_144),
            max_candidate_selectors=int(body.get("max_candidate_selectors") or 8),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-materialization-requests/{materialization_request_id}/patch-artifacts")
def record_generated_site_crawler_selector_patch_artifact(
    materialization_request_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.record_selector_drift_selector_patch_artifact(
            db,
            materialization_request_id=materialization_request_id,
            patch_storage_key=_required_text(payload.get("patch_storage_key"), field_name="patch_storage_key", max_length=1024),
            patch_digest=_required_text(payload.get("patch_digest"), field_name="patch_digest", max_length=160),
            patch_size_bytes=_required_positive_int(payload.get("patch_size_bytes"), field_name="patch_size_bytes"),
            patch_content_type=_required_text(
                payload.get("patch_content_type") or "application/json",
                field_name="patch_content_type",
                max_length=120,
            ),
            patch_schema_version=_required_text(
                payload.get("patch_schema_version") or "generated-site-crawler-selector-patch-v1",
                field_name="patch_schema_version",
                max_length=96,
            ),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-patch-artifacts/{patch_artifact_id}/verify")
def verify_generated_site_crawler_selector_patch_artifact(
    patch_artifact_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.verify_selector_drift_selector_patch_artifact(
            db,
            patch_artifact_id=patch_artifact_id,
            max_patch_bytes=int(body.get("max_patch_bytes") or 65_536),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-patch-artifacts/{patch_artifact_id}/apply")
def apply_generated_site_crawler_selector_patch_artifact(
    patch_artifact_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.apply_selector_drift_selector_patch_artifact(
            db,
            patch_artifact_id=patch_artifact_id,
            max_patch_bytes=int(body.get("max_patch_bytes") or 65_536),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-patch-artifacts/{patch_artifact_id}/post-apply-trial")
def post_apply_trial_generated_site_crawler_selector_patch_artifact(
    patch_artifact_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.post_apply_trial_selector_drift_selector_patch_artifact(
            db,
            patch_artifact_id=patch_artifact_id,
            max_patch_bytes=int(body.get("max_patch_bytes") or 65_536),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-patch-artifacts/{patch_artifact_id}/post-apply-source-trial")
def post_apply_source_trial_generated_site_crawler_selector_patch_artifact(
    patch_artifact_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.post_apply_source_trial_selector_drift_selector_patch_artifact(
            db,
            patch_artifact_id=patch_artifact_id,
            limit=int(body.get("limit") or 20),
            max_source_bytes=int(body.get("max_source_bytes") or 262_144),
            max_patch_bytes=int(body.get("max_patch_bytes") or 65_536),
            min_success_rate=float(body.get("min_success_rate") or 0.8),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-patch-artifacts/{patch_artifact_id}/post-apply-live-payload-trial")
def post_apply_live_payload_trial_generated_site_crawler_selector_patch_artifact(
    patch_artifact_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.post_apply_live_payload_trial_selector_drift_selector_patch_artifact(
            db,
            patch_artifact_id=patch_artifact_id,
            limit=int(body.get("limit") or 20),
            max_source_bytes=int(body.get("max_source_bytes") or 262_144),
            max_text_chars=int(body.get("max_text_chars") or 65_536),
            min_field_coverage_ratio=float(body.get("min_field_coverage_ratio") or 0.8),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-patch-artifacts/{patch_artifact_id}/promotion-review")
def review_generated_site_crawler_selector_patch_artifact_promotion(
    patch_artifact_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.review_selector_drift_selector_patch_promotion(
            db,
            patch_artifact_id=patch_artifact_id,
            decision=_required_text(payload.get("decision"), field_name="decision", max_length=32),
            reviewer_id=_required_text(payload.get("reviewer_id"), field_name="reviewer_id", max_length=255),
            review_note=_optional_text_token(payload.get("review_note"), field_name="review_note", max_length=1000),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-patch-artifacts/{patch_artifact_id}/rollback")
def rollback_generated_site_crawler_selector_patch_artifact(
    patch_artifact_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.rollback_selector_drift_selector_patch_artifact(
            db,
            patch_artifact_id=patch_artifact_id,
            reviewer_id=_required_text(payload.get("reviewer_id"), field_name="reviewer_id", max_length=255),
            rollback_reason=_optional_text_token(
                payload.get("rollback_reason"),
                field_name="rollback_reason",
                max_length=1000,
            ),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/{crawler_id}/selector-patch-health-rollback-controller")
def run_generated_site_crawler_selector_patch_health_rollback_controller(
    crawler_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.selector_patch_health_rollback_controller(
            db,
            crawler_id=crawler_id,
            apply=_optional_bool(body.get("apply"), field_name="apply"),
            limit=int(body.get("limit") or 20),
            min_payload_count=int(body.get("min_payload_count") or 3),
            generated_run_id=body.get("generated_run_id"),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/site-crawlers/{crawler_id}/selector-patch-holdout-profile")
def get_generated_site_crawler_selector_patch_holdout_profile(
    crawler_id: int,
    limit: int = 20,
    min_holdout_payload_count: int = 10,
    max_rejected_payload_rate: float = 0.2,
    generated_run_id: int | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.selector_patch_holdout_profile(
            db,
            crawler_id=crawler_id,
            limit=limit,
            min_holdout_payload_count=min_holdout_payload_count,
            max_rejected_payload_rate=max_rejected_payload_rate,
            generated_run_id=generated_run_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/{crawler_id}/selector-patch-auto-promotion-controller")
def run_generated_site_crawler_selector_patch_auto_promotion_controller(
    crawler_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.selector_patch_auto_promotion_controller(
            db,
            crawler_id=crawler_id,
            apply=_optional_bool(body.get("apply"), field_name="apply"),
            limit=int(body.get("limit") or 20),
            min_holdout_payload_count=int(body.get("min_holdout_payload_count") or 10),
            max_rejected_payload_rate=float(body.get("max_rejected_payload_rate") or 0.2),
            generated_run_id=body.get("generated_run_id"),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/{crawler_id}/selector-patch-registry-promotion-controller")
def run_generated_site_crawler_selector_patch_registry_promotion_controller(
    crawler_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.selector_patch_registry_promotion_controller(
            db,
            crawler_id=crawler_id,
            apply=_optional_bool(body.get("apply"), field_name="apply"),
            patch_artifact_id=body.get("patch_artifact_id"),
            limit=int(body.get("limit") or 20),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/{crawler_id}/selector-patch-script-registry-activation-controller")
def run_generated_site_crawler_selector_patch_script_registry_activation_controller(
    crawler_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.selector_patch_script_registry_activation_controller(
            db,
            crawler_id=crawler_id,
            apply=_optional_bool(body.get("apply"), field_name="apply"),
            patch_artifact_id=body.get("patch_artifact_id"),
            limit=int(body.get("limit") or 20),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/{crawler_id}/selector-patch-deployment-rollout-controller")
def run_generated_site_crawler_selector_patch_deployment_rollout_controller(
    crawler_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.selector_patch_deployment_rollout_controller(
            db,
            crawler_id=crawler_id,
            apply=_optional_bool(body.get("apply"), field_name="apply"),
            patch_artifact_id=body.get("patch_artifact_id"),
            limit=int(body.get("limit") or 20),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/{crawler_id}/selector-patch-schedule-activation-controller")
def run_generated_site_crawler_selector_patch_schedule_activation_controller(
    crawler_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.selector_patch_schedule_activation_controller(
            db,
            crawler_id=crawler_id,
            apply=_optional_bool(body.get("apply"), field_name="apply"),
            patch_artifact_id=body.get("patch_artifact_id"),
            limit=int(body.get("limit") or 20),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/{crawler_id}/selector-patch-schedule-request-enqueue-controller")
def run_generated_site_crawler_selector_patch_schedule_request_enqueue_controller(
    crawler_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.selector_patch_schedule_request_enqueue_controller(
            db,
            crawler_id=crawler_id,
            apply=_optional_bool(body.get("apply"), field_name="apply"),
            patch_artifact_id=body.get("patch_artifact_id"),
            limit=int(body.get("limit") or 20),
            now=_optional_datetime_field(body.get("now"), field_name="now"),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/site-crawlers/{crawler_id}/frontier-result-handoff-profile")
def get_generated_site_crawler_frontier_result_handoff_profile(
    crawler_id: int,
    limit: int = 100,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.frontier_result_handoff_profile(
            db,
            crawler_id=crawler_id,
            limit=limit,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/site-crawlers/{crawler_id}/frontier-payload-writer-candidate-profile")
def get_generated_site_crawler_frontier_payload_writer_candidate_profile(
    crawler_id: int,
    limit: int = 100,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.frontier_payload_writer_candidate_profile(
            db,
            crawler_id=crawler_id,
            limit=limit,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/{crawler_id}/frontier-payload-extraction-write-next")
def write_next_generated_site_crawler_frontier_payload_candidate(
    crawler_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    request_payload = payload or {}
    try:
        return site_crawler_service.write_next_frontier_payload_candidate(
            db,
            crawler_id=crawler_id,
            limit=_bounded_limit(int(request_payload.get("limit", 100))),
            max_source_bytes=int(request_payload.get("max_source_bytes", 262_144)),
            max_text_chars=int(request_payload.get("max_text_chars", 20_000)),
            apply=_optional_bool(request_payload.get("apply"), field_name="apply"),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/payload-extraction-work-items/{work_item_id}/heartbeat")
def heartbeat_generated_site_crawler_payload_extraction_work_item(
    work_item_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    request_payload = payload or {}
    try:
        return site_crawler_service.heartbeat_payload_extraction_work_item(
            db,
            work_item_id=work_item_id,
            worker_id=request_payload.get("worker_id", ""),
            claim_token=request_payload.get("claim_token", ""),
            worker_stage=request_payload.get("worker_stage", "extracting"),
            progress_summary=request_payload.get("progress_summary")
            if isinstance(request_payload.get("progress_summary"), dict)
            else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/payload-extraction-work-items/{work_item_id}/renew")
def renew_generated_site_crawler_payload_extraction_work_item_claim(
    work_item_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    request_payload = payload or {}
    try:
        return site_crawler_service.renew_payload_extraction_work_item_claim(
            db,
            work_item_id=work_item_id,
            worker_id=request_payload.get("worker_id", ""),
            claim_token=request_payload.get("claim_token", ""),
            visibility_timeout_seconds=int(request_payload.get("visibility_timeout_seconds", 300)),
        )
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/site-crawlers/payload-extraction-work-items/liveness-profile")
def get_generated_site_crawler_payload_extraction_work_item_liveness_profile(
    heartbeat_stale_after_seconds: int = 120,
    limit: int = 100,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.payload_extraction_work_item_liveness_profile(
            db,
            heartbeat_stale_after_seconds=heartbeat_stale_after_seconds,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/payload-extraction-worker-lease-acquire")
def acquire_generated_site_crawler_payload_extraction_worker_lease(
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    request_payload = payload or {}
    try:
        return site_crawler_service.acquire_payload_extraction_worker_lease(
            db,
            worker_id=request_payload.get("worker_id", ""),
            worker_group=request_payload.get("worker_group", "default"),
            lease_duration_seconds=int(request_payload.get("lease_duration_seconds", 30)),
            heartbeat_interval_seconds=int(request_payload.get("heartbeat_interval_seconds", 10)),
        )
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/payload-extraction-worker-lease-renew")
def renew_generated_site_crawler_payload_extraction_worker_lease(
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    request_payload = payload or {}
    try:
        return site_crawler_service.renew_payload_extraction_worker_lease(
            db,
            worker_id=request_payload.get("worker_id", ""),
            worker_group=request_payload.get("worker_group", "default"),
            lease_generation=int(request_payload.get("lease_generation", 0)),
        )
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/payload-extraction-worker-lease-release")
def release_generated_site_crawler_payload_extraction_worker_lease(
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    request_payload = payload or {}
    try:
        return site_crawler_service.release_payload_extraction_worker_lease(
            db,
            worker_id=request_payload.get("worker_id", ""),
            worker_group=request_payload.get("worker_group", "default"),
            lease_generation=int(request_payload.get("lease_generation", 0)),
        )
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/payload-extraction-worker-lease-expire-stale")
def expire_stale_generated_site_crawler_payload_extraction_worker_leases(
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    request_payload = payload or {}
    worker_group = request_payload.get("worker_group")
    try:
        return site_crawler_service.expire_stale_payload_extraction_worker_leases(
            db,
            limit=int(request_payload.get("limit", 100)),
            worker_group=str(worker_group).strip() if worker_group is not None else None,
        )
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/site-crawlers/payload-extraction-worker-lease-liveness-profile")
def get_generated_site_crawler_payload_extraction_worker_lease_liveness_profile(
    limit: int = 100,
    worker_group: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.payload_extraction_worker_lease_liveness_profile(
            db,
            limit=limit,
            worker_group=worker_group,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/site-crawlers/payload-extraction-worker-fleet-profile")
def get_generated_site_crawler_payload_extraction_worker_fleet_profile(
    limit: int = 100,
    worker_group: str | None = None,
    heartbeat_stale_after_seconds: int = 120,
    target_ready_backlog_per_worker: int = 50,
    max_recommended_worker_count: int = 1000,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.payload_extraction_worker_fleet_profile(
            db,
            limit=limit,
            worker_group=worker_group,
            heartbeat_stale_after_seconds=heartbeat_stale_after_seconds,
            target_ready_backlog_per_worker=target_ready_backlog_per_worker,
            max_recommended_worker_count=max_recommended_worker_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/site-crawlers/{crawler_id}")
def get_generated_site_crawler(crawler_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    row = site_crawler_service.get_site_crawler(db, crawler_id)
    if row is None:
        raise HTTPException(status_code=404, detail="generated site crawler not found")
    return row


@router.post("/site-crawlers/{crawler_id}/review")
def review_generated_site_crawler(
    crawler_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    reviewer = _required_text(payload.get("reviewer"), field_name="reviewer")
    review_status = _required_text(payload.get("review_status"), field_name="review_status")
    try:
        return site_crawler_service.review_site_crawler(
            db,
            crawler_id=crawler_id,
            review_status=review_status,
            reviewer=reviewer,
            review_note=_optional_review_note(payload.get("review_note")),
            status=_optional_status(payload.get("status")),
            schedule_status=_optional_schedule_status(payload.get("schedule_status")),
            deployment_status=_optional_deployment_status(payload.get("deployment_status")),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/runs/{run_id}")
def get_generated_script_run(run_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    run = run_service.get_generated_script_run(db, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="generated script run not found")
    return run


@router.get("")
def list_generated_scripts() -> dict[str, list[str]]:
    return file_service.list_generated_scripts()


@router.get("/{script_name}/preview")
def preview_generated_script(script_name: str) -> dict[str, object]:
    try:
        return file_service.preview_generated_script(script_name)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="generated script not found") from exc


@router.get("/{script_name}/diff/{other_script_name}")
def diff_generated_scripts(script_name: str, other_script_name: str) -> dict[str, object]:
    try:
        return file_service.diff_generated_scripts(script_name, other_script_name)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="one or both generated scripts not found") from exc


def _optional_int(value: object) -> int | None:
    if value in (None, ""):
        return None
    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="benchmark_dataset_id must be an integer") from exc
    if result < 1:
        raise HTTPException(status_code=400, detail="benchmark_dataset_id must be a positive integer")
    return result


def _required_positive_int(value: object, *, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise HTTPException(status_code=400, detail=f"{field_name} must be a positive integer")
    if value < 1:
        raise HTTPException(status_code=400, detail=f"{field_name} must be a positive integer")
    return value


def _optional_positive_int(value: object, *, field_name: str) -> int | None:
    if value in (None, ""):
        return None
    return _required_positive_int(value, field_name=field_name)


def _optional_non_negative_float(value: object, *, field_name: str) -> float | None:
    if value in (None, ""):
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise HTTPException(status_code=400, detail=f"{field_name} must be a non-negative number")
    parsed = float(value)
    if parsed < 0:
        raise HTTPException(status_code=400, detail=f"{field_name} must be a non-negative number")
    return parsed


def _required_non_negative_float(value: object, *, field_name: str) -> float:
    parsed = _optional_non_negative_float(value, field_name=field_name)
    if parsed is None:
        raise HTTPException(status_code=400, detail=f"{field_name} is required")
    return parsed


def _optional_text_value(value: object, *, default: str | None) -> str | None:
    if value in (None, ""):
        return default
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail="value must be a string")
    text = value.strip()
    return text or default


def _optional_query_text(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.strip()
    return text or None


def _enforce_generated_script_ai_token_quota(db: Session) -> None:
    if os.getenv("WEBARCHIVER_AI_TOKEN_QUOTA_ENFORCEMENT_ENABLED", "").strip().lower() not in {
        "1",
        "true",
        "yes",
        "on",
    }:
        return
    max_tokens = _optional_env_positive_int("WEBARCHIVER_AI_TOKEN_QUOTA_MAX_TOKENS")
    if max_tokens is None:
        return
    window_seconds = _optional_env_positive_int("WEBARCHIVER_AI_TOKEN_QUOTA_WINDOW_SECONDS") or 3600
    requested_tokens = _optional_env_non_negative_int("WEBARCHIVER_AI_TOKEN_QUOTA_REQUEST_ESTIMATE_TOKENS") or 0
    quota_profile = run_service.enforce_ai_call_token_quota(
        db,
        max_tokens=max_tokens,
        window_seconds=window_seconds,
        requested_tokens=requested_tokens,
    )
    if quota_profile.get("decision") == "blocked":
        raise HTTPException(status_code=429, detail=quota_profile)


def _generated_script_ai_budget_approval_gate_fn():
    if os.getenv("WEBARCHIVER_AI_BUDGET_APPROVAL_ENFORCEMENT_ENABLED", "").strip().lower() not in {
        "1",
        "true",
        "yes",
        "on",
    }:
        return None

    def _gate(db: Session, provider_stage: str) -> None:
        _enforce_generated_script_ai_budget_approval(db, provider_stage=provider_stage)

    return _gate


def _enforce_generated_script_ai_budget_approval(db: Session, *, provider_stage: str | None = None) -> None:
    budget_scope = os.getenv("WEBARCHIVER_AI_BUDGET_APPROVAL_SCOPE", "generatedscripts").strip()
    if not budget_scope:
        raise HTTPException(status_code=503, detail="WEBARCHIVER_AI_BUDGET_APPROVAL_SCOPE is required")
    requested_tokens = _optional_env_non_negative_int("WEBARCHIVER_AI_BUDGET_APPROVAL_REQUEST_ESTIMATE_TOKENS")
    if requested_tokens is None:
        requested_tokens = _optional_env_non_negative_int("WEBARCHIVER_AI_TOKEN_QUOTA_REQUEST_ESTIMATE_TOKENS") or 0
    requested_cost = _optional_env_non_negative_float("WEBARCHIVER_AI_BUDGET_APPROVAL_REQUEST_ESTIMATE_COST") or 0.0
    lookback_seconds = _optional_env_positive_int("WEBARCHIVER_AI_BUDGET_APPROVAL_LOOKBACK_SECONDS") or 3600
    approval_limit = _optional_env_positive_int("WEBARCHIVER_AI_BUDGET_APPROVAL_LIMIT") or 1000
    provider = _optional_env_text("WEBARCHIVER_AI_BUDGET_APPROVAL_PROVIDER")
    model = _optional_env_text("WEBARCHIVER_AI_BUDGET_APPROVAL_MODEL")
    approval_profile = run_service.enforce_ai_budget_approval(
        db,
        budget_scope=budget_scope,
        requested_tokens=requested_tokens,
        requested_cost=requested_cost,
        provider=provider,
        model=model,
        provider_stage=provider_stage,
        lookback_seconds=lookback_seconds,
        approval_limit=approval_limit,
    )
    if approval_profile.get("decision") == "blocked":
        raise HTTPException(status_code=429, detail=approval_profile)


def _optional_env_positive_int(name: str) -> int | None:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return None
    try:
        parsed = int(value)
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=f"{name} must be a positive integer") from exc
    if parsed < 1:
        raise HTTPException(status_code=503, detail=f"{name} must be a positive integer")
    return parsed


def _optional_env_non_negative_int(name: str) -> int | None:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return None
    try:
        parsed = int(value)
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=f"{name} must be a non-negative integer") from exc
    if parsed < 0:
        raise HTTPException(status_code=503, detail=f"{name} must be a non-negative integer")
    return parsed


def _optional_env_non_negative_float(name: str) -> float | None:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return None
    try:
        parsed = float(value)
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=f"{name} must be a non-negative number") from exc
    if not math.isfinite(parsed) or parsed < 0:
        raise HTTPException(status_code=503, detail=f"{name} must be a non-negative number")
    return parsed


def _optional_env_text(name: str) -> str | None:
    value = os.getenv(name)
    if value is None:
        return None
    text = value.strip()
    return text or None


def _optional_datetime(value: object) -> datetime | None:
    return _optional_datetime_field(value, field_name="next_due_at")


def _optional_datetime_field(value: object, *, field_name: str) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail=f"{field_name} must be an ISO 8601 datetime string")
    text = value.strip()
    if not text:
        return None
    try:
        normalized = text.replace("Z", "+00:00")
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"{field_name} must be an ISO 8601 datetime string") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _required_datetime_field(value: object, *, field_name: str) -> datetime:
    parsed = _optional_datetime_field(value, field_name=field_name)
    if parsed is None:
        raise HTTPException(status_code=400, detail=f"{field_name} is required")
    return parsed


def _bounded_limit(value: int) -> int:
    if value < 1 or value > 100:
        raise HTTPException(status_code=400, detail="limit must be between 1 and 100")
    return value


def _optional_int_value(value: object, *, default: int, field_name: str) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise HTTPException(status_code=400, detail=f"{field_name} must be an integer")
    return value


def _optional_non_negative_int_value(value: object, *, default: int, field_name: str) -> int:
    parsed = _optional_int_value(value, default=default, field_name=field_name)
    if parsed < 0:
        raise HTTPException(status_code=400, detail=f"{field_name} must be a non-negative integer")
    return parsed


def _required_text(value: object, *, field_name: str, max_length: int = 120) -> str:
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail=f"{field_name} is required")
    text = value.strip()
    if not text:
        raise HTTPException(status_code=400, detail=f"{field_name} is required")
    if len(text) > max_length:
        raise HTTPException(status_code=400, detail=f"{field_name} must be {max_length} characters or fewer")
    return text


def _optional_text_token(value: object, *, field_name: str, max_length: int = 255) -> str | None:
    if value in (None, ""):
        return None
    return _required_text(value, field_name=field_name, max_length=max_length)


def _optional_dict(value: object) -> dict[str, object] | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise HTTPException(status_code=400, detail="summary fields must be objects")
    return value


def _optional_ratio(value: object, *, field_name: str) -> float | None:
    if value in (None, ""):
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise HTTPException(status_code=400, detail=f"{field_name} must be a number between 0 and 1")
    ratio = float(value)
    if ratio < 0 or ratio > 1:
        raise HTTPException(status_code=400, detail=f"{field_name} must be a number between 0 and 1")
    return ratio


def _ratio_value(value: object, *, field_name: str) -> float:
    ratio = _optional_ratio(value, field_name=field_name)
    if ratio is None:
        raise HTTPException(status_code=400, detail=f"{field_name} must be a number between 0 and 1")
    return ratio


def _useful_payload_bytes_and_content_type(payload: dict[str, object]) -> tuple[bytes, str]:
    if "payload" not in payload:
        raise HTTPException(status_code=400, detail="payload is required")
    raw_payload = payload.get("payload")
    content_type = _optional_text_token(payload.get("content_type"), field_name="content_type", max_length=120)
    if isinstance(raw_payload, bytes):
        data = raw_payload
        default_content_type = "application/octet-stream"
    elif isinstance(raw_payload, bytearray):
        data = bytes(raw_payload)
        default_content_type = "application/octet-stream"
    elif isinstance(raw_payload, str):
        data = raw_payload.encode("utf-8")
        default_content_type = "text/plain; charset=utf-8"
    elif isinstance(raw_payload, (dict, list)):
        data = json.dumps(raw_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        default_content_type = "application/json"
    else:
        raise HTTPException(status_code=400, detail="payload must be a string, object, array, or bytes")
    if not data:
        raise HTTPException(status_code=400, detail="payload must not be empty")
    return data, content_type or default_content_type


def _optional_automation_kind(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail="automation_kind must be schedule, sensor, or repair")
    automation_kind = value.strip()
    if not automation_kind:
        return None
    if automation_kind not in {"schedule", "sensor", "repair"}:
        raise HTTPException(status_code=400, detail="automation_kind must be schedule, sensor, or repair")
    return automation_kind


def _optional_repair_action(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail=_REPAIR_ACTION_ERROR)
    repair_action = value.strip()
    if not repair_action:
        return None
    if repair_action not in {
        "manual_review_before_requeue",
        "prioritize_generated_spec_or_schema_repair",
        "inspect_worker_runtime",
        "inspect_failed_request_summary",
    }:
        raise HTTPException(status_code=400, detail=_REPAIR_ACTION_ERROR)
    return repair_action


def _optional_failure_reason(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail="failure_reason must be a compact low-cardinality token")
    failure_reason = value.strip()
    if not failure_reason:
        return None
    if len(failure_reason) > 160:
        raise HTTPException(status_code=400, detail="failure_reason must be a compact low-cardinality token")
    if any(marker in failure_reason.lower() for marker in ("://", "\n", "\r", "\t", " ")):
        raise HTTPException(status_code=400, detail="failure_reason must be a compact low-cardinality token")
    if not all(character.isalnum() or character in {"_", ".", "-"} for character in failure_reason):
        raise HTTPException(status_code=400, detail="failure_reason must be a compact low-cardinality token")
    return failure_reason


_REPAIR_ACTION_ERROR = (
    "repair_action must be manual_review_before_requeue, "
    "prioritize_generated_spec_or_schema_repair, inspect_worker_runtime, "
    "or inspect_failed_request_summary"
)


def _visibility_timeout_seconds(value: object) -> int:
    if value is None:
        return 300
    if isinstance(value, bool) or not isinstance(value, int):
        raise HTTPException(status_code=400, detail="visibility_timeout_seconds must be an integer")
    if value < 1 or value > 3600:
        raise HTTPException(status_code=400, detail="visibility_timeout_seconds must be between 1 and 3600")
    return value


def _max_stalled_count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise HTTPException(status_code=400, detail="max_stalled_count must be an integer")
    if value < 1 or value > 100:
        raise HTTPException(status_code=400, detail="max_stalled_count must be between 1 and 100")
    return value


def _completion_status(value: object) -> str:
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail="completion_status must be completed or failed")
    status = value.strip()
    if status not in {"completed", "failed"}:
        raise HTTPException(status_code=400, detail="completion_status must be completed or failed")
    return status


def _optional_summary(value: object) -> dict[str, object] | None:
    return _optional_limited_object(value, field_name="completion_summary")


def _optional_limited_object(value: object, *, field_name: str) -> dict[str, object] | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise HTTPException(status_code=400, detail=f"{field_name} must be an object")
    if len(value) > 20:
        raise HTTPException(status_code=400, detail=f"{field_name} must contain 20 fields or fewer")
    return value


def _optional_review_note(value: object) -> str | None:
    if value in (None, ""):
        return None
    return _required_text(value, field_name="review_note", max_length=2000)


def _optional_status(value: object) -> str | None:
    if value in (None, ""):
        return None
    return _required_text(value, field_name="status")


def _optional_schedule_status(value: object) -> str | None:
    if value in (None, ""):
        return None
    return _required_text(value, field_name="schedule_status")


def _optional_deployment_status(value: object) -> str | None:
    if value in (None, ""):
        return None
    return _required_text(value, field_name="deployment_status")


def _optional_bool(value: object, *, field_name: str) -> bool:
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    raise HTTPException(status_code=400, detail=f"{field_name} must be a boolean")


def _optional_non_negative_int(value: object, *, field_name: str) -> int:
    if value is None or value == "":
        return 0
    if isinstance(value, bool) or not isinstance(value, int):
        raise HTTPException(status_code=400, detail=f"{field_name} must be a non-negative integer")
    if value < 0:
        raise HTTPException(status_code=400, detail=f"{field_name} must be >= 0")
    if value > 5:
        raise HTTPException(status_code=400, detail=f"{field_name} must be <= 5 to bound LLM cost")
    return value


def _normalize_samples(samples: list[object]) -> list[dict[str, object]]:
    if not samples:
        raise HTTPException(status_code=400, detail="samples must include at least one sample")
    normalized: list[dict[str, object]] = []
    for sample in samples:
        if not isinstance(sample, dict):
            raise HTTPException(status_code=400, detail="samples must contain objects")
        raw_url = sample.get("url")
        if raw_url is None:
            raise HTTPException(status_code=400, detail="samples must include non-empty url values")
        if not isinstance(raw_url, str):
            raise HTTPException(status_code=400, detail="samples must include string url values")
        url = raw_url.strip()
        if not url:
            raise HTTPException(status_code=400, detail="samples must include non-empty url values")
        normalized_sample = dict(sample)
        normalized_sample["url"] = url
        normalized.append(normalized_sample)
    return normalized


def _normalize_trial_urls(value: object) -> list[str] | None:
    if value is None:
        return None
    if not isinstance(value, list):
        raise HTTPException(status_code=400, detail="trial_urls must be a list")
    if not value:
        return None
    normalized: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise HTTPException(status_code=400, detail="trial_urls must contain strings")
        url = item.strip()
        if not url:
            raise HTTPException(status_code=400, detail="trial_urls must include non-empty URL values")
        normalized.append(url)
    return normalized


def _normalize_benchmark_urls(urls: list[object]) -> list[str | dict[str, object]]:
    normalized: list[str | dict[str, object]] = []
    for item in urls:
        if isinstance(item, dict):
            raw_url = item.get("url")
            if not isinstance(raw_url, str):
                raise HTTPException(status_code=400, detail="urls must contain string url values")
            url = raw_url.strip()
            if not url:
                continue
            normalized_item = dict(item)
            normalized_item["url"] = url
            normalized.append(normalized_item)
        else:
            if not isinstance(item, str):
                raise HTTPException(status_code=400, detail="urls must contain strings or objects with string url")
            url = item.strip()
            if url:
                normalized.append(url)
    if not normalized:
        raise HTTPException(status_code=400, detail="urls must include at least one non-empty URL")
    return normalized
