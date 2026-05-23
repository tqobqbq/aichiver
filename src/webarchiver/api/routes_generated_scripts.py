from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from webarchiver.ai.codex_config import CodexAIConfigError
from webarchiver.ai.providers.claude import LLMProviderError, LLMProviderOutputError
from webarchiver.api.deps import db_session
from webarchiver.api.runtime import (
    generated_script_benchmark_dataset_service,
    generated_script_file_service,
    generated_script_run_service,
    generated_script_workflow,
)

router = APIRouter(prefix="/api/generated-scripts", tags=["generated-scripts"])
file_service = generated_script_file_service
run_service = generated_script_run_service
benchmark_dataset_service = generated_script_benchmark_dataset_service
workflow = generated_script_workflow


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
def list_ai_call_usage_scorecard(limit: int = 20, db: Session = Depends(db_session)) -> dict[str, object]:
    return run_service.ai_call_usage_scorecard(db, limit=_bounded_limit(limit))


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
    visibility_timeout_seconds = _visibility_timeout_seconds(payload.get("visibility_timeout_seconds"))
    try:
        return run_service.claim_next_generated_crawler_automation_request(
            db,
            worker_id=worker_id,
            automation_kind=automation_kind,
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


def _required_text(value: object, *, field_name: str) -> str:
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail=f"{field_name} is required")
    text = value.strip()
    if not text:
        raise HTTPException(status_code=400, detail=f"{field_name} is required")
    if len(text) > 120:
        raise HTTPException(status_code=400, detail=f"{field_name} must be 120 characters or fewer")
    return text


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
