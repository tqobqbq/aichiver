from __future__ import annotations

import hashlib
import json
from collections import Counter
from datetime import datetime, timezone
from typing import Any

from pydantic import ValidationError
from sqlalchemy.orm import Session

from webarchiver.db.models import GeneratedScriptRun
from webarchiver.extract.schemas import ExtractionSchema


SECRET_LINEAGE_KEY_MARKERS = ("api_key", "secret", "token", "password")
GENERATED_SPEC_MANIFEST_SUMMARY_PROFILE = "airbyte-inspired-generated-spec-manifest-summary-v1"
BROWSER_TRACE_SUMMARY_PROFILE = "playwright-stagehand-inspired-browser-action-trace-summary-v1"
BROWSER_TRACE_READINESS_PROFILE = "playwright-stagehand-inspired-generated-browser-trace-readiness-profile-v1"
BROWSER_ESCALATION_SUMMARY_PROFILE = "stagehand-browser-use-inspired-browser-escalation-summary-v1"
BROWSER_ESCALATION_SCORECARD_PROFILE = "stagehand-browser-use-inspired-browser-escalation-profile-v1"
SAVED_INFORMATION_SUMMARY_PROFILE = "generated-crawler-saved-information-summary-v1"
SAVED_RECORD_IDENTITY_EVIDENCE_PROFILE = "airbyte-singer-inspired-saved-record-identity-v1"
VALIDATION_OUTCOME_SUMMARY_PROFILE = "great-expectations-guardrails-inspired-generated-validation-outcomes-v1"
VALIDATION_OUTCOME_SCORECARD_PROFILE = "whylogs-inspired-generated-validation-profile-v1"
SAVED_INFORMATION_SCORECARD_PROFILE = "unstructured-inspired-generated-saved-information-profile-v1"
GENERATED_USEFULNESS_PRESSURE_PROFILE = (
    "langextract-unstructured-inspired-generated-usefulness-pressure-profile-v1"
)
STRUCTURED_METADATA_SUMMARY_PROFILE = "extruct-inspired-generated-structured-metadata-summary-v1"
STRUCTURED_METADATA_SCORECARD_PROFILE = "extruct-inspired-generated-structured-metadata-profile-v1"
NEAR_DUPLICATE_STORAGE_SKIP_ADVISORY_PROFILE = "simhash-inspired-generated-near-duplicate-storage-skip-advisory-v1"
RUNTIME_FAILURE_SUMMARY_PROFILE = "generated-crawler-runtime-failure-summary-v1"
PIPELINE_LINEAGE_SUMMARY_PROFILE = "openlineage-beam-inspired-generated-run-lineage-v1"
SELECTOR_RELOCATION_SUMMARY_PROFILE = "scrapling-inspired-selector-relocation-summary-v1"
SELECTOR_DRIFT_SCORECARD_PROFILE = "scrapling-inspired-generated-selector-drift-scorecard-v1"
SELECTOR_ROBUSTNESS_SCORECARD_PROFILE = "robula-scrapling-inspired-generated-selector-robustness-profile-v1"
REPAIR_READINESS_SCORECARD_PROFILE = "guardrails-instructor-inspired-generated-repair-readiness-profile-v1"
REPAIR_ATTEMPT_SUMMARY_PROFILE = "guardrails-instructor-inspired-generated-repair-attempt-summary-v1"
GENERATED_REPAIR_PLAN_PROFILE = "guardrails-instructor-inspired-generated-repair-plan-v1"
GENERATED_LEARNING_BACKLOG_PROFILE = "evidently-guardrails-inspired-generated-learning-backlog-profile-v1"
GENERATED_LEARNING_EXPORT_CAPACITY_PLAN_PROFILE = (
    "label-studio-mlflow-delta-inspired-generated-learning-export-capacity-plan-v1"
)
GENERATED_LEARNING_EXPORT_READINESS_PROFILE = (
    "label-studio-mlflow-delta-inspired-generated-learning-export-readiness-profile-v1"
)
GENERATED_LEARNING_SAMPLE_MANIFEST_PROFILE = (
    "label-studio-mlflow-delta-inspired-generated-learning-sample-manifest-profile-v1"
)
GENERATED_LEARNING_SAMPLE_LABEL_RECORD_PROFILE = (
    "label-studio-mlflow-delta-inspired-generated-learning-sample-label-record-v1"
)
GENERATED_LEARNING_SAMPLE_LABEL_PROFILE = (
    "label-studio-mlflow-delta-inspired-generated-learning-sample-label-profile-v1"
)
GENERATED_LEARNING_HOLDOUT_LABEL_READINESS_PROFILE = (
    "label-studio-mlflow-inspired-generated-learning-holdout-label-readiness-profile-v1"
)
GENERATED_LEARNING_LABEL_STUDIO_TASK_EXPORT_PROFILE = (
    "label-studio-inspired-generated-learning-task-export-profile-v1"
)
GENERATED_LEARNING_HOLDOUT_DATASET_PACKAGE_PROFILE = (
    "mlflow-delta-inspired-generated-learning-holdout-dataset-package-profile-v1"
)
GENERATED_LEARNING_SNAPSHOT_MANIFEST_RECORD_PROFILE = (
    "delta-openlineage-inspired-generated-learning-snapshot-manifest-record-v1"
)
GENERATED_LEARNING_SNAPSHOT_MANIFEST_PROFILE = (
    "delta-openlineage-inspired-generated-learning-snapshot-manifest-profile-v1"
)
GENERATED_LEARNING_SNAPSHOT_EXPORT_WORK_ITEM_ENQUEUE_PROFILE = (
    "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-enqueue-v1"
)
GENERATED_LEARNING_SNAPSHOT_EXPORT_WORK_ITEM_PROFILE = (
    "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-profile-v1"
)
GENERATED_LEARNING_SNAPSHOT_EXPORT_WORK_ITEM_CLAIM_NEXT_PROFILE = (
    "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-claim-next-v1"
)
GENERATED_LEARNING_SNAPSHOT_EXPORT_WORK_ITEM_HEARTBEAT_PROFILE = (
    "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-heartbeat-v1"
)
GENERATED_LEARNING_SNAPSHOT_EXPORT_WORK_ITEM_COMPLETION_PROFILE = (
    "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-completion-v1"
)
GENERATED_LEARNING_SNAPSHOT_EXPORT_WORK_ITEM_RECLAIM_PROFILE = (
    "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-expired-claim-reclaim-v1"
)
GENERATED_LEARNING_SNAPSHOT_EXPORT_RESULT_RECORD_PROFILE = (
    "delta-openlineage-inspired-generated-learning-snapshot-export-result-record-v1"
)
GENERATED_LEARNING_SNAPSHOT_EXPORT_WORK_ITEM_PROCESS_CLAIMED_PROFILE = (
    "delta-openlineage-inspired-generated-learning-snapshot-export-work-item-process-claimed-v1"
)
GENERATED_LEARNING_SNAPSHOT_EXPORT_RESULT_PROFILE = (
    "delta-openlineage-inspired-generated-learning-snapshot-export-result-profile-v1"
)
GENERATED_LEARNING_SNAPSHOT_EXPORT_WORKER_TICK_PROFILE = (
    "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-worker-tick-v1"
)
GENERATED_LEARNING_SNAPSHOT_EXPORT_ARTIFACT_FIXITY_PROFILE = (
    "delta-openlineage-inspired-generated-learning-snapshot-export-artifact-fixity-profile-v1"
)
GENERATED_LEARNING_SNAPSHOT_MANIFEST_PLAN_PROFILE = (
    "delta-openlineage-inspired-generated-learning-snapshot-manifest-plan-v1"
)
GENERATED_SAVED_FIELD_COVERAGE_PLAN_PROFILE = (
    "singer-great-expectations-inspired-generated-saved-field-coverage-plan-v1"
)
GENERATED_CONTENT_NEAR_DUPLICATE_INDEX_PLAN_PROFILE = (
    "datasketch-text-dedup-inspired-generated-content-near-duplicate-index-plan-v1"
)
GENERATED_CONTENT_NEAR_DUPLICATE_INDEX_FEED_READINESS_PROFILE = (
    "datatrove-text-dedup-inspired-generated-content-near-duplicate-index-feed-readiness-profile-v1"
)
GENERATED_SAVED_INFORMATION_YIELD_PLAN_PROFILE = (
    "extruct-trafilatura-inspired-generated-saved-information-yield-plan-v1"
)
GENERATED_EXTRACTION_SCHEMA_MIGRATION_PLAN_PROFILE = (
    "airbyte-singer-inspired-generated-extraction-schema-migration-plan-v1"
)
GENERATED_ACCURACY_IMPROVEMENT_TRACKING_PLAN_PROFILE = (
    "webarena-great-expectations-inspired-generated-accuracy-improvement-tracking-plan-v1"
)
GENERATED_PROVENANCE_AUDIT_LEDGER_PLAN_PROFILE = (
    "openlineage-archivematica-inspired-generated-provenance-audit-ledger-plan-v1"
)
GENERATED_USER_TOPIC_INTENT_LEDGER_PLAN_PROFILE = (
    "hyphe-label-studio-inspired-generated-user-topic-intent-ledger-plan-v1"
)
GENERATED_SPEC_COMPILATION_READINESS_PLAN_PROFILE = (
    "airbyte-stagehand-firecrawl-inspired-generated-spec-compilation-readiness-plan-v1"
)
GENERATED_RECURRING_SCHEDULE_CAPACITY_PLAN_PROFILE = (
    "dagster-temporal-inspired-generated-recurring-schedule-capacity-plan-v1"
)
GENERATED_MONITORING_CHANGE_EVIDENCE_PLAN_PROFILE = (
    "evidently-whylogs-inspired-generated-monitoring-change-evidence-plan-v1"
)
GENERATED_MONITORING_CHANGE_EVIDENCE_PROFILE = (
    "changedetection-urlwatch-inspired-generated-monitoring-change-evidence-profile-v1"
)
AI_CALL_USAGE_SCORECARD_PROFILE = "openai-responses-generated-ai-call-usage-scorecard-v1"
PROMPT_MODEL_EVALUATION_SCORECARD_PROFILE = (
    "mlflow-evidently-inspired-generated-prompt-model-evaluation-scorecard-v1"
)
PROMPT_MODEL_ROLLBACK_ADVISORY_PROFILE = (
    "mlflow-evidently-inspired-generated-prompt-model-rollback-advisory-preview-v1"
)
PROMPT_MODEL_ROLLOUT_DECISION_RECORD_PROFILE = (
    "mlflow-evidently-inspired-generated-prompt-model-rollout-decision-record-v1"
)
PROMPT_MODEL_ROLLOUT_DECISION_PROFILE = (
    "mlflow-evidently-inspired-generated-prompt-model-rollout-decision-profile-v1"
)
PROMPT_MODEL_OFFLINE_REPLAY_WORK_ITEM_ENQUEUE_PROFILE = (
    "mlflow-evidently-inspired-generated-prompt-model-offline-replay-work-item-enqueue-v1"
)
PROMPT_MODEL_OFFLINE_REPLAY_WORK_ITEM_PROFILE = (
    "mlflow-evidently-inspired-generated-prompt-model-offline-replay-work-item-profile-v1"
)
PROMPT_MODEL_OFFLINE_REPLAY_WORK_ITEM_CLAIM_NEXT_PROFILE = (
    "temporal-sqs-inspired-generated-prompt-model-offline-replay-work-item-claim-next-v1"
)
PROMPT_MODEL_OFFLINE_REPLAY_WORK_ITEM_HEARTBEAT_PROFILE = (
    "temporal-sqs-inspired-generated-prompt-model-offline-replay-work-item-heartbeat-v1"
)
PROMPT_MODEL_OFFLINE_REPLAY_WORK_ITEM_COMPLETION_PROFILE = (
    "temporal-sqs-inspired-generated-prompt-model-offline-replay-work-item-completion-v1"
)
PROMPT_MODEL_OFFLINE_REPLAY_WORK_ITEM_RECLAIM_PROFILE = (
    "temporal-sqs-inspired-generated-prompt-model-offline-replay-work-item-expired-claim-reclaim-v1"
)
PROMPT_MODEL_OFFLINE_REPLAY_RESULT_RECORD_PROFILE = (
    "mlflow-evidently-inspired-generated-prompt-model-offline-replay-result-record-v1"
)
PROMPT_MODEL_OFFLINE_REPLAY_WORK_ITEM_PROCESS_CLAIMED_PROFILE = (
    "mlflow-evidently-inspired-generated-prompt-model-offline-replay-work-item-process-claimed-v1"
)
PROMPT_MODEL_OFFLINE_REPLAY_WORKER_TICK_PROFILE = (
    "temporal-sqs-inspired-generated-prompt-model-offline-replay-worker-tick-v1"
)
PROMPT_MODEL_OFFLINE_REPLAY_RESULT_PROFILE = (
    "mlflow-evidently-inspired-generated-prompt-model-offline-replay-result-profile-v1"
)
PROMPT_MODEL_OFFLINE_REPLAY_ROLLOUT_GATE_PROFILE = (
    "mlflow-evidently-inspired-generated-prompt-model-offline-replay-rollout-gate-profile-v1"
)
PROMPT_MODEL_OFFLINE_REPLAY_ROLLOUT_DECISION_CONTROLLER_PROFILE = (
    "mlflow-evidently-inspired-generated-prompt-model-offline-replay-rollout-decision-controller-v1"
)
PROMPT_MODEL_OFFLINE_REPLAY_EXECUTION_PLAN_PROFILE = (
    "mlflow-delta-inspired-generated-prompt-model-offline-replay-execution-plan-profile-v1"
)
GENERATED_RECURRING_SCHEDULE_READINESS_PROFILE = (
    "dagster-kubernetes-cronjob-inspired-generated-recurring-schedule-readiness-profile-v1"
)
GENERATED_USEFULNESS_PRESSURE_SIGNAL_WEIGHTS = {
    "field_grounding_gap": 2.5,
    "template_noise_pressure": 2.0,
    "saved_information_gap": 1.0,
    "near_duplicate_pressure": 1.0,
    "low_useful_text_diversity": 1.0,
}
SAVED_RECORD_IDENTITY_DIGEST_LIMIT = 5
NEAR_DUPLICATE_STORAGE_SKIP_HAMMING_THRESHOLD = 8
NEAR_DUPLICATE_STORAGE_SKIP_PAIR_LIMIT = 10
AI_CALL_USAGE_TOP_TOKEN_CALL_LIMIT = 10
BENCHMARK_QUALITY_FAILED_PREVIEW_LIMIT = 5
SCORECARD_PROFILE_ITEM_LIMIT = 10


def record_generated_script_run(
    db: Session,
    *,
    script_id: int,
    samples: list[dict],
    sample_summaries: list[dict] | None = None,
    profile: dict,
    generation: dict,
    evaluation: dict,
    registration: dict,
    provider: str,
    pipeline_stage: str,
    acceptance: dict | None,
    lineage: dict,
) -> GeneratedScriptRun:
    public_lineage = _public_lineage(lineage)
    created_at = datetime.now(timezone.utc)
    run_id = _ephemeral_generated_run_id(script_id=script_id, generation=generation, created_at=created_at)
    run = GeneratedScriptRun(
        id=run_id,
        script_id=script_id,
        provider=provider,
        pipeline_stage=pipeline_stage,
        status=str(generation.get("status") or "generated"),
        model=_optional_str(public_lineage.get("model")),
        provider_id=_optional_str(public_lineage.get("provider_id")),
        provider_name=_optional_str(public_lineage.get("provider_name")),
        base_url=_optional_str(public_lineage.get("base_url")),
        wire_api=_optional_str(public_lineage.get("wire_api")),
        acceptance_status=_optional_str((acceptance or {}).get("status")),
        acceptance_reason=_optional_str((acceptance or {}).get("reason")),
        samples_json=samples,
        sample_summaries_json=sample_summaries,
        profile_json=profile,
        generation_json=generation,
        evaluation_json=evaluation,
        registration_json=registration,
        lineage_json=public_lineage,
        created_at=created_at,
    )
    add = getattr(db, "add", None)
    if callable(add):
        add(run)
        flush = getattr(db, "flush", None)
        if callable(flush):
            flush()
    return run


def _prompt_payload(payload: object) -> dict | None:
    if not isinstance(payload, dict):
        return None
    prompt = payload.get("prompt")
    if isinstance(prompt, dict):
        return prompt
    if payload.get("prompt_key") or payload.get("prompt_version") or payload.get("instructions"):
        return payload
    return None


def _ephemeral_generated_run_id(*, script_id: int, generation: dict, created_at: datetime) -> int:
    raw = json.dumps(
        {
            "script_id": script_id,
            "script_name": generation.get("script_name") if isinstance(generation, dict) else None,
            "created_at": created_at.isoformat(),
        },
        sort_keys=True,
        default=str,
    )
    return int(hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12], 16)


def serialize_generated_script_run(
    run: GeneratedScriptRun,
    *,
    benchmarks: list[object] | None = None,
    prompts: list[object] | None = None,
) -> dict[str, object]:
    site_structure_summary = _serialize_site_structure_summary(getattr(run, "samples_json", None))
    benchmark_score_summary = _serialize_benchmark_score_summary(
        run.evaluation_json if isinstance(run.evaluation_json, dict) else {}
    )
    functional_correctness_summary = _serialize_functional_correctness_summary(
        run.evaluation_json if isinstance(run.evaluation_json, dict) else {}
    )
    benchmark_quality_summary = _serialize_benchmark_quality_summary(
        run.evaluation_json if isinstance(run.evaluation_json, dict) else {}
    )
    validation_outcome_summary = _serialize_validation_outcome_summary(
        run.evaluation_json if isinstance(run.evaluation_json, dict) else {}
    )
    runtime_failure_summary = _serialize_runtime_failure_summary(
        run.evaluation_json if isinstance(run.evaluation_json, dict) else {}
    )
    platform_storage_summary = _serialize_platform_storage_summary(
        samples=getattr(run, "samples_json", None),
        sample_summaries=getattr(run, "sample_summaries_json", None),
        profile=run.profile_json if isinstance(run.profile_json, dict) else {},
        generation=run.generation_json if isinstance(run.generation_json, dict) else {},
        evaluation=run.evaluation_json if isinstance(run.evaluation_json, dict) else {},
        lineage=run.lineage_json if isinstance(run.lineage_json, dict) else {},
    )
    generated_spec_manifest_summary = _serialize_generated_spec_manifest_summary(
        run.generation_json if isinstance(run.generation_json, dict) else {}
    )
    browser_trace_summary = _serialize_browser_trace_summary(
        run.evaluation_json if isinstance(run.evaluation_json, dict) else {}
    )
    saved_information_summary = _serialize_saved_information_summary(
        run.evaluation_json if isinstance(run.evaluation_json, dict) else {}
    )
    structured_metadata_summary = _serialize_structured_metadata_summary(
        run.evaluation_json if isinstance(run.evaluation_json, dict) else {}
    )
    schema_validation_field_summary = _serialize_schema_validation_field_summary(
        run.evaluation_json if isinstance(run.evaluation_json, dict) else {}
    )
    repair_attempt_summary = _serialize_repair_attempt_summary(
        generation=run.generation_json if isinstance(run.generation_json, dict) else {},
        evaluation=run.evaluation_json if isinstance(run.evaluation_json, dict) else {},
    )
    browser_escalation_summary = _serialize_browser_escalation_summary(
        run.evaluation_json if isinstance(run.evaluation_json, dict) else {}
    )
    selector_relocation_summary = _serialize_selector_relocation_summary(
        run.evaluation_json if isinstance(run.evaluation_json, dict) else {}
    )
    selector_artifact_summary = _serialize_selector_artifact_summary(
        run.generation_json if isinstance(run.generation_json, dict) else {}
    )
    evaluation_payload = _sanitize_evaluation_browser_escalation_summary(run.evaluation_json)
    benchmark_evidence = (
        [_serialize_generated_script_run_benchmark(row) for row in benchmarks]
        if benchmarks is not None
        else _generated_script_run_benchmark_evidence(run)
    )
    prompt_evidence = (
        [_serialize_generated_script_run_prompt(row) for row in prompts]
        if prompts is not None
        else _generated_script_run_prompt_evidence(run)
    )
    payload = {
        "id": run.id,
        "script_id": run.script_id,
        "provider": run.provider,
        "pipeline_stage": run.pipeline_stage,
        "status": run.status,
        "model": run.model,
        "provider_id": run.provider_id,
        "provider_name": run.provider_name,
        "base_url": run.base_url,
        "wire_api": run.wire_api,
        "acceptance": {
            "status": run.acceptance_status,
            "reason": run.acceptance_reason,
        },
        "samples": run.samples_json,
        "profile": run.profile_json,
        "generation": run.generation_json,
        "evaluation": evaluation_payload,
        "registration": run.registration_json,
        "lineage": run.lineage_json,
        "benchmarks": benchmark_evidence,
        "prompts": prompt_evidence,
        "created_at": run.created_at.isoformat() if run.created_at else None,
    }
    if site_structure_summary is not None:
        payload["site_structure_summary"] = site_structure_summary
    if benchmark_score_summary is not None:
        payload["benchmark_score_summary"] = benchmark_score_summary
    if functional_correctness_summary is not None:
        payload["functional_correctness_summary"] = functional_correctness_summary
    if benchmark_quality_summary is not None:
        payload["benchmark_quality_summary"] = benchmark_quality_summary
    if validation_outcome_summary is not None:
        payload["validation_outcome_summary"] = validation_outcome_summary
    if runtime_failure_summary is not None:
        payload["runtime_failure_summary"] = runtime_failure_summary
    if platform_storage_summary is not None:
        payload["platform_storage_summary"] = platform_storage_summary
    pipeline_lineage_summary = _serialize_pipeline_lineage_summary(run)
    if pipeline_lineage_summary is not None:
        payload["pipeline_lineage_summary"] = pipeline_lineage_summary
    if generated_spec_manifest_summary is not None:
        payload["generated_spec_manifest_summary"] = generated_spec_manifest_summary
    if browser_trace_summary is not None:
        payload["browser_trace_summary"] = browser_trace_summary
    if saved_information_summary is not None:
        payload["saved_information_summary"] = saved_information_summary
    if structured_metadata_summary is not None:
        payload["structured_metadata_summary"] = structured_metadata_summary
    if schema_validation_field_summary is not None:
        payload["schema_validation_field_summary"] = schema_validation_field_summary
    if repair_attempt_summary is not None:
        payload["repair_attempt_summary"] = repair_attempt_summary
    if browser_escalation_summary is not None:
        payload["browser_escalation_summary"] = browser_escalation_summary
    if selector_relocation_summary is not None:
        payload["selector_relocation_summary"] = selector_relocation_summary
    if selector_artifact_summary is not None:
        payload["selector_artifact_summary"] = selector_artifact_summary
    sample_summaries = getattr(run, "sample_summaries_json", None)
    if sample_summaries is not None:
        payload["sample_summaries"] = sample_summaries
    return payload


def _generated_script_run_benchmark_evidence(run: GeneratedScriptRun) -> list[dict[str, object]]:
    evaluation = run.evaluation_json if isinstance(run.evaluation_json, dict) else {}
    trial_results = evaluation.get("trial_results")
    if not isinstance(trial_results, list):
        return []
    rows: list[dict[str, object]] = []
    for index, item in enumerate(trial_results):
        if not isinstance(item, dict):
            continue
        result_payload = item.get("result") if isinstance(item.get("result"), dict) else item
        raw_error_kind = item.get("error_kind") or (
            result_payload.get("error_kind") if isinstance(result_payload, dict) else None
        )
        rows.append(
            {
                "id": None,
                "run_id": getattr(run, "id", None),
                "trial_index": index,
                "url": _optional_str(item.get("url")),
                "success": bool(item.get("success")),
                "capture_kind": _optional_str(item.get("capture_kind") or result_payload.get("capture_kind")),
                "capture_id": _int_summary_value(item.get("capture_id") or result_payload.get("capture_id")),
                "error_kind": _runtime_failure_error_kind(raw_error_kind),
                "error": _optional_str(item.get("error") or result_payload.get("error")),
                "result": result_payload if isinstance(result_payload, dict) else item,
                "created_at": None,
            }
        )
    return rows


def _generated_script_run_prompt_evidence(run: GeneratedScriptRun) -> list[dict[str, object]]:
    seen: set[tuple[str | None, str | None, str | None]] = set()
    rows: list[dict[str, object]] = []
    payloads = (
        run.profile_json if isinstance(run.profile_json, dict) else {},
        run.generation_json if isinstance(run.generation_json, dict) else {},
        run.evaluation_json if isinstance(run.evaluation_json, dict) else {},
        run.registration_json if isinstance(run.registration_json, dict) else {},
    )
    for payload in payloads:
        _append_generated_script_run_prompt_evidence(rows, run=run, prompt=_prompt_payload(payload), seen=seen)
    sample_summaries = getattr(run, "sample_summaries_json", None)
    if isinstance(sample_summaries, list):
        for summary in sample_summaries:
            if isinstance(summary, dict):
                _append_generated_script_run_prompt_evidence(rows, run=run, prompt=_prompt_payload(summary), seen=seen)
    return rows


def _append_generated_script_run_prompt_evidence(
    rows: list[dict[str, object]],
    *,
    run: GeneratedScriptRun,
    prompt: dict | None,
    seen: set[tuple[str | None, str | None, str | None]],
) -> None:
    if not isinstance(prompt, dict):
        return
    prompt_key = _optional_str(prompt.get("key") or prompt.get("prompt_key"))
    prompt_version = _optional_str(prompt.get("version") or prompt.get("prompt_version"))
    stage = _optional_str(prompt.get("stage"))
    dedupe_key = (prompt_key, prompt_version, stage)
    if dedupe_key in seen:
        return
    seen.add(dedupe_key)
    rows.append(
        {
            "id": None,
            "run_id": getattr(run, "id", None),
            "stage": stage,
            "prompt_key": prompt_key,
            "prompt_version": prompt_version,
            "schema_name": _optional_str(prompt.get("schema_name")),
            "instructions": _optional_str(prompt.get("instructions")),
            "response_schema": prompt.get("response_schema") if isinstance(prompt.get("response_schema"), dict) else None,
            "created_at": None,
        }
    )


def _serialize_generated_script_run_benchmark(row: object) -> dict[str, object]:
    created_at = getattr(row, "created_at", None)
    return {
        "id": getattr(row, "id", None),
        "run_id": getattr(row, "run_id", None),
        "trial_index": getattr(row, "trial_index", None),
        "url": getattr(row, "url", None),
        "success": getattr(row, "success", None),
        "capture_kind": getattr(row, "capture_kind", None),
        "capture_id": getattr(row, "capture_id", None),
        "error_kind": getattr(row, "error_kind", None),
        "error": getattr(row, "error", None),
        "result": getattr(row, "result_json", None),
        "created_at": created_at.isoformat() if isinstance(created_at, datetime) else None,
    }


def _serialize_generated_script_run_prompt(row: object) -> dict[str, object]:
    created_at = getattr(row, "created_at", None)
    return {
        "id": getattr(row, "id", None),
        "run_id": getattr(row, "run_id", None),
        "stage": getattr(row, "stage", None),
        "prompt_key": getattr(row, "prompt_key", None),
        "prompt_version": getattr(row, "prompt_version", None),
        "schema_name": getattr(row, "schema_name", None),
        "instructions": getattr(row, "instructions", None),
        "response_schema": getattr(row, "response_schema_json", None),
        "created_at": created_at.isoformat() if isinstance(created_at, datetime) else None,
    }


def serialize_generated_script_run_summary(run: GeneratedScriptRun) -> dict[str, object]:
    generation = run.generation_json if isinstance(run.generation_json, dict) else {}
    evaluation = run.evaluation_json if isinstance(run.evaluation_json, dict) else {}
    raw_profile = getattr(run, "profile_json", None)
    raw_lineage = getattr(run, "lineage_json", None)
    profile = raw_profile if isinstance(raw_profile, dict) else {}
    lineage = raw_lineage if isinstance(raw_lineage, dict) else {}
    field_quality_summary = _serialize_field_quality_summary(generation)
    browser_action_summary = _serialize_browser_action_summary(generation)
    selector_artifact_summary = _serialize_selector_artifact_summary(generation)
    payload = {
        "id": run.id,
        "script_id": run.script_id,
        "provider": run.provider,
        "pipeline_stage": run.pipeline_stage,
        "status": run.status,
        "model": run.model,
        "provider_id": run.provider_id,
        "provider_name": run.provider_name,
        "wire_api": run.wire_api,
        "acceptance": {
            "status": run.acceptance_status,
            "reason": run.acceptance_reason,
        },
        "script_name": generation.get("script_name"),
        "script_path": generation.get("script_path"),
        "extraction_schema_summary": _serialize_extraction_schema_summary(generation),
        "save_policy_summary": _serialize_save_policy_summary(generation),
        "created_at": run.created_at.isoformat() if run.created_at else None,
    }
    if field_quality_summary is not None:
        payload["field_quality_summary"] = field_quality_summary
    if browser_action_summary is not None:
        payload["browser_action_summary"] = browser_action_summary
    if selector_artifact_summary is not None:
        payload["selector_artifact_summary"] = selector_artifact_summary
    site_structure_summary = _serialize_site_structure_summary(getattr(run, "samples_json", None))
    if site_structure_summary is not None:
        payload["site_structure_summary"] = site_structure_summary
    benchmark_score_summary = _serialize_benchmark_score_summary(evaluation)
    if benchmark_score_summary is not None:
        payload["benchmark_score_summary"] = benchmark_score_summary
    functional_correctness_summary = _serialize_functional_correctness_summary(evaluation)
    if functional_correctness_summary is not None:
        payload["functional_correctness_summary"] = functional_correctness_summary
    benchmark_quality_summary = _serialize_benchmark_quality_summary(evaluation)
    if benchmark_quality_summary is not None:
        payload["benchmark_quality_summary"] = benchmark_quality_summary
    validation_outcome_summary = _serialize_validation_outcome_summary(evaluation)
    if validation_outcome_summary is not None:
        payload["validation_outcome_summary"] = validation_outcome_summary
    runtime_failure_summary = _serialize_runtime_failure_summary(evaluation)
    if runtime_failure_summary is not None:
        payload["runtime_failure_summary"] = runtime_failure_summary
    platform_storage_summary = _serialize_platform_storage_summary(
        samples=getattr(run, "samples_json", None),
        sample_summaries=getattr(run, "sample_summaries_json", None),
        profile=profile,
        generation=generation,
        evaluation=evaluation,
        lineage=lineage,
    )
    if platform_storage_summary is not None:
        payload["platform_storage_summary"] = platform_storage_summary
    pipeline_lineage_summary = _serialize_pipeline_lineage_summary(run)
    if pipeline_lineage_summary is not None:
        payload["pipeline_lineage_summary"] = pipeline_lineage_summary
    generated_spec_manifest_summary = _serialize_generated_spec_manifest_summary(generation)
    if generated_spec_manifest_summary is not None:
        payload["generated_spec_manifest_summary"] = generated_spec_manifest_summary
    browser_trace_summary = _serialize_browser_trace_summary(evaluation)
    if browser_trace_summary is not None:
        payload["browser_trace_summary"] = browser_trace_summary
    saved_information_summary = _serialize_saved_information_summary(evaluation)
    if saved_information_summary is not None:
        payload["saved_information_summary"] = saved_information_summary
    structured_metadata_summary = _serialize_structured_metadata_summary(evaluation)
    if structured_metadata_summary is not None:
        payload["structured_metadata_summary"] = structured_metadata_summary
    schema_validation_field_summary = _serialize_schema_validation_field_summary(evaluation)
    if schema_validation_field_summary is not None:
        payload["schema_validation_field_summary"] = schema_validation_field_summary
    repair_attempt_summary = _serialize_repair_attempt_summary(generation=generation, evaluation=evaluation)
    if repair_attempt_summary is not None:
        payload["repair_attempt_summary"] = repair_attempt_summary
    browser_escalation_summary = _serialize_browser_escalation_summary(evaluation)
    if browser_escalation_summary is not None:
        payload["browser_escalation_summary"] = browser_escalation_summary
    selector_relocation_summary = _serialize_selector_relocation_summary(evaluation)
    if selector_relocation_summary is not None:
        payload["selector_relocation_summary"] = selector_relocation_summary
    return payload


class GeneratedScriptRunService:
    def list_generated_script_runs(self, db: Session, *, limit: int = 20) -> dict[str, object]:
        rows, truncated = self._recent_runs(db, limit=limit)
        return {
            "runs_limit": limit,
            "runs_count": len(rows),
            "runs_truncated": truncated,
            "runs": [serialize_generated_script_run_summary(row) for row in rows],
        }




    def _recent_runs(self, db: Session, *, limit: int) -> tuple[list[GeneratedScriptRun], bool]:
        try:
            query = db.query(GeneratedScriptRun)
            ordered = query.order_by()
            sampled_rows = ordered.limit(limit + 1).all()
            return sampled_rows[:limit], len(sampled_rows) > limit
        except Exception:
            pass
        return [], False


    def get_generated_script_run(self, db: Session, run_id: int) -> dict[str, object] | None:
        row = db.query(GeneratedScriptRun).filter(GeneratedScriptRun.id == run_id).one_or_none()
        if row is None:
            return None
        return serialize_generated_script_run(row)


def _public_lineage(lineage: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in lineage.items()
        if not any(marker in key.lower() for marker in SECRET_LINEAGE_KEY_MARKERS)
    }


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _runtime_failure_error_kind(value: object) -> str:
    if not isinstance(value, str):
        return "trial_failed"
    text = value.strip()
    if not text:
        return "trial_failed"
    if len(text) > 80:
        return "runtime_error"
    if any(marker in text.lower() for marker in ("://", "\n", "\r", "\t", " ")):
        return "runtime_error"
    if not all(character.isalnum() or character in {"_", ".", "-"} for character in text):
        return "runtime_error"
    return text


def _serialize_generated_spec_manifest_summary(generation: dict[str, object]) -> dict[str, object] | None:
    generated_spec = generation.get("generated_spec")
    review_summary = generation.get("generated_spec_review_summary")
    comparable_spec = generation.get("generated_spec_comparable")
    if not isinstance(generated_spec, dict) and not isinstance(review_summary, dict) and not isinstance(comparable_spec, dict):
        return None
    review = review_summary if isinstance(review_summary, dict) else {}
    summary: dict[str, object] = {
        "profile": GENERATED_SPEC_MANIFEST_SUMMARY_PROFILE,
        "source": "generation_json.generated_spec",
        "comparable_spec_available": isinstance(comparable_spec, dict),
        "review_summary_available": isinstance(review_summary, dict),
    }
    spec_version = _first_optional_str(
        review.get("spec_version"),
        generated_spec.get("spec_version") if isinstance(generated_spec, dict) else None,
        comparable_spec.get("spec_version") if isinstance(comparable_spec, dict) else None,
    )
    if spec_version is not None:
        summary["spec_version"] = spec_version
    manifest_hash = _stable_generated_spec_hash(comparable_spec)
    if manifest_hash is not None:
        summary["manifest_hash"] = manifest_hash
    for field in ("site", "record_type", "route_count", "route_matcher_styles", "capability_status"):
        if field in review:
            summary[field] = review[field]
    for field in ("record_identity", "workflow_graph"):
        value = review.get(field)
        if isinstance(value, dict):
            summary[field] = value
    domains = review.get("domains")
    if isinstance(domains, list):
        summary["domains"] = domains
    return summary


def _serialize_repair_attempt_summary(
    *,
    generation: dict[str, object],
    evaluation: dict[str, object],
) -> dict[str, object] | None:
    generated_spec_summary = generation.get("generated_spec_repair_summary")
    evaluation_summary = evaluation.get("evaluation_repair_summary")

    generation_repair_attempt_count = _repair_summary_attempt_count(generated_spec_summary)
    evaluation_repair_attempt_count = _repair_summary_attempt_count(evaluation_summary)
    evaluation_repair_cycle_count = (
        _int_summary_value(evaluation_summary.get("repair_cycle_count"))
        if isinstance(evaluation_summary, dict)
        else 0
    ) or 0
    total_repair_attempt_count = generation_repair_attempt_count + evaluation_repair_attempt_count
    if total_repair_attempt_count <= 0 and evaluation_repair_cycle_count <= 0:
        return None

    source_counts: dict[str, int] = {}
    _add_repair_source_count(
        source_counts,
        generated_spec_summary,
        default_source="generated_spec_validation",
        count=generation_repair_attempt_count,
    )
    _add_repair_source_count(
        source_counts,
        evaluation_summary,
        default_source="evaluation_feedback",
        count=evaluation_repair_attempt_count,
    )

    return {
        "profile": REPAIR_ATTEMPT_SUMMARY_PROFILE,
        "source": "generation_json.generated_spec_repair_summary_and_evaluation_json.evaluation_repair_summary",
        "generation_repair_attempt_count": generation_repair_attempt_count,
        "evaluation_repair_attempt_count": evaluation_repair_attempt_count,
        "evaluation_repair_cycle_count": evaluation_repair_cycle_count,
        "total_repair_attempt_count": total_repair_attempt_count,
        "repair_attempt_sources": sorted(source_counts),
        "repair_attempt_source_counts": dict(sorted(source_counts.items())),
        "limitations": [
            "compact_summary_only",
            "not_raw_validation_errors",
            "not_raw_evaluation_feedback",
            "not_raw_urls",
            "not_raw_field_values",
            "not_raw_prompt_or_completion",
        ],
    }


def _repair_summary_attempt_count(summary: object) -> int:
    if not isinstance(summary, dict):
        return 0
    count = _int_summary_value(summary.get("repair_attempt_count"))
    if count is not None:
        return count
    count = _int_summary_value(summary.get("repair_attempts_used"))
    if count is not None:
        return count
    return 0


def _add_repair_source_count(
    counter: dict[str, int],
    summary: object,
    *,
    default_source: str,
    count: int,
) -> None:
    if count <= 0:
        return
    source = default_source
    if isinstance(summary, dict):
        source = _optional_str(summary.get("source")) or default_source
    counter[source] = counter.get(source, 0) + count


def _serialize_browser_escalation_summary(evaluation: dict[str, object]) -> dict[str, object] | None:
    summary = evaluation.get("browser_escalation_summary")
    if not isinstance(summary, dict):
        return None
    current_runtime_mode = _optional_str(summary.get("current_runtime_mode"))
    recommended_runtime_mode = _optional_str(summary.get("recommended_runtime_mode"))
    trigger = _optional_str(summary.get("trigger"))
    reasons = _safe_browser_escalation_reasons(summary.get("reasons"))
    if current_runtime_mode is None and recommended_runtime_mode is None and trigger is None and not reasons:
        return None
    return {
        "profile": BROWSER_ESCALATION_SUMMARY_PROFILE,
        "source": "evaluation_json.browser_escalation_summary",
        "current_runtime_mode": current_runtime_mode,
        "recommended_runtime_mode": recommended_runtime_mode,
        "trigger": trigger,
        "reason_count": len(reasons),
        "reasons": reasons,
        "limitations": [
            "compact_summary_only",
            "advisory_only",
            "not_automatic_trial_rerun",
            "not_runtime_browser_capability_grant",
            "not_raw_validation_store",
        ],
    }


def _sanitize_evaluation_browser_escalation_summary(evaluation: object) -> object:
    if not isinstance(evaluation, dict) or "browser_escalation_summary" not in evaluation:
        return evaluation
    sanitized = _serialize_browser_escalation_summary(evaluation)
    payload = dict(evaluation)
    if sanitized is None:
        payload.pop("browser_escalation_summary", None)
    else:
        payload["browser_escalation_summary"] = sanitized
    return payload


def _safe_browser_escalation_reasons(value: object) -> list[str]:
    return [reason for reason in _string_list(value) if not _looks_like_raw_url(reason)]


def _looks_like_raw_url(value: str) -> bool:
    text = value.strip().lower()
    return "://" in text or text.startswith("www.") or " www." in text


def _stable_generated_spec_hash(payload: object) -> str | None:
    if not isinstance(payload, dict):
        return None
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _serialize_schema_validation_field_summary(evaluation: dict[str, object]) -> dict[str, object] | None:
    """Aggregate the per-trial ``script_validation_report`` evidence emitted by
    ``ClaudeProvider.evaluate`` into a compact run-level summary.

    Returns ``None`` when no trial in the evaluation produced a validation
    report (i.e. ``extraction_schema`` was not provided), so legacy runs keep a
    stable serialization shape.
    """

    trial_results = evaluation.get("trial_results")
    if not isinstance(trial_results, list) or not trial_results:
        return None

    field_totals: dict[str, list[float]] = {}
    field_failure_counts: dict[str, int] = {}
    validated_trial_count = 0
    average_fill_rates: list[float] = []
    trials_with_failures = 0

    for trial_result in trial_results:
        if not isinstance(trial_result, dict):
            continue
        report = trial_result.get("script_validation_report")
        if not isinstance(report, dict):
            continue
        validated_trial_count += 1
        fill_rates = report.get("field_fill_rate")
        if isinstance(fill_rates, dict):
            for field, rate in fill_rates.items():
                if not isinstance(field, str):
                    continue
                try:
                    rate_value = float(rate)
                except (TypeError, ValueError):
                    continue
                field_totals.setdefault(field, []).append(rate_value)
        average = report.get("average_fill_rate")
        try:
            average_fill_rates.append(float(average))
        except (TypeError, ValueError):
            pass
        failed_fields = trial_result.get("failed_schema_fields")
        if isinstance(failed_fields, list) and failed_fields:
            trials_with_failures += 1
            for name in failed_fields:
                if not isinstance(name, str):
                    continue
                field_failure_counts[name] = field_failure_counts.get(name, 0) + 1

    if validated_trial_count == 0:
        return None

    per_field = []
    for field in sorted(field_totals.keys()):
        rates = field_totals[field]
        mean = sum(rates) / len(rates) if rates else 0.0
        per_field.append(
            {
                "field": field,
                "mean_fill_rate": round(mean, 3),
                "trial_count": len(rates),
                "failure_count": field_failure_counts.get(field, 0),
            }
        )

    overall_mean = (
        round(sum(average_fill_rates) / len(average_fill_rates), 3)
        if average_fill_rates
        else 0.0
    )
    return {
        "profile": "great-expectations-inspired-generated-schema-validation-field-summary-v1",
        "source": "evaluation_json.trial_results[*].script_validation_report",
        "trial_count": len(trial_results),
        "validated_trial_count": validated_trial_count,
        "trials_with_failed_fields": trials_with_failures,
        "mean_average_fill_rate": overall_mean,
        "per_field": per_field,
        "failed_field_count": sum(1 for entry in per_field if entry["failure_count"] > 0),
        "limitations": [
            "summary_only",
            "not_raw_validation_store",
            "not_per_url_field_evidence",
            "validation_runtime_threshold_0_6",
        ],
    }


def _serialize_saved_information_summary(evaluation: dict[str, object]) -> dict[str, object] | None:
    trial_results = evaluation.get("trial_results")
    if not isinstance(trial_results, list) or not trial_results:
        return None
    successful_trial_count = 0
    result_with_structured_fields_count = 0
    non_empty_structured_field_count = 0
    saved_record_count = 0
    fields: set[str] = set()
    identity_records: list[dict[str, object]] = []
    identity_sources: set[str] = set()
    identity_key_fields: list[str] = []
    identity_cursor_field: str | None = None
    identity_record_type: str | None = None
    readability_signal_count = 0
    probably_readable_count = 0
    low_noise_readable_count = 0
    template_noise_ratios: list[float] = []
    useful_text_digests: list[str] = []
    near_duplicate_fingerprints: list[str] = []
    near_duplicate_fingerprint_observations: list[tuple[int, str]] = []
    quality_expectation_failed_count = 0
    failed_quality_metrics: set[str] = set()
    schema_field_expectation_failed_count = 0
    failed_schema_fields: set[str] = set()
    provenance_failure_count = 0
    confidence_failure_count = 0

    for trial_result in trial_results:
        if not isinstance(trial_result, dict):
            continue
        if trial_result.get("success") is True:
            successful_trial_count += 1
        result_payload = _trial_result_payload(trial_result)
        structured_fields = _structured_fields_payload(result_payload)
        non_empty_fields = {
            str(field): value
            for field, value in structured_fields.items()
            if _optional_str(field) is not None and value not in (None, "", [], {})
        }
        if non_empty_fields:
            result_with_structured_fields_count += 1
            non_empty_structured_field_count += len(non_empty_fields)
            fields.update(non_empty_fields)
        explicit_records = _explicit_saved_records_payload(result_payload)
        saved_record_count += len(explicit_records)
        records, source = _saved_record_identity_records(result_payload)
        if records:
            identity_records.extend(records)
            identity_sources.add(source)
            record_identity = result_payload.get("record_identity")
            identity_payload = record_identity if isinstance(record_identity, dict) else {}
            if not identity_key_fields:
                identity_key_fields = _string_list(identity_payload.get("key_fields"))
            if identity_cursor_field is None:
                identity_cursor_field = _first_optional_str(identity_payload.get("incremental_cursor_field"))
            if identity_record_type is None:
                identity_record_type = _first_optional_str(identity_payload.get("record_type"), result_payload.get("record_type"))

        readability = _readability_payload(result_payload)
        if readability is not None:
            readability_signal_count += 1
            if readability.get("is_probably_readable") is True:
                probably_readable_count += 1
            template_noise_ratio = _float_payload_value(readability.get("template_noise_ratio"))
            if template_noise_ratio is not None:
                template_noise_ratios.append(template_noise_ratio)
            if readability.get("is_probably_readable") is True and template_noise_ratio is not None and template_noise_ratio <= 0.25:
                low_noise_readable_count += 1
            digest = _useful_text_digest(readability)
            if digest is not None:
                useful_text_digests.append(digest)
            fingerprint = _near_duplicate_fingerprint(readability)
            if fingerprint is not None:
                near_duplicate_fingerprints.append(fingerprint)
                near_duplicate_fingerprint_observations.append((len(near_duplicate_fingerprint_observations), fingerprint))

        expectation = trial_result.get("benchmark_expectation")
        if not isinstance(expectation, dict):
            continue
        for item in _list_field(expectation, "quality_expectations"):
            if not isinstance(item, dict) or item.get("passed") is not False:
                continue
            quality_expectation_failed_count += 1
            metric = _optional_str(item.get("metric"))
            if metric is not None:
                failed_quality_metrics.add(metric)
        for item in _list_field(expectation, "schema_field_expectations"):
            if not isinstance(item, dict) or item.get("passed") is not False:
                continue
            schema_field_expectation_failed_count += 1
            field = _optional_str(item.get("field"))
            if field is not None:
                failed_schema_fields.add(field)
            if item.get("provenance_passed") is False:
                provenance_failure_count += 1
            if item.get("confidence_passed") is False:
                confidence_failure_count += 1

    sorted_fields = sorted(fields)
    field_preview = sorted_fields[:SCORECARD_PROFILE_ITEM_LIMIT]
    sorted_failed_quality_metrics = sorted(failed_quality_metrics)
    failed_quality_metric_preview = sorted_failed_quality_metrics[:SCORECARD_PROFILE_ITEM_LIMIT]
    sorted_failed_schema_fields = sorted(failed_schema_fields)
    failed_schema_field_preview = sorted_failed_schema_fields[:SCORECARD_PROFILE_ITEM_LIMIT]
    summary: dict[str, object] = {
        "profile": SAVED_INFORMATION_SUMMARY_PROFILE,
        "source": "evaluation_json.trial_results",
        "trial_count": len(trial_results),
        "successful_trial_count": successful_trial_count,
        "result_with_structured_fields_count": result_with_structured_fields_count,
        "saved_record_count": saved_record_count,
        "structured_field_count": non_empty_structured_field_count,
        "non_empty_structured_field_count": non_empty_structured_field_count,
        "field_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "field_count": len(field_preview),
        "field_total_count": len(sorted_fields),
        "field_truncated": len(sorted_fields) > SCORECARD_PROFILE_ITEM_LIMIT,
        "fields": field_preview,
        "readability_signal_count": readability_signal_count,
        "probably_readable_count": probably_readable_count,
        "low_noise_readable_count": low_noise_readable_count,
        "template_noise_ratio_max": round(max(template_noise_ratios), 3) if template_noise_ratios else None,
        "useful_text_digest_count": len(useful_text_digests),
        "unique_useful_text_digest_count": len(set(useful_text_digests)),
        "near_duplicate_fingerprint_count": len(set(near_duplicate_fingerprints)),
        "quality_expectation_failed_count": quality_expectation_failed_count,
        "failed_quality_metric_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "failed_quality_metric_count": len(failed_quality_metric_preview),
        "failed_quality_metric_total_count": len(sorted_failed_quality_metrics),
        "failed_quality_metric_truncated": len(sorted_failed_quality_metrics) > SCORECARD_PROFILE_ITEM_LIMIT,
        "failed_quality_metrics": failed_quality_metric_preview,
        "schema_field_expectation_failed_count": schema_field_expectation_failed_count,
        "failed_schema_field_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "failed_schema_field_count": len(failed_schema_field_preview),
        "failed_schema_field_total_count": len(sorted_failed_schema_fields),
        "failed_schema_field_truncated": len(sorted_failed_schema_fields) > SCORECARD_PROFILE_ITEM_LIMIT,
        "failed_schema_fields": failed_schema_field_preview,
        "provenance_failure_count": provenance_failure_count,
        "confidence_failure_count": confidence_failure_count,
        "limitations": [
            "summary_only",
            "not_raw_text_store",
            "not_template_deduplication_decision",
            "not_entity_resolution",
        ],
    }
    record_identity_evidence = _saved_record_identity_evidence(
        identity_records,
        source=_saved_record_identity_source(identity_sources),
        key_fields=identity_key_fields,
        incremental_cursor_field=identity_cursor_field,
        record_type=identity_record_type,
    )
    if record_identity_evidence is not None:
        summary["record_identity_evidence"] = record_identity_evidence
    near_duplicate_storage_skip_advisory = _near_duplicate_storage_skip_advisory(near_duplicate_fingerprint_observations)
    if near_duplicate_storage_skip_advisory is not None:
        summary["near_duplicate_storage_skip_advisory"] = near_duplicate_storage_skip_advisory
    return summary


def _serialize_structured_metadata_summary(evaluation: dict[str, object]) -> dict[str, object] | None:
    trial_results = evaluation.get("trial_results")
    if not isinstance(trial_results, list) or not trial_results:
        return None
    successful_trial_count = 0
    result_with_metadata_count = 0
    metadata_item_count = 0
    vocabulary_counts: Counter[str] = Counter()
    type_counts: Counter[str] = Counter()
    field_counts: Counter[str] = Counter()
    for trial_result in trial_results:
        if not isinstance(trial_result, dict):
            continue
        if trial_result.get("success") is True:
            successful_trial_count += 1
        metadata = _structured_metadata_payload(_trial_result_payload(trial_result))
        if not metadata:
            continue
        result_with_metadata_count += 1
        for vocabulary, value in metadata.items():
            normalized_vocabulary = _structured_metadata_vocabulary(vocabulary)
            if normalized_vocabulary is None:
                continue
            items = _structured_metadata_items(value)
            item_count = len(items)
            if item_count == 0 and isinstance(value, dict) and value:
                items = [value]
                item_count = 1
            if item_count == 0:
                continue
            vocabulary_counts[normalized_vocabulary] += item_count
            metadata_item_count += item_count
            for item in items:
                if not isinstance(item, dict):
                    continue
                for type_name in _structured_metadata_type_names(item):
                    type_counts[type_name] += 1
                for field_name in _structured_metadata_field_names(item):
                    field_counts[field_name] += 1
    if result_with_metadata_count == 0:
        return None
    type_profiles = _profile_counter_items(type_counts, label="type")[:SCORECARD_PROFILE_ITEM_LIMIT]
    field_profiles = _profile_counter_items(field_counts, label="field")[:SCORECARD_PROFILE_ITEM_LIMIT]
    return {
        "profile": STRUCTURED_METADATA_SUMMARY_PROFILE,
        "source": "evaluation_json.trial_results[*].result.structured_metadata",
        "trial_count": len(trial_results),
        "successful_trial_count": successful_trial_count,
        "result_with_structured_metadata_count": result_with_metadata_count,
        "structured_metadata_item_count": metadata_item_count,
        "vocabulary_counts": dict(sorted(vocabulary_counts.items())),
        "type_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "type_profile_count": len(type_profiles),
        "type_profile_total_count": len(type_counts),
        "type_profile_truncated": len(type_counts) > SCORECARD_PROFILE_ITEM_LIMIT,
        "type_profiles": type_profiles,
        "field_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "field_profile_count": len(field_profiles),
        "field_profile_total_count": len(field_counts),
        "field_profile_truncated": len(field_counts) > SCORECARD_PROFILE_ITEM_LIMIT,
        "field_profiles": field_profiles,
        "limitations": [
            "summary_only",
            "not_raw_metadata_store",
            "not_raw_metadata_values",
            "not_entity_resolution",
            "not_schema_org_validation",
            "raw_urls_not_returned",
        ],
    }


def _trial_result_payload(trial_result: dict[str, object]) -> dict[str, object]:
    result = trial_result.get("result")
    return result if isinstance(result, dict) else trial_result


def _structured_fields_payload(result_payload: dict[str, object]) -> dict[str, object]:
    fields = result_payload.get("fields")
    if isinstance(fields, dict):
        return fields
    structured_fields = result_payload.get("structured_fields")
    return structured_fields if isinstance(structured_fields, dict) else {}


def _structured_metadata_payload(result_payload: dict[str, object]) -> dict[str, object]:
    for key in ("structured_metadata", "embedded_metadata", "extruct"):
        value = result_payload.get(key)
        if isinstance(value, dict):
            return value
    return {}


def _structured_metadata_vocabulary(value: object) -> str | None:
    normalized = str(value).strip().lower().replace("-", "_")
    aliases = {
        "jsonld": "json_ld",
        "json_ld": "json_ld",
        "microdata": "microdata",
        "rdfa": "rdfa",
        "opengraph": "opengraph",
        "open_graph": "opengraph",
        "microformat": "microformats",
        "microformats": "microformats",
        "dublincore": "dublin_core",
        "dublin_core": "dublin_core",
    }
    return aliases.get(normalized)


def _structured_metadata_items(value: object) -> list[object]:
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        graph = value.get("@graph")
        if isinstance(graph, list):
            return graph
        return [value]
    return []


def _structured_metadata_type_names(item: dict[str, object]) -> list[str]:
    names: list[str] = []
    for key in ("@type", "type", "itemtype"):
        raw_value = item.get(key)
        if isinstance(raw_value, list):
            for entry in raw_value:
                normalized = _structured_metadata_token(entry)
                if normalized is not None:
                    names.append(normalized)
        else:
            normalized = _structured_metadata_token(raw_value)
            if normalized is not None:
                names.append(normalized)
    for field_name, raw_value in item.items():
        normalized_field = _structured_metadata_field_name(field_name)
        if normalized_field not in {"og_type"}:
            continue
        normalized = _structured_metadata_token(raw_value)
        if normalized is not None:
            names.append(normalized)
    for field_name, raw_value in _structured_metadata_property_pairs(item):
        normalized_field = _structured_metadata_field_name(field_name)
        if normalized_field not in {"type", "og_type"}:
            continue
        normalized = _structured_metadata_token(raw_value)
        if normalized is not None:
            names.append(normalized)
    return sorted(set(names))


def _structured_metadata_field_names(item: dict[str, object]) -> list[str]:
    names: list[str] = []
    for field_name in item.keys():
        normalized_field = _structured_metadata_field_name(field_name)
        if normalized_field is not None and normalized_field not in {"properties", "items", "elements"}:
            names.append(normalized_field)
    for field_name, _raw_value in _structured_metadata_property_pairs(item):
        normalized_field = _structured_metadata_field_name(field_name)
        if normalized_field is not None:
            names.append(normalized_field)
    return sorted(set(names))


def _structured_metadata_property_pairs(item: dict[str, object]) -> list[tuple[object, object]]:
    pairs: list[tuple[object, object]] = []
    for key in ("properties", "items", "elements"):
        values = item.get(key)
        if isinstance(values, dict):
            pairs.extend(values.items())
        elif isinstance(values, list):
            for value in values:
                if isinstance(value, (list, tuple)) and len(value) >= 2:
                    pairs.append((value[0], value[1]))
                elif isinstance(value, dict):
                    name = value.get("name") or value.get("property") or value.get("rel")
                    if name is not None:
                        pairs.append((name, value.get("value") or value.get("content")))
    return pairs


def _structured_metadata_field_name(value: object) -> str | None:
    return _structured_metadata_token(value)


def _structured_metadata_token(value: object) -> str | None:
    text = _optional_str(value)
    if text is None:
        return None
    if "/" in text:
        text = text.rstrip("/").rsplit("/", 1)[-1]
    text = text.strip().lower().replace("@", "").replace(":", "_").replace("-", "_")
    text = "".join(char for char in text if char.isalnum() or char == "_")
    return text[:80] if text else None


def _explicit_saved_records_payload(result_payload: dict[str, object]) -> list[dict[str, object]]:
    for key in ("saved_records", "records"):
        records = result_payload.get(key)
        if isinstance(records, list):
            return [record for record in records if isinstance(record, dict)]
    return []


def _saved_record_identity_records(result_payload: dict[str, object]) -> tuple[list[dict[str, object]], str]:
    saved_records = result_payload.get("saved_records")
    if isinstance(saved_records, list):
        records = [record for record in saved_records if isinstance(record, dict)]
        if records:
            return records, "evaluation_json.trial_results.result.saved_records"
    records = result_payload.get("records")
    if isinstance(records, list):
        normalized = [record for record in records if isinstance(record, dict)]
        if normalized:
            return normalized, "evaluation_json.trial_results.result.records"
    structured_fields = result_payload.get("structured_fields")
    if isinstance(structured_fields, dict) and structured_fields:
        return [structured_fields], "evaluation_json.trial_results.result.structured_fields"
    fields = result_payload.get("fields")
    if isinstance(fields, dict) and fields:
        return [fields], "evaluation_json.trial_results.result.fields"
    return [], "evaluation_json.trial_results.result"


def _saved_record_identity_source(sources: set[str]) -> str:
    if len(sources) == 1:
        return next(iter(sources))
    if sources:
        return "evaluation_json.trial_results.result"
    return "evaluation_json.trial_results"


def _saved_record_identity_evidence(
    records: list[dict[str, object]],
    *,
    source: str,
    key_fields: list[str],
    incremental_cursor_field: str | None,
    record_type: str | None,
) -> dict[str, object] | None:
    if not records:
        return None
    identity_digests = sorted(
        {
            _canonical_json_digest(
                _saved_record_identity_payload(
                    record,
                    key_fields=key_fields,
                    record_type=record_type,
                )
            )
            for record in records
        }
    )
    if not identity_digests:
        return None
    evidence: dict[str, object] = {
        "profile": SAVED_RECORD_IDENTITY_EVIDENCE_PROFILE,
        "source": source,
        "record_count": len(records),
        "key_fields": key_fields,
        "field_names": sorted({str(key) for record in records for key in record if str(key)}),
        "identity_digest_count": len(identity_digests),
        "identity_digest_preview_limit": SAVED_RECORD_IDENTITY_DIGEST_LIMIT,
        "identity_digests": identity_digests[:SAVED_RECORD_IDENTITY_DIGEST_LIMIT],
        "identity_digests_truncated": len(identity_digests) > SAVED_RECORD_IDENTITY_DIGEST_LIMIT,
        "limitations": [
            "compact_identity_evidence_only",
            "raw_record_not_persisted",
            "not_entity_store",
            "not_deduplication_decision",
        ],
    }
    if record_type is not None:
        evidence["record_type"] = record_type
    if incremental_cursor_field is not None:
        evidence["incremental_cursor_field"] = incremental_cursor_field
        cursor_digests = sorted(
            {
                _canonical_json_digest(record[incremental_cursor_field])
                for record in records
                if incremental_cursor_field in record
            }
        )
        if len(cursor_digests) == 1:
            evidence["cursor_value_digest"] = cursor_digests[0]
        elif len(cursor_digests) > 1:
            cursor_preview = cursor_digests[:SAVED_RECORD_IDENTITY_DIGEST_LIMIT]
            evidence["cursor_value_digest_preview_limit"] = SAVED_RECORD_IDENTITY_DIGEST_LIMIT
            evidence["cursor_value_digest_count"] = len(cursor_digests)
            evidence["cursor_value_digest_preview_count"] = len(cursor_preview)
            evidence["cursor_value_digests"] = cursor_preview
            evidence["cursor_value_digests_truncated"] = len(cursor_digests) > SAVED_RECORD_IDENTITY_DIGEST_LIMIT
    return evidence


def _saved_record_identity_payload(
    record: dict[str, object],
    *,
    key_fields: list[str],
    record_type: str | None,
) -> dict[str, object]:
    present_key_values = {field: record[field] for field in key_fields if field in record}
    if key_fields and len(present_key_values) == len(key_fields):
        payload: dict[str, object] = {"key_fields": present_key_values}
    else:
        payload = {"record": record}
    if record_type is not None:
        payload["record_type"] = record_type
    return payload


def _canonical_json_digest(value: object) -> str:
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    items: list[str] = []
    for item in value:
        text = _optional_str(item)
        if text is not None and text not in items:
            items.append(text)
    return items


def _readability_payload(result_payload: dict[str, object]) -> dict[str, object] | None:
    direct = result_payload.get("readability_signal")
    if isinstance(direct, dict):
        return direct
    extraction = result_payload.get("readable_text_extraction")
    if isinstance(extraction, dict) and isinstance(extraction.get("readability_signal"), dict):
        return extraction["readability_signal"]
    return None


def _useful_text_digest(readability: dict[str, object]) -> str | None:
    signature = readability.get("useful_text_signature")
    if not isinstance(signature, dict):
        return None
    return _optional_str(signature.get("digest"))


def _near_duplicate_fingerprint(readability: dict[str, object]) -> str | None:
    signature = readability.get("near_duplicate_signature")
    if not isinstance(signature, dict):
        return None
    return _first_optional_str(signature.get("fingerprint_hex"), signature.get("fingerprint"), signature.get("digest"))


def _near_duplicate_storage_skip_advisory(fingerprint_observations: list[tuple[int, str]]) -> dict[str, object] | None:
    parsed: list[tuple[int, int]] = []
    for trial_index, fingerprint in fingerprint_observations:
        value = _hex_int_or_none(fingerprint)
        if value is not None:
            parsed.append((trial_index, value))
    if len(parsed) < 2:
        return None

    candidate_pairs: list[dict[str, int]] = []
    near_duplicate_candidate_count = 0
    reference_indices: set[int] = set()
    for position, (candidate_index, candidate_value) in enumerate(parsed):
        nearest: tuple[int, int] | None = None
        for reference_index, reference_value in parsed[:position]:
            distance = (candidate_value ^ reference_value).bit_count()
            if distance > NEAR_DUPLICATE_STORAGE_SKIP_HAMMING_THRESHOLD:
                continue
            if nearest is None or distance < nearest[1]:
                nearest = (reference_index, distance)
        if nearest is None:
            continue
        near_duplicate_candidate_count += 1
        reference_indices.add(nearest[0])
        if len(candidate_pairs) < NEAR_DUPLICATE_STORAGE_SKIP_PAIR_LIMIT:
            candidate_pairs.append(
                {
                    "candidate_index": candidate_index,
                    "reference_index": nearest[0],
                    "hamming_distance": nearest[1],
                }
            )

    if not candidate_pairs:
        return None

    return {
        "profile": NEAR_DUPLICATE_STORAGE_SKIP_ADVISORY_PROFILE,
        "source": "evaluation_json.trial_results[*].result.readability_signal.near_duplicate_signature",
        "hamming_distance_threshold": NEAR_DUPLICATE_STORAGE_SKIP_HAMMING_THRESHOLD,
        "observed_fingerprint_count": len(parsed),
        "unique_fingerprint_count": len({value for _, value in parsed}),
        "near_duplicate_candidate_count": near_duplicate_candidate_count,
        "near_duplicate_cluster_count": len(reference_indices),
        "candidate_pair_limit": NEAR_DUPLICATE_STORAGE_SKIP_PAIR_LIMIT,
        "candidate_pair_count": len(candidate_pairs),
        "candidate_pair_truncated": near_duplicate_candidate_count > NEAR_DUPLICATE_STORAGE_SKIP_PAIR_LIMIT,
        "candidate_pairs": candidate_pairs,
        "limitations": [
            "compact_advisory_only",
            "not_storage_skip_decision",
            "not_payload_delete_decision",
            "not_exact_content_hash",
            "raw_text_not_returned",
            "raw_urls_not_returned",
        ],
    }


def _hex_int_or_none(value: str) -> int | None:
    text = value.strip().lower()
    if not text or len(text) > 64:
        return None
    try:
        return int(text, 16)
    except ValueError:
        return None


def _float_payload_value(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _serialize_browser_trace_summary(evaluation: dict[str, object]) -> dict[str, object] | None:
    trial_results = evaluation.get("trial_results")
    if not isinstance(trial_results, list):
        return None
    compact_actions: list[dict[str, object]] = []
    failed_actions: list[dict[str, object]] = []
    tool_names: list[str] = []
    action_names: list[str] = []
    traced_trial_count = 0
    for trial_index, trial_result in enumerate(trial_results):
        if not isinstance(trial_result, dict):
            continue
        trace = _browser_trace_payload(trial_result)
        if not trace:
            continue
        traced_trial_count += 1
        trial_url_hash_prefix = _hash_prefix(trial_result.get("url"))
        for step_index, step in enumerate(trace):
            if not isinstance(step, dict):
                continue
            tool_name = _optional_str(step.get("tool_name"))
            action = _optional_str(step.get("action"))
            status = _optional_str(step.get("status"))
            error_kind = _optional_str(step.get("error_kind"))
            compact: dict[str, object] = {
                "trial_index": trial_index,
                "step_index": step_index,
            }
            if tool_name is not None:
                compact["tool_name"] = tool_name
                if tool_name not in tool_names:
                    tool_names.append(tool_name)
            if action is not None:
                compact["action"] = action
                if action not in action_names:
                    action_names.append(action)
            if status is not None:
                compact["status"] = status
            target_hash_prefix = _hash_prefix(step.get("target"))
            if target_hash_prefix is not None:
                compact["target_hash_prefix"] = target_hash_prefix
            if error_kind is not None:
                compact["error_kind"] = error_kind
            compact_actions.append(compact)
            if _browser_trace_step_failed(step):
                failed = {
                    "trial_index": trial_index,
                    "step_index": step_index,
                }
                if trial_url_hash_prefix is not None:
                    failed["trial_url_hash_prefix"] = trial_url_hash_prefix
                if tool_name is not None:
                    failed["tool_name"] = tool_name
                if action is not None:
                    failed["action"] = action
                if status is not None:
                    failed["status"] = status
                if error_kind is not None:
                    failed["error_kind"] = error_kind
                failed_actions.append(failed)
    if not compact_actions:
        return None
    encoded = json.dumps(compact_actions, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    failed_action_preview_limit = 3
    failed_actions_preview = failed_actions[:failed_action_preview_limit]
    return {
        "profile": BROWSER_TRACE_SUMMARY_PROFILE,
        "source": "evaluation_json.trial_results.browser_action_trace",
        "trial_count": len([item for item in trial_results if isinstance(item, dict)]),
        "traced_trial_count": traced_trial_count,
        "action_count": len(compact_actions),
        "failed_action_count": len(failed_actions),
        "tool_names": tool_names,
        "action_names": action_names,
        "trace_digest": hashlib.sha256(encoded).hexdigest(),
        "raw_trace_persisted": False,
        "raw_dom_snapshot_persisted": False,
        "failed_actions_preview_limit": failed_action_preview_limit,
        "failed_actions_preview_count": len(failed_actions_preview),
        "failed_actions_preview_truncated": len(failed_actions) > failed_action_preview_limit,
        "failed_actions_preview": failed_actions_preview,
        "limitations": [
            "summary_only",
            "not_playwright_trace_zip",
            "not_dom_snapshot_store",
            "not_screenshot_store",
            "not_functional_correctness_decision",
        ],
    }


def _browser_trace_payload(trial_result: dict[str, object]) -> list[object]:
    for key in ("browser_action_trace", "browser_trace", "trace"):
        trace_steps = _browser_trace_steps(trial_result.get(key))
        if trace_steps is not None:
            return trace_steps
    result = trial_result.get("result")
    if isinstance(result, dict):
        for key in ("browser_action_trace", "browser_trace", "trace"):
            trace_steps = _browser_trace_steps(result.get(key))
            if trace_steps is not None:
                return trace_steps
    return []


def _browser_trace_steps(value: object) -> list[object] | None:
    if isinstance(value, list):
        return value
    if isinstance(value, dict) and isinstance(value.get("steps"), list):
        return value["steps"]
    return None


def _browser_trace_step_failed(step: dict[str, object]) -> bool:
    status = _optional_str(step.get("status"))
    if status is not None and status.lower() in {"failed", "error", "timeout"}:
        return True
    return _optional_str(step.get("error_kind")) is not None or _optional_str(step.get("error")) is not None


def _hash_prefix(value: object) -> str | None:
    text = _optional_str(value)
    if text is None:
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _first_optional_str(*values: object) -> str | None:
    for value in values:
        text = _optional_str(value)
        if text is not None:
            return text
    return None


def _serialize_extraction_schema_summary(generation: dict[str, object]) -> dict[str, object] | None:
    schema_payload = _generation_extraction_schema_payload(generation)
    if schema_payload is None:
        return None
    try:
        schema = ExtractionSchema.model_validate(schema_payload)
    except ValidationError:
        return None
    return {
        "record_type": schema.record_type,
        "field_count": len(schema.fields),
        "key_fields": list(schema.key_fields),
        "required_fields": [field.name for field in schema.fields if field.required],
    }


def _generation_extraction_schema_payload(generation: dict[str, object]) -> dict[str, object] | None:
    plan = generation.get("generation_plan")
    if isinstance(plan, dict) and isinstance(plan.get("extraction_schema"), dict):
        return plan["extraction_schema"]
    compiled_plan = generation.get("compiled_script_plan")
    if isinstance(compiled_plan, dict):
        if isinstance(compiled_plan.get("extraction_schema"), dict):
            return compiled_plan["extraction_schema"]
        template_hints = compiled_plan.get("template_hints")
        if isinstance(template_hints, dict) and isinstance(template_hints.get("extraction_schema"), dict):
            return template_hints["extraction_schema"]
    schema_payload = generation.get("extraction_schema")
    if isinstance(schema_payload, dict):
        return schema_payload
    return None


def _serialize_save_policy_summary(generation: dict[str, object]) -> dict[str, object] | None:
    save_policy = _generation_save_policy_payload(generation)
    if save_policy is None:
        return None
    return {
        "useful_information_count": len(_list_field(save_policy, "useful_information")),
        "template_noise_count": len(_list_field(save_policy, "template_noise")),
        "evidence_requirement_count": len(_list_field(save_policy, "evidence_requirements")),
        "raw_capture_policy": save_policy.get("raw_capture_policy"),
    }


def _generation_save_policy_payload(generation: dict[str, object]) -> dict[str, object] | None:
    plan = generation.get("generation_plan")
    if isinstance(plan, dict):
        template_hints = plan.get("template_hints")
        if isinstance(template_hints, dict) and isinstance(template_hints.get("generated_spec_save_policy"), dict):
            return template_hints["generated_spec_save_policy"]
    compiled_plan = generation.get("compiled_script_plan")
    if isinstance(compiled_plan, dict):
        template_hints = compiled_plan.get("template_hints")
        if isinstance(template_hints, dict) and isinstance(template_hints.get("generated_spec_save_policy"), dict):
            return template_hints["generated_spec_save_policy"]
    template_hints = generation.get("template_hints")
    if isinstance(template_hints, dict) and isinstance(template_hints.get("generated_spec_save_policy"), dict):
        return template_hints["generated_spec_save_policy"]
    save_policy = generation.get("generated_spec_save_policy")
    if isinstance(save_policy, dict):
        return save_policy
    return None


def _list_field(payload: dict[str, object], field: str) -> list[object]:
    value = payload.get(field)
    return value if isinstance(value, list) else []


def _serialize_field_quality_summary(generation: dict[str, object]) -> dict[str, object] | None:
    expectations = _generation_field_quality_payload(generation)
    if not expectations:
        return None
    fields: list[str] = []
    quality_expectation_count = 0
    evidence_selector_count = 0
    evidence_required_count = 0
    for expectation in expectations:
        if not isinstance(expectation, dict):
            continue
        field = _optional_str(expectation.get("field"))
        if field is not None and field not in fields:
            fields.append(field)
        quality_expectation_count += len(_list_field(expectation, "quality_expectations"))
        evidence_selector_count += len(_list_field(expectation, "evidence_selectors"))
        if expectation.get("evidence_required") is True:
            evidence_required_count += 1
    if not fields and quality_expectation_count == 0 and evidence_selector_count == 0:
        return None
    return {
        "field_count": len(fields),
        "fields": fields,
        "quality_expectation_count": quality_expectation_count,
        "evidence_selector_count": evidence_selector_count,
        "evidence_required_count": evidence_required_count,
    }


def _generation_field_quality_payload(generation: dict[str, object]) -> list[object]:
    for container in _generation_plan_candidates(generation):
        template_hints = container.get("template_hints")
        if isinstance(template_hints, dict):
            expectations = template_hints.get("generated_spec_field_quality_expectations")
            if isinstance(expectations, list):
                return expectations
        schema_payload = container.get("extraction_schema")
        if isinstance(schema_payload, dict):
            expectations = schema_payload.get("field_quality_expectations")
            if isinstance(expectations, list):
                return expectations
    template_hints = generation.get("template_hints")
    if isinstance(template_hints, dict):
        expectations = template_hints.get("generated_spec_field_quality_expectations")
        if isinstance(expectations, list):
            return expectations
    schema_payload = generation.get("extraction_schema")
    if isinstance(schema_payload, dict):
        expectations = schema_payload.get("field_quality_expectations")
        if isinstance(expectations, list):
            return expectations
    return []


def _serialize_selector_artifact_summary(generation: dict[str, object]) -> dict[str, object] | None:
    artifacts = _generation_selector_artifact_payload(generation)
    if not artifacts:
        return None
    fields: list[str] = []
    dom_regions: list[str] = []
    relocation_strategies: list[str] = []
    fallback_selector_count = 0
    selector_fingerprint_count = 0
    confidence_thresholds: list[float] = []
    artifact_count = 0
    for artifact in artifacts:
        if not isinstance(artifact, dict):
            continue
        artifact_count += 1
        field = _optional_str(artifact.get("field"))
        if field is not None and field not in fields:
            fields.append(field)
        dom_region = _optional_str(artifact.get("dom_region"))
        if dom_region is not None and dom_region not in dom_regions:
            dom_regions.append(dom_region)
        relocation_strategy = _optional_str(artifact.get("relocation_strategy"))
        if relocation_strategy is not None and relocation_strategy not in relocation_strategies:
            relocation_strategies.append(relocation_strategy)
        fallback_selector_count += len(_list_field(artifact, "fallback_selectors"))
        if _optional_str(artifact.get("selector_fingerprint")) is not None:
            selector_fingerprint_count += 1
        confidence_threshold = _float_payload_value(artifact.get("confidence_threshold"))
        if confidence_threshold is not None:
            confidence_thresholds.append(confidence_threshold)
    if artifact_count == 0:
        return None
    return {
        "artifact_count": artifact_count,
        "field_count": len(fields),
        "fields": fields,
        "dom_regions": dom_regions,
        "relocation_strategies": relocation_strategies,
        "fallback_selector_count": fallback_selector_count,
        "selector_fingerprint_count": selector_fingerprint_count,
        "average_confidence_threshold": round(sum(confidence_thresholds) / len(confidence_thresholds), 2)
        if confidence_thresholds
        else None,
    }


def _generation_selector_artifact_payload(generation: dict[str, object]) -> list[object]:
    for container in _generation_plan_candidates(generation):
        template_hints = container.get("template_hints")
        if isinstance(template_hints, dict):
            artifacts = template_hints.get("generated_spec_selector_artifacts")
            if isinstance(artifacts, list):
                return artifacts
        schema_payload = container.get("extraction_schema")
        if isinstance(schema_payload, dict):
            artifacts = schema_payload.get("selector_artifacts")
            if isinstance(artifacts, list):
                return artifacts
    template_hints = generation.get("template_hints")
    if isinstance(template_hints, dict):
        artifacts = template_hints.get("generated_spec_selector_artifacts")
        if isinstance(artifacts, list):
            return artifacts
    schema_payload = generation.get("extraction_schema")
    if isinstance(schema_payload, dict):
        artifacts = schema_payload.get("selector_artifacts")
        if isinstance(artifacts, list):
            return artifacts
    return []


def _serialize_browser_action_summary(generation: dict[str, object]) -> dict[str, object] | None:
    actions = _generation_browser_action_plan(generation)
    if not actions:
        return None
    tool_names: list[str] = []
    capabilities: list[str] = []
    observation_count = 0
    for action in actions:
        if not isinstance(action, dict):
            continue
        tool_name = _optional_str(action.get("tool_name"))
        if tool_name is not None and tool_name not in tool_names:
            tool_names.append(tool_name)
        capability = _optional_str(action.get("capability"))
        if capability is not None and capability not in capabilities:
            capabilities.append(capability)
        if _optional_str(action.get("observation")) is not None:
            observation_count += 1
    if not tool_names and not capabilities and observation_count == 0:
        return None
    return {
        "action_count": len([action for action in actions if isinstance(action, dict)]),
        "tool_names": tool_names,
        "capabilities": capabilities,
        "observation_count": observation_count,
    }


def _generation_browser_action_plan(generation: dict[str, object]) -> list[object]:
    for container in _generation_plan_candidates(generation):
        template_hints = container.get("template_hints")
        if isinstance(template_hints, dict):
            actions = template_hints.get("generated_spec_browser_action_plan")
            if isinstance(actions, list):
                return actions
    template_hints = generation.get("template_hints")
    if isinstance(template_hints, dict):
        actions = template_hints.get("generated_spec_browser_action_plan")
        if isinstance(actions, list):
            return actions
    return []


def _generation_plan_candidates(generation: dict[str, object]) -> list[dict[str, object]]:
    candidates: list[dict[str, object]] = []
    for key in ("generation_plan", "compiled_script_plan"):
        value = generation.get(key)
        if isinstance(value, dict):
            candidates.append(value)
    return candidates


def _serialize_site_structure_summary(samples: object) -> dict[str, object] | None:
    structures = _site_structure_payloads(samples)
    if not structures:
        return None

    sources = sorted({str(item.get("source")) for item in structures if item.get("source")})
    schema_versions = sorted({str(item.get("schema_version")) for item in structures if item.get("schema_version")})
    dom_payloads = [item.get("dom") for item in structures if isinstance(item.get("dom"), dict)]
    content_hints = [
        item.get("content_hints") for item in structures if isinstance(item.get("content_hints"), dict)
    ]
    return {
        "sample_count": len(structures),
        "sources": sources,
        "schema_versions": schema_versions,
        "dom": {
            "max_depth": max((_int_field(dom, "max_depth") for dom in dom_payloads), default=0),
            "link_count": sum(_int_field(dom, "link_count") for dom in dom_payloads),
            "image_count": sum(_int_field(dom, "image_count") for dom in dom_payloads),
            "form_count": sum(_int_field(dom, "form_count") for dom in dom_payloads),
        },
        "repeated_block_count": sum(_repeated_block_count(item) for item in structures),
        "has_pagination": any(_has_pagination(item) for item in structures),
        "has_auth_wall": any(_has_auth_wall(item) for item in structures),
        "content_hints": {
            "has_article": any(bool(item.get("has_article")) for item in content_hints),
            "has_time": any(bool(item.get("has_time")) for item in content_hints),
        },
    }


def _serialize_benchmark_score_summary(evaluation: dict[str, object]) -> dict[str, object] | None:
    score = evaluation.get("benchmark_score")
    if not isinstance(score, dict):
        return None
    summary: dict[str, object] = {}
    for field in ("total", "passed", "failed", "status", "reason"):
        if field in score:
            summary[field] = score[field]
    total = _int_summary_value(score.get("total"))
    passed = _int_summary_value(score.get("passed"))
    if total is not None and total > 0 and passed is not None:
        summary["pass_rate"] = round(passed / total, 2)
    return summary or None


def _serialize_functional_correctness_summary(evaluation: dict[str, object]) -> dict[str, object] | None:
    score = evaluation.get("benchmark_score")
    if not isinstance(score, dict):
        return None
    total = _int_summary_value(score.get("total"))
    passed = _int_summary_value(score.get("passed"))
    failed = _int_summary_value(score.get("failed"))
    if total is None and passed is None and failed is None:
        return None
    summary: dict[str, object] = {}
    if total is not None:
        summary["benchmark_task_count"] = total
    if passed is not None:
        summary["passed_task_count"] = passed
    if failed is not None:
        summary["failed_task_count"] = failed
    if total is not None and total > 0 and passed is not None:
        summary["task_pass_rate"] = round(passed / total, 2)
    for source, target in (("status", "status"), ("reason", "reason")):
        if source in score:
            summary[target] = score[source]
    return summary or None


def _serialize_runtime_failure_summary(evaluation: dict[str, object]) -> dict[str, object] | None:
    trial_results = evaluation.get("trial_results")
    if not isinstance(trial_results, list) or not trial_results:
        return None
    trial_count = 0
    failed_trial_count = 0
    error_kind_counts: dict[str, int] = {}
    for trial_result in trial_results:
        if not isinstance(trial_result, dict):
            continue
        trial_count += 1
        if trial_result.get("success") is not False:
            continue
        failed_trial_count += 1
        error_kind = _runtime_failure_error_kind(trial_result.get("error_kind"))
        error_kind_counts[error_kind] = error_kind_counts.get(error_kind, 0) + 1
    if failed_trial_count == 0:
        return None
    return {
        "profile": RUNTIME_FAILURE_SUMMARY_PROFILE,
        "source": "evaluation_json.trial_results",
        "trial_count": trial_count,
        "failed_trial_count": failed_trial_count,
        "error_kind_profiles": _profile_counter_items(error_kind_counts, label="error_kind"),
        "limitations": [
            "summary_only",
            "not_raw_error_store",
            "raw_urls_not_returned",
            "raw_error_text_not_returned",
        ],
    }


def _serialize_validation_outcome_summary(evaluation: dict[str, object]) -> dict[str, object] | None:
    trial_results = evaluation.get("trial_results")
    if not isinstance(trial_results, list) or not trial_results:
        return None

    trial_count = len(trial_results)
    validated_trial_count = 0
    expectation_count = 0
    passed_expectation_count = 0
    failed_expectation_count = 0
    quality_expectation_count = 0
    schema_field_expectation_count = 0
    failed_quality_metrics: set[str] = set()
    failed_schema_fields: set[str] = set()
    confidence_failure_count = 0
    provenance_failure_count = 0
    repair_targets: set[str] = set()

    for trial_result in trial_results:
        if not isinstance(trial_result, dict):
            continue
        expectation = trial_result.get("benchmark_expectation")
        if not isinstance(expectation, dict):
            continue
        quality_expectations = expectation.get("quality_expectations")
        schema_field_expectations = expectation.get("schema_field_expectations")
        if isinstance(quality_expectations, list) or isinstance(schema_field_expectations, list):
            validated_trial_count += 1

        if isinstance(quality_expectations, list):
            for item in quality_expectations:
                if not isinstance(item, dict):
                    continue
                quality_expectation_count += 1
                expectation_count += 1
                passed = item.get("passed")
                if passed is True:
                    passed_expectation_count += 1
                elif passed is False:
                    failed_expectation_count += 1
                    metric = _optional_str(item.get("metric"))
                    if metric is not None:
                        failed_quality_metrics.add(metric)
                        hint = _benchmark_quality_repair_hint_for_metric(metric)
                        if hint is not None:
                            repair_targets.add(hint["target"])

        if isinstance(schema_field_expectations, list):
            for item in schema_field_expectations:
                if not isinstance(item, dict):
                    continue
                schema_field_expectation_count += 1
                expectation_count += 1
                passed = item.get("passed")
                if passed is True:
                    passed_expectation_count += 1
                elif passed is False:
                    failed_expectation_count += 1
                    field = _optional_str(item.get("field"))
                    if field is not None:
                        failed_schema_fields.add(field)
                if item.get("confidence_passed") is False:
                    confidence_failure_count += 1
                if item.get("provenance_passed") is False:
                    provenance_failure_count += 1

    if expectation_count <= 0:
        return None

    acceptance = evaluation.get("acceptance")
    acceptance_dict = acceptance if isinstance(acceptance, dict) else {}
    ordered_failed_quality_metrics = sorted(failed_quality_metrics)
    failed_quality_metric_preview = ordered_failed_quality_metrics[:SCORECARD_PROFILE_ITEM_LIMIT]
    ordered_failed_schema_fields = sorted(failed_schema_fields)
    failed_schema_field_preview = ordered_failed_schema_fields[:SCORECARD_PROFILE_ITEM_LIMIT]
    ordered_repair_targets = sorted(repair_targets)
    repair_target_preview = ordered_repair_targets[:SCORECARD_PROFILE_ITEM_LIMIT]
    quality_gate_status = "passed"
    if failed_expectation_count:
        quality_gate_status = "needs_repair"
    elif validated_trial_count == 0:
        quality_gate_status = "insufficient_evidence"
    return {
        "profile": VALIDATION_OUTCOME_SUMMARY_PROFILE,
        "source": "evaluation_json.trial_results.benchmark_expectation",
        "acceptance_status": _optional_str(acceptance_dict.get("status")),
        "acceptance_reason": _optional_str(acceptance_dict.get("reason")),
        "quality_gate_status": quality_gate_status,
        "trial_count": trial_count,
        "validated_trial_count": validated_trial_count,
        "expectation_count": expectation_count,
        "passed_expectation_count": passed_expectation_count,
        "failed_expectation_count": failed_expectation_count,
        "pass_rate": round(passed_expectation_count / expectation_count, 2),
        "quality_expectation_count": quality_expectation_count,
        "schema_field_expectation_count": schema_field_expectation_count,
        "failed_quality_metric_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "failed_quality_metric_count": len(failed_quality_metric_preview),
        "failed_quality_metric_total_count": len(ordered_failed_quality_metrics),
        "failed_quality_metric_truncated": len(ordered_failed_quality_metrics) > SCORECARD_PROFILE_ITEM_LIMIT,
        "failed_quality_metrics": failed_quality_metric_preview,
        "failed_schema_field_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "failed_schema_field_count": len(failed_schema_field_preview),
        "failed_schema_field_total_count": len(ordered_failed_schema_fields),
        "failed_schema_field_truncated": len(ordered_failed_schema_fields) > SCORECARD_PROFILE_ITEM_LIMIT,
        "failed_schema_fields": failed_schema_field_preview,
        "confidence_failure_count": confidence_failure_count,
        "provenance_failure_count": provenance_failure_count,
        "repair_target_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "repair_target_count": len(repair_target_preview),
        "repair_target_total_count": len(ordered_repair_targets),
        "repair_target_truncated": len(ordered_repair_targets) > SCORECARD_PROFILE_ITEM_LIMIT,
        "repair_targets": repair_target_preview,
        "limitations": [
            "summary_only",
            "not_raw_validation_store",
            "not_prompt_retry",
            "not_auto_activation_decision",
        ],
    }



def _serialize_benchmark_quality_summary(evaluation: dict[str, object]) -> dict[str, object] | None:
    metrics: set[str] = set()
    failed_metrics: set[str] = set()
    expectation_count = 0
    passed_expectation_count = 0
    failed_expectation_count = 0
    metric_counts: dict[str, dict[str, int]] = {}
    trial_results = evaluation.get("trial_results")
    if not isinstance(trial_results, list):
        return None
    for trial_result in trial_results:
        if not isinstance(trial_result, dict):
            continue
        expectation = trial_result.get("benchmark_expectation")
        if not isinstance(expectation, dict):
            continue
        quality_expectations = expectation.get("quality_expectations")
        if not isinstance(quality_expectations, list):
            continue
        for item in quality_expectations:
            if not isinstance(item, dict):
                continue
            metric = _optional_str(item.get("metric"))
            if metric is None:
                continue
            metric_counter = metric_counts.setdefault(
                metric,
                {
                    "expectation_count": 0,
                    "passed_expectation_count": 0,
                    "failed_expectation_count": 0,
                    "actual_count": 0,
                    "missing_actual_count": 0,
                },
            )
            expectation_count += 1
            metric_counter["expectation_count"] = int(metric_counter["expectation_count"]) + 1
            if item.get("passed") is True:
                passed_expectation_count += 1
                metric_counter["passed_expectation_count"] = int(metric_counter["passed_expectation_count"]) + 1
            elif item.get("passed") is False:
                failed_expectation_count += 1
                metric_counter["failed_expectation_count"] = int(metric_counter["failed_expectation_count"]) + 1
            if "actual" in item and item.get("actual") is not None:
                metric_counter["actual_count"] = int(metric_counter["actual_count"]) + 1
            else:
                metric_counter["missing_actual_count"] = int(metric_counter["missing_actual_count"]) + 1
            _append_scalar_observation(metric_counter, "expected_values", item.get("expected"))
            _append_scalar_observation(metric_counter, "actual_values", item.get("actual"))
            metrics.add(metric)
            if item.get("passed") is False:
                failed_metrics.add(metric)
                _append_failed_metric_url(metric_counter, trial_result.get("url"))
                _append_failed_metric_example(
                    metric_counter,
                    trial_result.get("url"),
                    expected=item.get("expected"),
                    actual=item.get("actual"),
                )
    if not metrics:
        return None
    ordered_metrics = sorted(metrics)
    metric_preview = ordered_metrics[:SCORECARD_PROFILE_ITEM_LIMIT]
    ordered_failed_metrics = sorted(failed_metrics)
    failed_metric_preview = ordered_failed_metrics[:SCORECARD_PROFILE_ITEM_LIMIT]
    metric_results: list[dict[str, object]] = []
    for metric in ordered_metrics:
        failed_urls = _failed_metric_urls(metric_counts[metric])
        failed_examples = _failed_metric_examples(metric_counts[metric])
        failed_url_preview = failed_urls[:BENCHMARK_QUALITY_FAILED_PREVIEW_LIMIT]
        failed_example_preview = failed_examples[:BENCHMARK_QUALITY_FAILED_PREVIEW_LIMIT]
        metric_results.append(
            {
                "metric": metric,
                "expectation_count": metric_counts[metric]["expectation_count"],
                "passed_expectation_count": metric_counts[metric]["passed_expectation_count"],
                "failed_expectation_count": metric_counts[metric]["failed_expectation_count"],
                "pass_rate": round(
                    int(metric_counts[metric]["passed_expectation_count"])
                    / int(metric_counts[metric]["expectation_count"]),
                    2,
                )
                if metric_counts[metric]["expectation_count"]
                else 0.0,
                "expected_values": _sorted_scalar_observations(metric_counts[metric].get("expected_values")),
                "actual_values": _sorted_scalar_observations(metric_counts[metric].get("actual_values")),
                "actual_count": metric_counts[metric]["actual_count"],
                "missing_actual_count": metric_counts[metric]["missing_actual_count"],
                "failed_url_count": len(failed_urls),
                "failed_url_preview_limit": BENCHMARK_QUALITY_FAILED_PREVIEW_LIMIT,
                "failed_url_preview_count": len(failed_url_preview),
                "failed_url_preview_truncated": len(failed_urls) > BENCHMARK_QUALITY_FAILED_PREVIEW_LIMIT,
                "failed_urls": failed_url_preview,
                "failed_example_preview_limit": BENCHMARK_QUALITY_FAILED_PREVIEW_LIMIT,
                "failed_example_preview_count": len(failed_example_preview),
                "failed_example_preview_truncated": len(failed_examples) > BENCHMARK_QUALITY_FAILED_PREVIEW_LIMIT,
                "failed_examples": failed_example_preview,
                **_benchmark_quality_repair_hint(metric, metric_counts[metric]),
            }
        )
    metric_result_preview = metric_results[:SCORECARD_PROFILE_ITEM_LIMIT]
    return {
        "expectation_count": expectation_count,
        "passed_expectation_count": passed_expectation_count,
        "failed_expectation_count": failed_expectation_count,
        "pass_rate": round(passed_expectation_count / expectation_count, 2) if expectation_count else 0.0,
        "metric_result_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "metric_result_count": len(metric_result_preview),
        "metric_result_total_count": len(metric_results),
        "metric_result_truncated": len(metric_results) > SCORECARD_PROFILE_ITEM_LIMIT,
        "metric_results": metric_result_preview,
        "metric_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "metric_count": len(metric_preview),
        "metric_total_count": len(ordered_metrics),
        "metric_truncated": len(ordered_metrics) > SCORECARD_PROFILE_ITEM_LIMIT,
        "metrics": metric_preview,
        "failed_count": len(ordered_failed_metrics),
        "failed_metric_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "failed_metric_count": len(failed_metric_preview),
        "failed_metric_total_count": len(ordered_failed_metrics),
        "failed_metric_truncated": len(ordered_failed_metrics) > SCORECARD_PROFILE_ITEM_LIMIT,
        "failed_metrics": failed_metric_preview,
    }


def _append_scalar_observation(target: dict[str, object], key: str, value: object) -> None:
    if not isinstance(value, (str, int, float, bool)):
        return
    values = target.setdefault(key, [])
    if isinstance(values, list) and value not in values:
        values.append(value)


def _sorted_scalar_observations(values: object) -> list[object]:
    if not isinstance(values, list):
        return []
    return sorted(values, key=_scalar_observation_sort_key)


def _append_failed_metric_url(target: dict[str, object], value: object) -> None:
    url = _optional_str(value)
    if url is None:
        return
    urls = target.setdefault("failed_urls", [])
    if isinstance(urls, list) and url not in urls:
        urls.append(url)


def _failed_metric_urls(target: dict[str, object]) -> list[str]:
    urls = target.get("failed_urls")
    if not isinstance(urls, list):
        return []
    return sorted(str(url) for url in urls if _optional_str(url) is not None)


def _append_failed_metric_example(
    target: dict[str, object],
    url_value: object,
    *,
    expected: object,
    actual: object,
) -> None:
    url = _optional_str(url_value)
    if url is None:
        return
    example = {
        "url": url,
        "expected": expected if _is_json_scalar(expected) else None,
        "actual": actual if _is_json_scalar(actual) else None,
    }
    examples = target.setdefault("failed_examples", [])
    if isinstance(examples, list) and example not in examples:
        examples.append(example)


def _failed_metric_examples(target: dict[str, object]) -> list[dict[str, object]]:
    examples = target.get("failed_examples")
    if not isinstance(examples, list):
        return []
    normalized = [
        example for example in examples if isinstance(example, dict) and _optional_str(example.get("url")) is not None
    ]
    return sorted(
        normalized,
        key=lambda example: (
            str(example.get("url")),
            _scalar_observation_sort_key(example.get("expected")),
            _scalar_observation_sort_key(example.get("actual")),
        ),
    )


def _is_json_scalar(value: object) -> bool:
    return value is None or isinstance(value, (str, int, float, bool))


def _benchmark_quality_repair_hint(metric: str, metric_counts: dict[str, object]) -> dict[str, object]:
    if int(metric_counts.get("failed_expectation_count") or 0) <= 0:
        return {}
    hint = _benchmark_quality_repair_hint_for_metric(metric)
    return {"repair_hint": hint} if hint is not None else {}


def _benchmark_quality_repair_hint_for_metric(metric: str) -> dict[str, str] | None:
    hints = {
        "min_non_empty_structured_fields": {
            "target": "result.fields",
            "instruction": "Populate more declared structured fields from page content before saving the record.",
        },
        "require_probably_readable": {
            "target": "readable_text_extraction.readability_signal.is_probably_readable",
            "instruction": (
                "Change selectors or save policy to capture reader-like main content instead of "
                "navigation or template text."
            ),
        },
        "min_readability_score": {
            "target": "readable_text_extraction.readability_signal.score",
            "instruction": (
                "Capture main content text and reduce boilerplate so readability_signal.score "
                "meets the expected minimum."
            ),
        },
        "max_template_noise_ratio": {
            "target": "readable_text_extraction.readability_signal.template_noise_ratio",
            "instruction": "Filter navigation, sidebar, footer, and repeated template text before saving readable content.",
        },
        "expected_useful_text_digest": {
            "target": "readable_text_extraction.readability_signal.useful_text_signature.digest",
            "instruction": (
                "Adjust selectors or save policy so the normalized useful text matches the expected "
                "benchmark digest instead of template or unrelated content."
            ),
        },
        "min_browser_trace_steps": {
            "target": "browser_action_trace.steps",
            "instruction": "Preserve enough browser action trace steps to prove required page interactions ran.",
        },
    }
    hint = hints.get(metric)
    if hint is None:
        return None
    return {"profile": "guardrails-inspired-benchmark-quality-repair-v1", **hint}


def _scalar_observation_sort_key(value: object) -> tuple[str, object]:
    if isinstance(value, bool):
        return ("bool", int(value))
    if isinstance(value, (int, float)):
        return ("number", float(value))
    return (type(value).__name__, repr(value))


def _serialize_platform_storage_summary(
    *,
    samples: object,
    sample_summaries: object,
    profile: dict[str, object],
    generation: dict[str, object],
    evaluation: dict[str, object],
    lineage: dict[str, object],
) -> dict[str, object] | None:
    trial_results = evaluation.get("trial_results")
    if not isinstance(trial_results, list):
        return None
    sample_count = len(samples) if isinstance(samples, list) else 0
    sample_summary_count = len(sample_summaries) if isinstance(sample_summaries, list) else 0
    if not trial_results:
        return None

    capture_kinds: list[str] = []
    capture_result_count = 0
    successful_item_count = 0
    failed_item_count = 0
    for trial_result in trial_results:
        if not isinstance(trial_result, dict):
            continue
        if trial_result.get("success") is True:
            successful_item_count += 1
        elif trial_result.get("success") is False:
            failed_item_count += 1
        capture_kind = _trial_result_capture_kind(trial_result)
        if capture_kind is not None:
            capture_result_count += 1
            if capture_kind not in capture_kinds:
                capture_kinds.append(capture_kind)

    benchmark_case_count = _optional_int(evaluation.get("benchmark_case_count")) or 0
    request_source = "inline_benchmark_cases" if benchmark_case_count > 0 else "inline_trial_urls"
    return {
        "profile": "apify-inspired-generated-run-v1",
        "input_store": "generated_script_runs.samples_json",
        "metadata_store": "generated_script_runs.profile_generation_evaluation_lineage_json",
        "result_sink": "generated_script_runs.evaluation_json.trial_results",
        "default_dataset": {
            "source": "evaluation.trial_results",
            "item_count": len(trial_results),
            "successful_item_count": successful_item_count,
            "failed_item_count": failed_item_count,
            "capture_result_count": capture_result_count,
            "capture_kinds": capture_kinds,
        },
        "default_key_value_store": {
            "sample_count": sample_count,
            "sample_summary_count": sample_summary_count,
            "profile_present": bool(profile),
            "generation_present": bool(generation),
            "evaluation_present": bool(evaluation),
            "lineage_present": bool(lineage),
        },
        "default_request_queue": {
            "source": request_source,
            "benchmark_case_count": benchmark_case_count,
            "request_count": len(trial_results),
        },
    }


def _serialize_pipeline_lineage_summary(run: GeneratedScriptRun) -> dict[str, object] | None:
    evaluation = run.evaluation_json if isinstance(run.evaluation_json, dict) else {}
    trial_results = evaluation.get("trial_results")
    if not isinstance(trial_results, list) or not trial_results:
        return None

    samples = getattr(run, "samples_json", None)
    sample_count = len(samples) if isinstance(samples, list) else 0
    successful_item_count = 0
    failed_item_count = 0
    capture_kind_counts: dict[str, int] = {}
    for trial_result in trial_results:
        if not isinstance(trial_result, dict):
            continue
        if trial_result.get("success") is True:
            successful_item_count += 1
        elif trial_result.get("success") is False:
            failed_item_count += 1
        capture_kind = _trial_result_capture_kind(trial_result)
        if capture_kind is not None:
            capture_kind_counts[capture_kind] = capture_kind_counts.get(capture_kind, 0) + 1

    input_datasets: list[dict[str, object]] = [
        {
            "namespace": "webarchiver.generated_scripts",
            "name": "samples_json",
            "item_count": sample_count,
            "contains_raw_urls": True,
            "raw_values_in_summary": False,
        }
    ]
    benchmark_case_count = _optional_int(evaluation.get("benchmark_case_count")) or 0
    if benchmark_case_count > 0:
        input_datasets.append(
            {
                "namespace": "webarchiver.generated_scripts",
                "name": "inline_benchmark_cases",
                "item_count": benchmark_case_count,
                "contains_raw_urls": True,
                "raw_values_in_summary": False,
            }
        )

    output_datasets: list[dict[str, object]] = [
        {
            "namespace": "webarchiver.generated_scripts",
            "name": "generated_script_runs.evaluation_json.trial_results",
            "item_count": len(trial_results),
            "successful_item_count": successful_item_count,
            "failed_item_count": failed_item_count,
        }
    ]
    for capture_kind in sorted(capture_kind_counts):
        output_datasets.append(
            {
                "namespace": "webarchiver.captures",
                "name": capture_kind,
                "item_count": capture_kind_counts[capture_kind],
            }
        )

    payload = {
        "profile": PIPELINE_LINEAGE_SUMMARY_PROFILE,
        "source": "generated_script_runs.profile_generation_evaluation_registration_lineage_json",
        "run": {
            "run_id": f"generated-script-run:{run.id}",
            "status": run.status,
            "pipeline_stage": run.pipeline_stage,
            "acceptance_status": run.acceptance_status,
        },
        "job": {
            "namespace": "webarchiver.generated_scripts",
            "name": f"generated_script:{run.script_id}",
            "provider": run.provider,
            "model": run.model,
            "wire_api": run.wire_api,
        },
        "stage_graph": {
            "model": "beam_pcollection_ptransform_lineage",
            "transforms": ["profile", "generate", "evaluate", "register"],
        },
        "input_datasets": input_datasets,
        "output_datasets": output_datasets,
        "limitations": [
            "compact_lineage_summary_only",
            "not_openlineage_event_emission",
            "not_runner_execution_graph",
            "not_raw_urls",
            "not_raw_field_values",
        ],
    }
    return payload


def _serialize_selector_relocation_summary(evaluation: dict[str, object]) -> dict[str, object] | None:
    trial_results = evaluation.get("trial_results")
    if not isinstance(trial_results, list) or not trial_results:
        return None

    fields: set[str] = set()
    decision_counts: dict[str, int] = {}
    similarity_buckets = {
        "high_gte_0_85": 0,
        "medium_gte_0_50": 0,
        "low_lt_0_50": 0,
        "missing": 0,
    }
    relocation_trial_count = 0
    relocation_evidence_count = 0
    candidate_count_total = 0
    for trial_result in trial_results:
        if not isinstance(trial_result, dict):
            continue
        evidences = _selector_relocation_evidence_items(trial_result)
        if not evidences:
            continue
        relocation_trial_count += 1
        for evidence in evidences:
            relocation_evidence_count += 1
            field = _optional_str(evidence.get("field"))
            if field is not None:
                fields.add(field)
            decision = _optional_str(evidence.get("decision")) or "unknown"
            decision_counts[decision] = decision_counts.get(decision, 0) + 1
            candidate_count_total += _optional_int(evidence.get("candidate_count")) or 0
            similarity = _float_payload_value(evidence.get("best_similarity"))
            if similarity is None:
                similarity_buckets["missing"] += 1
            elif similarity >= 0.85:
                similarity_buckets["high_gte_0_85"] += 1
            elif similarity >= 0.50:
                similarity_buckets["medium_gte_0_50"] += 1
            else:
                similarity_buckets["low_lt_0_50"] += 1

    if relocation_evidence_count <= 0:
        return None

    ordered_fields = sorted(fields)
    field_preview = ordered_fields[:SCORECARD_PROFILE_ITEM_LIMIT]
    return {
        "profile": SELECTOR_RELOCATION_SUMMARY_PROFILE,
        "source": "evaluation_json.trial_results.selector_relocation_evidence",
        "trial_count": len(trial_results),
        "relocation_trial_count": relocation_trial_count,
        "relocation_evidence_count": relocation_evidence_count,
        "field_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "field_count": len(field_preview),
        "field_total_count": len(ordered_fields),
        "field_truncated": len(ordered_fields) > SCORECARD_PROFILE_ITEM_LIMIT,
        "fields": field_preview,
        "decision_counts": dict(sorted(decision_counts.items())),
        "similarity_buckets": similarity_buckets,
        "candidate_count_total": candidate_count_total,
        "accepted_count": decision_counts.get("accepted", 0),
        "needs_review_count": decision_counts.get("needs_review", 0),
        "rejected_count": decision_counts.get("rejected", 0),
        "limitations": [
            "compact_summary_only",
            "not_selector_relocation_runtime",
            "not_auto_selector_promotion",
            "not_raw_dom_snapshot",
            "not_raw_urls",
            "not_raw_field_values",
        ],
    }


def _selector_relocation_evidence_items(trial_result: dict[str, object]) -> list[dict[str, object]]:
    evidences = trial_result.get("selector_relocation_evidence")
    if not isinstance(evidences, list):
        result_payload = trial_result.get("result")
        result_dict = result_payload if isinstance(result_payload, dict) else {}
        evidences = result_dict.get("selector_relocation_evidence")
    if not isinstance(evidences, list):
        return []
    return [evidence for evidence in evidences if isinstance(evidence, dict)]


def _trial_result_capture_kind(trial_result: dict[str, object]) -> str | None:
    result_payload = trial_result.get("result")
    result_dict = result_payload if isinstance(result_payload, dict) else {}
    return _optional_str(result_dict.get("capture_kind") or trial_result.get("capture_kind"))


def _site_structure_payloads(samples: object) -> list[dict[str, object]]:
    if not isinstance(samples, list):
        return []
    payloads: list[dict[str, object]] = []
    for sample in samples:
        if not isinstance(sample, dict):
            continue
        site_structure = sample.get("site_structure")
        if isinstance(site_structure, dict):
            payloads.append(site_structure)
    return payloads


def _int_field(payload: object, field: str) -> int:
    if not isinstance(payload, dict):
        return 0
    value = payload.get(field)
    if isinstance(value, bool):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _repeated_block_count(site_structure: dict[str, object]) -> int:
    repeated_blocks = site_structure.get("repeated_blocks")
    return len(repeated_blocks) if isinstance(repeated_blocks, list) else 0


def _has_pagination(site_structure: dict[str, object]) -> bool:
    pagination = site_structure.get("pagination")
    return isinstance(pagination, dict) and bool(pagination.get("has_next_link"))


def _has_auth_wall(site_structure: dict[str, object]) -> bool:
    auth_wall = site_structure.get("auth_wall")
    if not isinstance(auth_wall, dict):
        return False
    risk_flags = auth_wall.get("risk_flags")
    return bool(auth_wall.get("password_field") or auth_wall.get("login_text") or risk_flags)


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
